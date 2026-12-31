"""美股量化交易决策模型与纯净模拟沙盒聚合服务层（供 GUI REST 与 MCP 共享调用）。

严格隔离真实汇丰银行持仓/订单与交易扩展：所有历史验证与实时开盘模拟仅在本地
zero-fee 纯净沙盒内运行。
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .config import SettingsStore
from .market_data import MarketData
from .schemas import Candle, Interval
from .storage import Storage

# 默认直接加载单仓内 trading_model_lab；仅当显式指定 QUANT_MODEL_WORKTREE 时才切换至外部实验目录，便于冻结 GUI 与独立实验隔离。
_model_worktree_override = os.environ.get('QUANT_MODEL_WORKTREE', '').strip()
_MODEL_WORKTREE = (
    Path(_model_worktree_override).expanduser().resolve()
    if _model_worktree_override
    else Path(__file__).resolve().parents[2]
)
if _MODEL_WORKTREE.is_dir() and str(_MODEL_WORKTREE) not in sys.path:
    sys.path.insert(0, str(_MODEL_WORKTREE))

from trading_model_lab.config import (  # noqa: E402
    ALL_TRACKED_SYMBOLS,
    BENCHMARK_SYMBOLS,
    CORE_SYNC_SYMBOLS,
    MACRO_REGIME_SYMBOLS,
    SECTOR_LABELS_CN,
    SECTOR_UNIVERSE,
    get_weights_dir,
    resolve_weight_path,
    symbol_to_sector,
)
from trading_model_lab.data_providers import is_us_regular_hours  # noqa: E402
from trading_model_lab.evidence import file_sha256  # noqa: E402
from trading_model_lab.features import extract_features, window_return_pct  # noqa: E402
from trading_model_lab.indicators import calc_yellow_line  # noqa: E402
from trading_model_lab.ledger import SimulationLedger  # noqa: E402
from trading_model_lab.regime import evaluate_market_regime  # noqa: E402
from trading_model_lab.registry import ModelRegistry  # noqa: E402
from trading_model_lab.risk import OpenPositionState, PortfolioRiskManager  # noqa: E402
from trading_model_lab.schemas import (  # noqa: E402
    BacktestRequest,
    BacktestRunResult,
    BarRecord,
    DecisionExplanation,
    LiveOrderRecord,
    LivePortfolioSnapshot,
    LivePositionRecord,
    LiveSessionConfig,
    LiveSignalRecord,
    MarketRegimeSnapshot,
    ModelManifest,
    RuleSubScores,
)
from trading_model_lab.simulator import PureBacktestSimulator, fill_exit_levels  # noqa: E402
from trading_model_lab.strategies import ExitProfile, StrategyContext, StrategyPool  # noqa: E402
from trading_model_lab.time_alignment import (  # noqa: E402
    CONTINUOUS_DAILY_START_TS,
    NY_TZ,
    bar_available_ts,
    slice_available_bars,
)
from trading_model_lab.warehouse import MarketWarehouse  # noqa: E402


def _candles_to_bars(candles: list[Candle], interval: Interval) -> list[BarRecord]:
    return [
        BarRecord(
            time=c.time,
            open=c.open,
            high=c.high,
            low=c.low,
            close=c.close,
            volume=int(c.volume or 0),
            is_rth=True if interval == '1d' else is_us_regular_hours(c.time),
        )
        for c in candles
    ]


class QuantService:
    """统一管理大模型宏观感知、模型版本库、零费率纯净回测与实时模拟盯盘。"""

    def __init__(
        self,
        settings_store: SettingsStore,
        storage: Storage,
        market: MarketData,
        *,
        warehouse: MarketWarehouse | None = None,
        registry: ModelRegistry | None = None,
        ledger: SimulationLedger | None = None,
        get_relay_route: Callable[[], dict[str, Any] | None] | None = None,
    ) -> None:
        self.settings_store = settings_store
        self.storage = storage
        self.market = market
        self.warehouse = warehouse or MarketWarehouse()
        self.registry = registry or ModelRegistry()
        self.ledger = ledger or SimulationLedger()
        self.get_relay_route = get_relay_route

    async def universe_payload(self) -> dict[str, Any]:
        return {
            'sectors': [
                {'id': sec, 'label_cn': SECTOR_LABELS_CN.get(sec, sec), 'symbols': syms}
                for sec, syms in SECTOR_UNIVERSE.items()
            ],
            'benchmarks': BENCHMARK_SYMBOLS,
            'macro_indices': MACRO_REGIME_SYMBOLS,
            'core_sync_symbols': CORE_SYNC_SYMBOLS,
        }

    async def list_models(self) -> list[ModelManifest]:
        return await asyncio.to_thread(self.registry.list_manifests)

    async def get_model(self, version: str) -> ModelManifest | None:
        return await asyncio.to_thread(self.registry.get_manifest, version)

    async def warehouse_status(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.warehouse.coverage_summary)

    async def sync_warehouse(self, symbols: list[str] | None = None) -> dict[str, Any]:
        targets = symbols or CORE_SYNC_SYMBOLS
        return await self.warehouse.sync_universe(
            symbols=targets,
            intervals=('1d', '1h', '15m', '5m'),
            lookback_days={'1d': 730, '1h': 365, '15m': 180, '5m': 90},
        )

    async def market_regime_payload(self, *, prefer_live: bool = True) -> MarketRegimeSnapshot:
        """聚合宽基(SPY/QQQ/IWM)、行业(SMH/SOXX/XLK)与宏观(^VIX/^TNX/UUP)实时/最新日线状态。"""
        idx_symbols = [*BENCHMARK_SYMBOLS, *MACRO_REGIME_SYMBOLS]
        daily_bars: dict[str, list[BarRecord]] = {}
        sources: dict[str, str] = {}
        cfg = self.settings_store.load()

        if prefer_live:
            series_list = await asyncio.gather(
                *(self.market.candles(sym, '1d', cfg) for sym in idx_symbols),
                return_exceptions=True,
            )
            quotes_res = await self.market.quotes(idx_symbols, cfg)
            quote_map = {q.symbol: q for q in quotes_res}
            for sym, res in zip(idx_symbols, series_list):
                bars: list[BarRecord] = []
                src = 'warehouse'
                if not isinstance(res, BaseException) and res.candles and res.source != 'mock':
                    bars = _candles_to_bars(res.candles, '1d')
                    src = res.source
                if not bars:
                    bars = await asyncio.to_thread(self.warehouse.query_bars, sym, '1d', rth_only=True)
                    src = 'warehouse'
                if bars and sym in quote_map and quote_map[sym].source != 'mock':
                    # 用实时最新报价刷新最后一根日线收盘，感知盘中波动
                    live_px = quote_map[sym].price
                    last = bars[-1]
                    bars[-1] = last.model_copy(
                        update={
                            'close': live_px,
                            'high': max(last.high, live_px),
                            'low': min(last.low, live_px),
                        }
                    )
                    src = quote_map[sym].source
                if bars:
                    daily_bars[sym] = bars
                    sources[sym] = src
        else:
            for sym in idx_symbols:
                bars = await asyncio.to_thread(self.warehouse.query_bars, sym, '1d', rth_only=True)
                if bars:
                    daily_bars[sym] = bars
                    sources[sym] = 'warehouse'

        return evaluate_market_regime(daily_bars, sources=sources)

    async def run_backtest(self, request: BacktestRequest) -> list[BacktestRunResult]:
        """支持单模型或最多 5 个归档模型同台进行零费率纯净历史验证对比并自动持久化。"""

        def _execute() -> list[BacktestRunResult]:
            sim = PureBacktestSimulator(self.warehouse)
            outputs: list[BacktestRunResult] = []
            for ver in request.model_versions:
                model = self.registry.load_model(ver)
                res = sim.run(request, model)
                self.ledger.save_backtest_run(res)
                outputs.append(res)
            return outputs

        return await asyncio.to_thread(_execute)

    async def list_backtest_runs(self, *, model_version: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.ledger.list_backtest_runs, model_version=model_version, limit=limit)

    async def get_backtest_detail(self, run_id: str) -> BacktestRunResult | None:
        return await asyncio.to_thread(self.ledger.get_backtest_detail, run_id)

    # ---------------- 实时开盘模拟沙盒（Live Paper Sandbox） ----------------

    async def ensure_live_session(self, session_id: str = 'default-live') -> LivePortfolioSnapshot:
        raw = await asyncio.to_thread(self.ledger.get_live_session_raw, session_id)
        if raw is None:
            default_cfg = LiveSessionConfig(
                session_id=session_id,
                model_version='v0.0.0-rule-baseline',
                initial_capital=50000.0,
                symbols=['SNDK', 'MU', 'NVDA', 'AMD', 'AVGO', 'INTC', 'MSFT', 'META'],
                execution_interval='15m',
                notify_ras=False,
            )
            await asyncio.to_thread(self.ledger.upsert_live_session, default_cfg, reset=True)
        snap = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
        assert snap is not None
        return snap

    def _model_fingerprint(self, model_version: str) -> str:
        manifest = self.registry.get_manifest(model_version)
        if manifest and manifest.weight_filename:
            digest = file_sha256(resolve_weight_path(model_version, manifest.weight_filename))
            if digest:
                return digest
        return f'rule:{model_version}'

    def _freeze_session(self, cfg: LiveSessionConfig) -> None:
        fp = self._model_fingerprint(cfg.model_version)
        snapshot = {
            'frozen_at': datetime.now(UTC).isoformat(),
            'model_version': cfg.model_version,
            'execution_interval': cfg.execution_interval,
            'symbols': cfg.symbols,
            'weights_sha256': fp,
        }
        self.ledger.freeze_live_snapshot(cfg.session_id, fp, snapshot)

    async def confirm_live_snapshot(self, session_id: str = 'default-live') -> LivePortfolioSnapshot:
        """人工确认当前权重/配置指纹并解除熔断状态。"""
        snap = await self.ensure_live_session(session_id)
        cfg = LiveSessionConfig(
            session_id=session_id,
            model_version=snap.model_version,
            initial_capital=snap.initial_capital,
            symbols=snap.symbols,
            execution_interval=snap.execution_interval,
            notify_ras=snap.notify_ras,
        )
        await asyncio.to_thread(self._freeze_session, cfg)
        updated = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
        assert updated is not None
        return updated

    async def configure_live_session(self, cfg: LiveSessionConfig, *, reset: bool = False) -> LivePortfolioSnapshot:
        clean_syms = list(dict.fromkeys(s.strip().upper() for s in (cfg.symbols or ['SNDK', 'MU', 'NVDA', 'AMD']) if s.strip()))
        clean_cfg = cfg.model_copy(update={'symbols': clean_syms})
        await asyncio.to_thread(self.ledger.upsert_live_session, clean_cfg, reset=reset)
        await asyncio.to_thread(self._freeze_session, clean_cfg)
        snap = await asyncio.to_thread(self.ledger.get_live_snapshot, clean_cfg.session_id)
        assert snap is not None
        return snap

    async def control_live_session(self, session_id: str, action: str) -> LivePortfolioSnapshot:
        await self.ensure_live_session(session_id)
        if action == 'start':
            snap_cur = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
            if snap_cur and not snap_cur.weights_sha256:
                await self.confirm_live_snapshot(session_id)
            await asyncio.to_thread(self.ledger.set_live_status, session_id, 'running')
            return await self.step_live_session(session_id)
        if action == 'pause':
            await asyncio.to_thread(self.ledger.set_live_status, session_id, 'paused')
        elif action == 'reset':
            raw = await asyncio.to_thread(self.ledger.get_live_session_raw, session_id)
            assert raw is not None
            import json
            cfg = LiveSessionConfig(
                session_id=session_id,
                model_version=raw['model_version'],
                initial_capital=float(raw['initial_capital']),
                symbols=json.loads(raw['symbols_json']),
                execution_interval=raw['execution_interval'],
                notify_ras=bool(raw['notify_ras']),
            )
            await asyncio.to_thread(self.ledger.upsert_live_session, cfg, reset=True)
            await asyncio.to_thread(self._freeze_session, cfg)
        else:
            raise ValueError(f'不支持的控制指令: {action}')
        snap = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
        assert snap is not None
        return snap

    async def get_live_portfolio(self, session_id: str = 'default-live') -> LivePortfolioSnapshot:
        return await self.ensure_live_session(session_id)

    async def get_live_signals(self, session_id: str = 'default-live', limit: int = 50) -> list[LiveSignalRecord]:
        snap = await self.ensure_live_session(session_id)
        return snap.recent_signals[: max(1, min(limit, 200))]

    async def step_live_session(self, session_id: str = 'default-live') -> LivePortfolioSnapshot:
        """基于当前实时行情与多周期 K 线执行一次实时开盘模拟扫描与虚拟撮合。"""
        snap = await self.ensure_live_session(session_id)
        # 指纹变更熔断：模型权重文件被改动时自动暂停模拟盘，防止中途“偷换脑子”。
        current_fp = await asyncio.to_thread(self._model_fingerprint, snap.model_version)
        if snap.weights_sha256 and snap.weights_sha256 != current_fp:
            reason = f'检测到模型权重指纹变化（冻结 {snap.weights_sha256[:12]} ≠ 当前 {current_fp[:12]}），已自动熔断暂停，请人工确认后恢复。'
            await asyncio.to_thread(self.ledger.halt_live_session, session_id, reason)
            halted = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
            assert halted is not None
            return halted
        raw = await asyncio.to_thread(self.ledger.get_live_session_raw, session_id)
        assert raw is not None

        import json
        from trading_model_lab.schemas import PortfolioRiskConfig

        risk_cfg = PortfolioRiskConfig.model_validate_json(raw['risk_config_json'])
        symbols = snap.symbols or ['SNDK', 'MU', 'NVDA', 'AMD']
        exec_iv: Interval = snap.execution_interval
        cfg = self.settings_store.load()

        model = await asyncio.to_thread(self.registry.load_model, snap.model_version)
        exit_profile = ExitProfile(**model.manifest.exit_profile) if model.manifest.exit_profile else None

        # 拉取监控标的池实时报价与多周期 K 线（与仓储历史无缝拼接确保指标充分预热）
        quotes = await self.market.quotes(symbols, cfg)
        quote_map = {q.symbol: q for q in quotes}

        async def _load_symbol_tf(sym: str) -> dict[str, Any]:
            intervals: tuple[Interval, ...] = ('15m', '1h', '1d') if exec_iv == '15m' else ('5m', '15m', '1h', '1d')
            responses = await asyncio.gather(*(self.market.candles(sym, iv, cfg) for iv in intervals), return_exceptions=True)
            return dict(zip(intervals, responses))

        tf_results = await asyncio.gather(*(_load_symbol_tf(sym) for sym in symbols), return_exceptions=True)
        macro_symbols = [*BENCHMARK_SYMBOLS, *MACRO_REGIME_SYMBOLS]
        macro_results = await asyncio.gather(
            *(self.market.candles(sym, '1d', cfg) for sym in macro_symbols), return_exceptions=True,
        )

        now_ts = int(time.time())

        # 先在查询层排除未来开柱，避免它们占用有限的指标预热窗口。
        def _merge_with_warehouse(sym: str, iv: Interval, live_series: Any) -> tuple[list[BarRecord], str]:
            wh_bars = self.warehouse.query_bars(
                sym, iv, rth_only=True, limit=240, end_ts=now_ts,
                start_ts=CONTINUOUS_DAILY_START_TS if iv == '1d' else None,
            )
            live_bars: list[BarRecord] = []
            src = 'warehouse'
            observed_at: int | None = None
            if not isinstance(live_series, BaseException) and getattr(live_series, 'candles', None):
                src = live_series.source
                observed_at = live_series.observed_at_ts
                live_bars = [b for b in _candles_to_bars(live_series.candles, iv) if b.time <= now_ts]
                if iv != '1d':
                    # 仅保留 RTH 以防止盘前盘后扭曲均线
                    live_bars = [b for b in live_bars if b.is_rth]
                else:
                    live_bars = [b for b in live_bars if b.time >= CONTINUOUS_DAILY_START_TS]
            if src == 'mock' and wh_bars:
                return wh_bars, 'warehouse'
            # 同一天的 UTC 午夜和美东开盘标签应合并，不能当作两个交易日。
            merged = {bar_available_ts(b.time, iv): b for b in wh_bars}
            for b in live_bars:
                ready = bar_available_ts(b.time, iv)
                # 收盘前拉取的缓存无法在跨越收盘边界后自动变成完整柱。
                if observed_at is not None and ready <= observed_at:
                    merged[ready] = b
                elif observed_at is None and ready not in merged:
                    merged[ready] = b
            return [merged[t] for t in sorted(merged)[-240:]], src

        def completed(rows: list[BarRecord], interval: Interval, cutoff: int) -> list[BarRecord]:
            return list(slice_available_bars(rows, [bar_available_ts(b.time, interval) for b in rows], cutoff))

        macro_daily: dict[str, list[BarRecord]] = {}
        macro_sources: dict[str, str] = {}
        for sym, res in zip(macro_symbols, macro_results):
            macro_daily[sym], macro_sources[sym] = await asyncio.to_thread(
                _merge_with_warehouse, sym, '1d', res if getattr(res, 'source', None) != 'mock' else None,
            )
        macro_cache: dict[date, tuple[MarketRegimeSnapshot, float | None, float | None]] = {}

        def model_macro(open_ts: int) -> tuple[MarketRegimeSnapshot, float | None, float | None]:
            day = datetime.fromtimestamp(open_ts, NY_TZ).date()
            if day not in macro_cache:
                daily = {sym: completed(rows, '1d', open_ts) for sym, rows in macro_daily.items()}
                macro_cache[day] = (
                    evaluate_market_regime(
                        daily, sources=macro_sources, now=datetime.fromtimestamp(open_ts, UTC),
                        vix_block_level=risk_cfg.vix_block_level, vix_spike_block_pct=risk_cfg.vix_spike_block_pct,
                    ),
                    window_return_pct(daily['SMH'], 5), window_return_pct(daily['QQQ'], 20),
                )
            return macro_cache[day]

        cash = snap.cash
        realized_pnl = snap.realized_pnl
        positions_map: dict[str, OpenPositionState] = {
            p.symbol: OpenPositionState(
                symbol=p.symbol,
                shares=p.shares,
                avg_cost=p.avg_cost,
                current_price=p.current_price,
                stop_loss_price=p.stop_loss_price,
                take_profit_price=p.take_profit_price,
                opened_at=p.opened_at,
                bars_held=0,
                max_hold_bars=36,
                strategy_id=p.strategy_id,
                entry_atr=max(0.5, p.avg_cost * 0.015),
            )
            for p in snap.positions
        }

        new_orders: list[LiveOrderRecord] = []
        new_signals: list[LiveSignalRecord] = []
        pool = StrategyPool(model.manifest.enabled_strategies or None, exit_profile=exit_profile)
        risk_mgr = PortfolioRiskManager(risk_cfg, allow_single_full_weight=(len(symbols) == 1))

        symbol_data: list[tuple[StrategyContext, float, str, float | None]] = []
        for sym, tf_res in zip(symbols, tf_results):
            if isinstance(tf_res, BaseException):
                continue
            raw_exec, src_exec = await asyncio.to_thread(_merge_with_warehouse, sym, exec_iv, tf_res[exec_iv])
            b_exec = completed(raw_exec, exec_iv, now_ts)
            if not b_exec:
                continue
            signal_open = b_exec[-1].time
            decision_ts = bar_available_ts(signal_open, exec_iv)
            if exec_iv == '15m':
                b_15 = b_exec
            else:
                raw_15, _ = await asyncio.to_thread(_merge_with_warehouse, sym, '15m', tf_res['15m'])
                b_15 = completed(raw_15, '15m', decision_ts)
            raw_hourly, _ = await asyncio.to_thread(_merge_with_warehouse, sym, '1h', tf_res['1h'])
            raw_daily, _ = await asyncio.to_thread(_merge_with_warehouse, sym, '1d', tf_res['1d'])
            b_1h = completed(raw_hourly, '1h', decision_ts)
            b_1d = completed(raw_daily, '1d', signal_open)
            regime, smh_5d, qqq_20d = model_macro(signal_open)
            q = quote_map.get(sym)
            # 最新报价不能改写已完成执行柱，否则线上与训练特征不一致。
            cur_px = round(q.price if q and q.source != 'mock' and q.price > 0 else b_exec[-1].close, 4)
            if q and q.source != 'mock' and q.price > 0:
                src_exec = q.source
            if sym in positions_map:
                positions_map[sym].current_price = cur_px
            ctx = StrategyContext(
                symbol=sym, execution_interval=exec_iv, exec_bars=b_exec,
                bars_15m=b_15, bars_1h=b_1h, bars_1d=b_1d, regime=regime,
                smh_5d_return_pct=smh_5d, stock_5d_return_pct=window_return_pct(b_1d, 5),
            )
            symbol_data.append((ctx, cur_px, src_exec, qqq_20d))

        # 1. 先检查已有模拟持仓止损 / 止盈 / 1h黄线破位退出
        for ctx, _, src_exec, _ in symbol_data:
            sym, b_1h, regime = ctx.symbol, ctx.bars_1h, ctx.regime
            if sym not in positions_map:
                continue
            pos = positions_map[sym]
            px = pos.current_price
            exit_reason: str | None = None
            exit_msg = ''
            if px <= pos.stop_loss_price:
                exit_reason = 'STOP_LOSS_ATR'
                exit_msg = f'实时价格 ${px:.2f} 触及硬止损防线 ${pos.stop_loss_price:.2f}'
            elif pos.take_profit_price is not None and px >= pos.take_profit_price:
                exit_reason = 'TAKE_PROFIT'
                exit_msg = f'实时价格 ${px:.2f} 达到目标止盈位 ${pos.take_profit_price:.2f}'
            elif len(b_1h) >= 114:
                y1h = calc_yellow_line([b.close for b in b_1h])[-1]
                if y1h is not None and px < y1h:
                    exit_reason = 'STOP_LOSS_YELLOW'
                    exit_msg = f'实时价格 ${px:.2f} 跌破 1h 知行黄线防守位 ${y1h:.2f}'

            if exit_reason is not None:
                notional = round(pos.shares * px, 2)
                pnl = round((px - pos.avg_cost) * pos.shares, 2)
                cash += notional
                realized_pnl += pnl
                exp = DecisionExplanation(
                    strategy_id=pos.strategy_id,
                    strategy_name='实时模拟风控平仓',
                    regime_check=regime.regime_label_cn,
                    entry_conditions=[exit_msg],
                    exit_plan={'fill_price': px, 'stop_loss': pos.stop_loss_price},
                    sub_scores=RuleSubScores(trend=0, pattern=0, volume=0, macro=0, total=0),
                    summary_cn=f'{sym} {exit_msg}，零费率纯净模拟卖出 {pos.shares} 股（已实现盈亏 ${pnl:+.2f}）。',
                )
                ord_rec = LiveOrderRecord(
                    order_id=f'live-ord-{uuid4().hex[:10]}',
                    session_id=session_id,
                    symbol=sym,
                    side='SELL',
                    fill_time=now_ts,
                    fill_price=round(px, 4),
                    shares=pos.shares,
                    notional=notional,
                    fee=0.0,
                    realized_pnl=pnl,
                    exit_reason=exit_reason,
                    explanation=exp,
                )
                new_orders.append(ord_rec)
                new_signals.append(
                    LiveSignalRecord(
                        signal_id=f'live-sig-{uuid4().hex[:10]}',
                        session_id=session_id,
                        symbol=sym,
                        timestamp=now_ts,
                        action='SELL_EXECUTED',
                        strategy_id=pos.strategy_id,
                        strategy_name='实时止损/止盈退出',
                        rule_score=100.0,
                        price=round(px, 4),
                        summary_cn=exp.summary_cn,
                        explanation=exp,
                    )
                )
                self._maybe_enqueue_ras(snap.notify_ras, sym, 'SELL', pos.shares, px, snap.model_version, exp.summary_cn, src_exec)
                del positions_map[sym]

        # 2. 扫描新开多仓机会
        total_mv = sum(p.shares * p.current_price for p in positions_map.values())
        total_equity = cash + total_mv
        peak_equity = max(total_equity, snap.initial_capital)

        for ctx, cur_px, src_exec, qqq_20d in symbol_data:
            sym, regime = ctx.symbol, ctx.regime
            if len(ctx.exec_bars) < 35 or len(ctx.bars_1d) < 30 or len(ctx.bars_1h) < 30:
                continue
            best = pool.best_signal(ctx)
            if best is None:
                new_signals.append(
                    LiveSignalRecord(
                        signal_id=f'live-sig-{uuid4().hex[:10]}',
                        session_id=session_id,
                        symbol=sym,
                        timestamp=now_ts,
                        action='WATCH',
                        strategy_id='SCAN',
                        strategy_name='多策略实时巡检',
                        rule_score=0.0,
                        price=round(cur_px, 4),
                        summary_cn=f'{sym} 当前价格 ${cur_px:.2f}，大盘 {regime.regime_label_cn}，暂未触发 S1~S5 白盒买点。',
                    )
                )
                continue

            feat = extract_features(
                ctx, rule_score_total=best.explanation.sub_scores.total,
                strategy_id=best.strategy_id, qqq_20d_return_pct=qqq_20d,
            )
            score_res = model.score_candidate(feat, best)
            exp_full = best.explanation.model_copy(update={'shap_top5': score_res.shap_top5})

            if not score_res.approved:
                new_signals.append(
                    LiveSignalRecord(
                        signal_id=f'live-sig-{uuid4().hex[:10]}',
                        session_id=session_id,
                        symbol=sym,
                        timestamp=now_ts,
                        action='REJECTED',
                        strategy_id=best.strategy_id,
                        strategy_name=best.strategy_name,
                        rule_score=best.explanation.sub_scores.total,
                        win_probability=score_res.win_probability,
                        price=round(cur_px, 4),
                        summary_cn=f'{sym} 触发 {best.strategy_name}，但被模型过滤拦截：{score_res.reject_reason}',
                        explanation=exp_full,
                    )
                )
                continue

            stop, take = (
                fill_exit_levels(best, cur_px, exit_profile.max_stop_pct)
                if exit_profile is not None else (best.stop_loss_price, best.take_profit_price)
            )
            exp_full = exp_full.model_copy(update={'exit_plan': {
                **exp_full.exit_plan, 'hard_stop_price': stop, 'take_profit_price': take,
            }})
            sizing = risk_mgr.size_buy_order(
                symbol=sym,
                entry_price=cur_px,
                stop_loss_price=stop,
                cash=cash,
                total_equity=total_equity,
                peak_equity=peak_equity,
                positions=positions_map,
                regime=regime,
                model_weight_hint=score_res.position_weight,
                universe_size=len(symbols),
            )
            if not sizing.allowed or sizing.target_shares <= 0:
                new_signals.append(
                    LiveSignalRecord(
                        signal_id=f'live-sig-{uuid4().hex[:10]}',
                        session_id=session_id,
                        symbol=sym,
                        timestamp=now_ts,
                        action='REJECTED',
                        strategy_id=best.strategy_id,
                        strategy_name=best.strategy_name,
                        rule_score=best.explanation.sub_scores.total,
                        win_probability=score_res.win_probability,
                        price=round(cur_px, 4),
                        summary_cn=f'{sym} {best.strategy_name} 模型通过（胜率 {score_res.win_probability*100:.1f}%），风控拦截：{sizing.reason}',
                        explanation=exp_full,
                    )
                )
                continue

            notional = round(sizing.target_shares * cur_px, 2)
            cash -= notional
            positions_map[sym] = OpenPositionState(
                symbol=sym,
                shares=sizing.target_shares,
                avg_cost=round(cur_px, 4),
                current_price=round(cur_px, 4),
                stop_loss_price=stop,
                take_profit_price=take,
                opened_at=now_ts,
                bars_held=0,
                max_hold_bars=best.max_hold_bars,
                strategy_id=best.strategy_id,
                entry_atr=best.atr14,
            )
            ord_rec = LiveOrderRecord(
                order_id=f'live-ord-{uuid4().hex[:10]}',
                session_id=session_id,
                symbol=sym,
                side='BUY',
                fill_time=now_ts,
                fill_price=round(cur_px, 4),
                shares=sizing.target_shares,
                notional=notional,
                fee=0.0,
                win_probability=score_res.win_probability,
                explanation=exp_full,
            )
            new_orders.append(ord_rec)
            new_signals.append(
                LiveSignalRecord(
                    signal_id=f'live-sig-{uuid4().hex[:10]}',
                    session_id=session_id,
                    symbol=sym,
                    timestamp=now_ts,
                    action='BUY_EXECUTED',
                    strategy_id=best.strategy_id,
                    strategy_name=best.strategy_name,
                    rule_score=best.explanation.sub_scores.total,
                    win_probability=score_res.win_probability,
                    price=round(cur_px, 4),
                    summary_cn=f'{exp_full.summary_cn} 模拟买入 {sizing.target_shares} 股 @ ${cur_px:.2f}。',
                    explanation=exp_full,
                )
            )
            self._maybe_enqueue_ras(snap.notify_ras, sym, 'BUY', sizing.target_shares, cur_px, snap.model_version, exp_full.summary_cn, src_exec)

        # 持久化最新持仓、资金与信号流
        persisted_positions: list[LivePositionRecord] = []
        for p in positions_map.values():
            mv = p.shares * p.current_price
            cb = p.shares * p.avg_cost
            upnl = mv - cb
            upnl_pct = (upnl / cb * 100.0) if cb > 0 else 0.0
            dist_stop = ((p.current_price - p.stop_loss_price) / p.current_price * 100.0) if p.current_price > 0 else 0.0
            persisted_positions.append(
                LivePositionRecord(
                    symbol=p.symbol,
                    sector=symbol_to_sector(p.symbol),
                    shares=p.shares,
                    avg_cost=round(p.avg_cost, 4),
                    current_price=round(p.current_price, 4),
                    market_value=round(mv, 2),
                    unrealized_pnl=round(upnl, 2),
                    unrealized_pnl_pct=round(upnl_pct, 2),
                    stop_loss_price=round(p.stop_loss_price, 4),
                    take_profit_price=round(p.take_profit_price, 4) if p.take_profit_price else None,
                    dist_to_stop_pct=round(dist_stop, 2),
                    strategy_id=p.strategy_id,
                    opened_at=p.opened_at,
                )
            )

        await asyncio.to_thread(
            self.ledger.record_live_execution,
            session_id=session_id,
            cash=round(cash, 2),
            realized_pnl=round(realized_pnl, 2),
            positions=persisted_positions,
            new_orders=new_orders,
            new_signals=new_signals,
        )
        updated = await asyncio.to_thread(self.ledger.get_live_snapshot, session_id)
        assert updated is not None
        return updated

    def _maybe_enqueue_ras(
        self,
        notify_ras: bool,
        symbol: str,
        side: str,
        shares: int,
        price: float,
        model_version: str,
        summary_cn: str,
        source: str,
    ) -> None:
        if not notify_ras or self.get_relay_route is None:
            return
        route = self.get_relay_route()
        if route is None:
            return
        side_cn = '模拟买入' if side == 'BUY' else '模拟卖出'
        self.storage.record_sim_signal_event(
            symbol=symbol,
            side=side,
            summary=f'[模型模拟盘] {symbol} {side_cn} {shares}股 @ ${price:.2f}',
            payload_dict={
                'symbol': symbol,
                'side': side,
                'shares': shares,
                'price': round(price, 4),
                'model_version': model_version,
                'summary_cn': summary_cn,
                'source': source,
            },
            relay_route=route,
        )

    async def scan_running_live_sessions(self) -> None:
        session_ids = await asyncio.to_thread(self.ledger.list_running_session_ids)
        for sid in session_ids:
            try:
                await self.step_live_session(sid)
            except Exception:
                continue
