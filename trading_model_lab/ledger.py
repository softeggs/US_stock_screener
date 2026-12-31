"""模拟绩效与逐笔盈亏 SQLite 持久化账本（历史验证 + 实时开盘模拟沙盒共用）。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import get_ledger_db_path
from .schemas import (
    BacktestMetrics,
    BacktestOrderRecord,
    BacktestRunResult,
    BenchmarkCurve,
    DecisionExplanation,
    EquityPoint,
    LiveOrderRecord,
    LivePortfolioSnapshot,
    LivePositionRecord,
    LiveSessionConfig,
    LiveSignalRecord,
    PortfolioRiskConfig,
)


class SimulationLedger:
    """持久化存储模型历史验证批次、逐笔交割记录（含白盒+SHAP归因）与实时模拟盘状态。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_ledger_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA journal_mode=WAL')
        return con

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS sim_runs (
                    run_id TEXT PRIMARY KEY,
                    model_version TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    symbols_json TEXT NOT NULL,
                    initial_capital REAL NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    execution_interval TEXT NOT NULL,
                    pure_zero_fee INTEGER NOT NULL,
                    metrics_json TEXT NOT NULL,
                    benchmarks_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_orders (
                    order_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    sector TEXT,
                    side TEXT NOT NULL,
                    signal_time INTEGER NOT NULL,
                    fill_time INTEGER NOT NULL,
                    fill_price REAL NOT NULL,
                    shares INTEGER NOT NULL,
                    notional REAL NOT NULL,
                    fee REAL NOT NULL,
                    realized_pnl REAL,
                    realized_pnl_pct REAL,
                    win_probability REAL,
                    exit_reason TEXT,
                    explanation_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sim_orders_run ON sim_orders(run_id, fill_time);
                CREATE TABLE IF NOT EXISTS sim_equity_curve (
                    run_id TEXT NOT NULL,
                    time INTEGER NOT NULL,
                    equity REAL NOT NULL,
                    return_pct REAL NOT NULL,
                    drawdown_pct REAL NOT NULL,
                    cash REAL NOT NULL,
                    position_count INTEGER NOT NULL,
                    PRIMARY KEY (run_id, time)
                );

                CREATE TABLE IF NOT EXISTS sim_live_sessions (
                    session_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    execution_interval TEXT NOT NULL,
                    notify_ras INTEGER NOT NULL,
                    initial_capital REAL NOT NULL,
                    cash REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    symbols_json TEXT NOT NULL,
                    risk_config_json TEXT NOT NULL,
                    last_scan_at TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_live_positions (
                    session_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    sector TEXT,
                    shares INTEGER NOT NULL,
                    avg_cost REAL NOT NULL,
                    current_price REAL NOT NULL,
                    stop_loss_price REAL NOT NULL,
                    take_profit_price REAL,
                    strategy_id TEXT NOT NULL,
                    opened_at INTEGER NOT NULL,
                    PRIMARY KEY (session_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS sim_live_orders (
                    order_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    fill_time INTEGER NOT NULL,
                    fill_price REAL NOT NULL,
                    shares INTEGER NOT NULL,
                    notional REAL NOT NULL,
                    fee REAL NOT NULL,
                    realized_pnl REAL,
                    exit_reason TEXT,
                    win_probability REAL,
                    explanation_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sim_live_signals (
                    signal_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timestamp INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    strategy_name TEXT NOT NULL,
                    rule_score REAL NOT NULL,
                    win_probability REAL,
                    price REAL NOT NULL,
                    summary_cn TEXT NOT NULL,
                    explanation_json TEXT
                );
                """
            )
            # 向后兼容列迁移：仅在旧库缺列时执行 ALTER TABLE。
            run_cols = {r['name'] for r in con.execute('PRAGMA table_info(sim_runs)').fetchall()}
            if 'evidence_json' not in run_cols:
                con.execute('ALTER TABLE sim_runs ADD COLUMN evidence_json TEXT')
            live_cols = {r['name'] for r in con.execute('PRAGMA table_info(sim_live_sessions)').fetchall()}
            for col in ('snapshot_json', 'weights_sha256', 'halt_reason'):
                if col not in live_cols:
                    con.execute(f'ALTER TABLE sim_live_sessions ADD COLUMN {col} TEXT')

    def save_backtest_run(self, result: BacktestRunResult) -> None:
        """原子写入单次回测批次、交割单与净值曲线。"""
        with self._connect() as con:
            con.execute(
                """
                INSERT OR REPLACE INTO sim_runs (
                    run_id, model_version, model_name, symbols_json, initial_capital,
                    start_date, end_date, execution_interval, pure_zero_fee,
                    metrics_json, benchmarks_json, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.run_id,
                    result.model_version,
                    result.model_name,
                    json.dumps(result.symbols),
                    result.initial_capital,
                    result.start_date,
                    result.end_date,
                    result.execution_interval,
                    1 if result.pure_zero_fee else 0,
                    result.metrics.model_dump_json(),
                    json.dumps([b.model_dump() for b in result.benchmarks]),
                    json.dumps(result.evidence, ensure_ascii=False) if result.evidence is not None else None,
                    result.created_at.isoformat(),
                ),
            )
            con.executemany(
                """
                INSERT OR REPLACE INTO sim_orders (
                    order_id, run_id, symbol, sector, side, signal_time, fill_time,
                    fill_price, shares, notional, fee, realized_pnl, realized_pnl_pct,
                    win_probability, exit_reason, explanation_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        o.order_id,
                        result.run_id,
                        o.symbol,
                        o.sector,
                        o.side,
                        o.signal_time,
                        o.fill_time,
                        o.fill_price,
                        o.shares,
                        o.notional,
                        o.fee,
                        o.realized_pnl,
                        o.realized_pnl_pct,
                        o.win_probability,
                        o.exit_reason,
                        o.explanation.model_dump_json(),
                    )
                    for o in result.orders
                ],
            )
            # 曲线超密时做均匀抽样压缩入库（最多保存 1200 点，保持首尾完整）
            curve = result.equity_curve
            if len(curve) > 1200:
                stride = max(1, len(curve) // 1200)
                sampled = curve[::stride]
                if curve[-1].time != sampled[-1].time:
                    sampled = [*sampled, curve[-1]]
            else:
                sampled = curve
            con.executemany(
                """
                INSERT OR REPLACE INTO sim_equity_curve (
                    run_id, time, equity, return_pct, drawdown_pct, cash, position_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (result.run_id, p.time, p.equity, p.return_pct, p.drawdown_pct, p.cash, p.position_count)
                    for p in sampled
                ],
            )

    def list_backtest_runs(self, *, model_version: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as con:
            if model_version:
                rows = con.execute(
                    'SELECT * FROM sim_runs WHERE model_version = ? ORDER BY created_at DESC LIMIT ?',
                    (model_version, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    'SELECT * FROM sim_runs ORDER BY created_at DESC LIMIT ?',
                    (limit,),
                ).fetchall()
        return [
            {
                'run_id': r['run_id'],
                'model_version': r['model_version'],
                'model_name': r['model_name'],
                'symbols': json.loads(r['symbols_json']),
                'initial_capital': r['initial_capital'],
                'start_date': r['start_date'],
                'end_date': r['end_date'],
                'execution_interval': r['execution_interval'],
                'pure_zero_fee': bool(r['pure_zero_fee']),
                'metrics': json.loads(r['metrics_json']),
                'created_at': r['created_at'],
            }
            for r in rows
        ]

    def get_backtest_detail(self, run_id: str) -> BacktestRunResult | None:
        with self._connect() as con:
            row = con.execute('SELECT * FROM sim_runs WHERE run_id = ?', (run_id,)).fetchone()
            if row is None:
                return None
            order_rows = con.execute(
                'SELECT * FROM sim_orders WHERE run_id = ? ORDER BY fill_time ASC',
                (run_id,),
            ).fetchall()
            eq_rows = con.execute(
                'SELECT * FROM sim_equity_curve WHERE run_id = ? ORDER BY time ASC',
                (run_id,),
            ).fetchall()

        return BacktestRunResult(
            run_id=row['run_id'],
            model_version=row['model_version'],
            model_name=row['model_name'],
            symbols=json.loads(row['symbols_json']),
            initial_capital=row['initial_capital'],
            start_date=row['start_date'],
            end_date=row['end_date'],
            execution_interval=row['execution_interval'],
            pure_zero_fee=bool(row['pure_zero_fee']),
            metrics=BacktestMetrics.model_validate_json(row['metrics_json']),
            benchmarks=[BenchmarkCurve.model_validate(b) for b in json.loads(row['benchmarks_json'])],
            equity_curve=[
                EquityPoint(
                    time=e['time'],
                    equity=e['equity'],
                    return_pct=e['return_pct'],
                    drawdown_pct=e['drawdown_pct'],
                    cash=e['cash'],
                    position_count=e['position_count'],
                )
                for e in eq_rows
            ],
            orders=[
                BacktestOrderRecord(
                    order_id=o['order_id'],
                    symbol=o['symbol'],
                    sector=o['sector'],
                    side=o['side'],
                    signal_time=o['signal_time'],
                    fill_time=o['fill_time'],
                    fill_price=o['fill_price'],
                    shares=o['shares'],
                    notional=o['notional'],
                    fee=o['fee'],
                    realized_pnl=o['realized_pnl'],
                    realized_pnl_pct=o['realized_pnl_pct'],
                    win_probability=o['win_probability'],
                    exit_reason=o['exit_reason'],
                    explanation=DecisionExplanation.model_validate_json(o['explanation_json']),
                )
                for o in order_rows
            ],
            evidence=json.loads(row['evidence_json']) if ('evidence_json' in row.keys() and row['evidence_json']) else None,
            created_at=datetime.fromisoformat(row['created_at']),
        )

    # ---------------- 实时开盘模拟盘持久化管理 ----------------

    def upsert_live_session(self, cfg: LiveSessionConfig, *, reset: bool = False) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._connect() as con:
            existing = con.execute(
                'SELECT * FROM sim_live_sessions WHERE session_id = ?',
                (cfg.session_id,),
            ).fetchone()
            if existing is None or reset:
                con.execute('DELETE FROM sim_live_positions WHERE session_id = ?', (cfg.session_id,))
                con.execute('DELETE FROM sim_live_orders WHERE session_id = ?', (cfg.session_id,))
                con.execute('DELETE FROM sim_live_signals WHERE session_id = ?', (cfg.session_id,))
                con.execute(
                    """
                    INSERT OR REPLACE INTO sim_live_sessions (
                        session_id, status, model_version, execution_interval, notify_ras,
                        initial_capital, cash, realized_pnl, symbols_json, risk_config_json,
                        last_scan_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cfg.session_id,
                        'paused',
                        cfg.model_version,
                        cfg.execution_interval,
                        1 if cfg.notify_ras else 0,
                        cfg.initial_capital,
                        cfg.initial_capital,
                        0.0,
                        json.dumps(cfg.symbols),
                        cfg.risk_config.model_dump_json(),
                        None,
                        now_iso,
                    ),
                )
            else:
                con.execute(
                    """
                    UPDATE sim_live_sessions
                    SET model_version = ?, execution_interval = ?, notify_ras = ?,
                        symbols_json = ?, risk_config_json = ?, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (
                        cfg.model_version,
                        cfg.execution_interval,
                        1 if cfg.notify_ras else 0,
                        json.dumps(cfg.symbols),
                        cfg.risk_config.model_dump_json(),
                        now_iso,
                        cfg.session_id,
                    ),
                )

    def set_live_status(self, session_id: str, status: str) -> None:
        with self._connect() as con:
            con.execute(
                'UPDATE sim_live_sessions SET status = ?, updated_at = ? WHERE session_id = ?',
                (status, datetime.now(UTC).isoformat(), session_id),
            )

    def get_live_session_raw(self, session_id: str = 'default-live') -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute('SELECT * FROM sim_live_sessions WHERE session_id = ?', (session_id,)).fetchone()
        return dict(row) if row else None

    def list_running_session_ids(self) -> list[str]:
        with self._connect() as con:
            rows = con.execute("SELECT session_id FROM sim_live_sessions WHERE status = 'running'").fetchall()
        return [str(r['session_id']) for r in rows]

    def record_live_execution(
        self,
        *,
        session_id: str,
        cash: float,
        realized_pnl: float,
        positions: list[LivePositionRecord],
        new_orders: list[LiveOrderRecord],
        new_signals: list[LiveSignalRecord],
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with self._connect() as con:
            con.execute(
                """
                UPDATE sim_live_sessions
                SET cash = ?, realized_pnl = ?, last_scan_at = ?, updated_at = ?
                WHERE session_id = ?
                """,
                (cash, realized_pnl, now_iso, now_iso, session_id),
            )
            con.execute('DELETE FROM sim_live_positions WHERE session_id = ?', (session_id,))
            con.executemany(
                """
                INSERT INTO sim_live_positions (
                    session_id, symbol, sector, shares, avg_cost, current_price,
                    stop_loss_price, take_profit_price, strategy_id, opened_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        session_id,
                        p.symbol,
                        p.sector,
                        p.shares,
                        p.avg_cost,
                        p.current_price,
                        p.stop_loss_price,
                        p.take_profit_price,
                        p.strategy_id,
                        p.opened_at,
                    )
                    for p in positions
                ],
            )
            con.executemany(
                """
                INSERT OR REPLACE INTO sim_live_orders (
                    order_id, session_id, symbol, side, fill_time, fill_price, shares,
                    notional, fee, realized_pnl, exit_reason, win_probability, explanation_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        o.order_id,
                        session_id,
                        o.symbol,
                        o.side,
                        o.fill_time,
                        o.fill_price,
                        o.shares,
                        o.notional,
                        o.fee,
                        o.realized_pnl,
                        o.exit_reason,
                        o.win_probability,
                        o.explanation.model_dump_json(),
                    )
                    for o in new_orders
                ],
            )
            con.executemany(
                """
                INSERT OR REPLACE INTO sim_live_signals (
                    signal_id, session_id, symbol, timestamp, action, strategy_id,
                    strategy_name, rule_score, win_probability, price, summary_cn, explanation_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s.signal_id,
                        session_id,
                        s.symbol,
                        s.timestamp,
                        s.action,
                        s.strategy_id,
                        s.strategy_name,
                        s.rule_score,
                        s.win_probability,
                        s.price,
                        s.summary_cn,
                        s.explanation.model_dump_json() if s.explanation else None,
                    )
                    for s in new_signals
                ],
            )

    def get_live_snapshot(self, session_id: str = 'default-live', *, signal_limit: int = 50) -> LivePortfolioSnapshot | None:
        with self._connect() as con:
            row = con.execute('SELECT * FROM sim_live_sessions WHERE session_id = ?', (session_id,)).fetchone()
            if row is None:
                return None
            pos_rows = con.execute(
                'SELECT * FROM sim_live_positions WHERE session_id = ? ORDER BY symbol ASC',
                (session_id,),
            ).fetchall()
            ord_rows = con.execute(
                'SELECT * FROM sim_live_orders WHERE session_id = ? ORDER BY fill_time DESC LIMIT 50',
                (session_id,),
            ).fetchall()
            sig_rows = con.execute(
                'SELECT * FROM sim_live_signals WHERE session_id = ? ORDER BY timestamp DESC LIMIT ?',
                (session_id, signal_limit),
            ).fetchall()

        positions: list[LivePositionRecord] = []
        total_mv = 0.0
        total_unrealized = 0.0
        for p in pos_rows:
            mv = float(p['shares']) * float(p['current_price'])
            cb = float(p['shares']) * float(p['avg_cost'])
            upnl = mv - cb
            upnl_pct = (upnl / cb * 100.0) if cb > 0 else 0.0
            dist_stop = ((float(p['current_price']) - float(p['stop_loss_price'])) / float(p['current_price']) * 100.0) if p['current_price'] > 0 else 0.0
            total_mv += mv
            total_unrealized += upnl
            positions.append(
                LivePositionRecord(
                    symbol=p['symbol'],
                    sector=p['sector'],
                    shares=int(p['shares']),
                    avg_cost=round(float(p['avg_cost']), 4),
                    current_price=round(float(p['current_price']), 4),
                    market_value=round(mv, 2),
                    unrealized_pnl=round(upnl, 2),
                    unrealized_pnl_pct=round(upnl_pct, 2),
                    stop_loss_price=round(float(p['stop_loss_price']), 4),
                    take_profit_price=round(float(p['take_profit_price']), 4) if p['take_profit_price'] is not None else None,
                    dist_to_stop_pct=round(dist_stop, 2),
                    strategy_id=p['strategy_id'],
                    opened_at=int(p['opened_at']),
                )
            )

        cash = float(row['cash'])
        init_cap = float(row['initial_capital'])
        total_eq = cash + total_mv
        total_pnl = total_eq - init_cap
        total_pnl_pct = (total_pnl / init_cap * 100.0) if init_cap > 0 else 0.0

        orders = [
            LiveOrderRecord(
                order_id=o['order_id'],
                session_id=o['session_id'],
                symbol=o['symbol'],
                side=o['side'],
                fill_time=int(o['fill_time']),
                fill_price=float(o['fill_price']),
                shares=int(o['shares']),
                notional=float(o['notional']),
                fee=float(o['fee']),
                realized_pnl=float(o['realized_pnl']) if o['realized_pnl'] is not None else None,
                exit_reason=o['exit_reason'],
                win_probability=float(o['win_probability']) if o['win_probability'] is not None else None,
                explanation=DecisionExplanation.model_validate_json(o['explanation_json']),
            )
            for o in ord_rows
        ]
        signals = [
            LiveSignalRecord(
                signal_id=s['signal_id'],
                session_id=s['session_id'],
                symbol=s['symbol'],
                timestamp=int(s['timestamp']),
                action=s['action'],
                strategy_id=s['strategy_id'],
                strategy_name=s['strategy_name'],
                rule_score=float(s['rule_score']),
                win_probability=float(s['win_probability']) if s['win_probability'] is not None else None,
                price=float(s['price']),
                summary_cn=s['summary_cn'],
                explanation=DecisionExplanation.model_validate_json(s['explanation_json']) if s['explanation_json'] else None,
            )
            for s in sig_rows
        ]

        return LivePortfolioSnapshot(
            session_id=row['session_id'],
            status=row['status'],
            model_version=row['model_version'],
            execution_interval=row['execution_interval'],
            notify_ras=bool(row['notify_ras']),
            pure_zero_fee=True,
            hsbc_isolated=True,
            initial_capital=round(init_cap, 2),
            cash=round(cash, 2),
            market_value=round(total_mv, 2),
            total_equity=round(total_eq, 2),
            total_pnl=round(total_pnl, 2),
            total_pnl_pct=round(total_pnl_pct, 2),
            realized_pnl=round(float(row['realized_pnl']), 2),
            unrealized_pnl=round(total_unrealized, 2),
            last_scan_at=datetime.fromisoformat(row['last_scan_at']) if row['last_scan_at'] else None,
            symbols=json.loads(row['symbols_json']),
            positions=positions,
            recent_orders=orders,
            recent_signals=signals,
            weights_sha256=row['weights_sha256'] if 'weights_sha256' in row.keys() else None,
            halt_reason=row['halt_reason'] if 'halt_reason' in row.keys() else None,
            snapshot_frozen_at=(
                json.loads(row['snapshot_json']).get('frozen_at')
                if ('snapshot_json' in row.keys() and row['snapshot_json'])
                else None
            ),
        )

    def freeze_live_snapshot(self, session_id: str, weights_sha256: str, snapshot: dict[str, Any]) -> None:
        """冻结模拟盘运行时的模型权重指纹与配置快照，用于变更熔断检测。"""
        with self._connect() as con:
            con.execute(
                """
                UPDATE sim_live_sessions
                SET snapshot_json = ?, weights_sha256 = ?, halt_reason = NULL, updated_at = ?
                WHERE session_id = ?
                """,
                (json.dumps(snapshot, ensure_ascii=False), weights_sha256, datetime.now(UTC).isoformat(), session_id),
            )

    def halt_live_session(self, session_id: str, reason: str) -> None:
        """因权重或配置指纹变化暂停模拟盘并记录熔断原因。"""
        with self._connect() as con:
            con.execute(
                """
                UPDATE sim_live_sessions
                SET status = 'paused', halt_reason = ?, updated_at = ?
                WHERE session_id = ?
                """,
                (reason, datetime.now(UTC).isoformat(), session_id),
            )
