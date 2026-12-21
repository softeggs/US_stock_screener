"""基于本地 DuckDB 历史数仓的 2+2 固化纯规则回放引擎。

严格遵循零未来函数与零训练模型原则：
- 仅复用 backend/app/watch_rules/ 已入库的规则计算函数，杜绝口径漂移；
- 严格次柱开盘成交（平台突破于次交易日首根 1h 开盘介入，BOLL+RSI 于下一根 1h 开盘介入）；
- 完整保留所有盈利与亏损触发点（含隔夜跳空击穿止损），并自动生成盈亏原因归因；
- 严格隔离汇丰实盘持仓与下单接口。
"""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    import duckdb

from .cross_predictor import _rsi
from .defense_lines import calc_double_ema, calc_yellow_line, evaluate_defense_lines
from .schemas import Candle, Interval
from .storage import Storage
from .watch_rules.base import NY, market_day
from .watch_rules.boll_rsi_resonance.rule import (
    Parameters as BollRsiParams,
    _build_daily_trend_index,
    _build_qqq_ma50_index,
    _calc_boll,
    _detect_entry,
    _lookup_prior,
    _open_position,
    _step_position,
)
from .watch_rules.platform_breakout.rule import Parameters as PlatformBreakoutParams

# 预设标的池常量（与 2+2 推荐配置严格一致）
CORE13_SYMBOLS: tuple[str, ...] = (
    'NVDA', 'TSM', 'MU', 'META', 'GOOGL', 'MSFT',
    'ORCL', 'ANET', 'AVGO', 'AMZN', 'PLTR', 'INTC', 'SNDK',
)
CORE14_SYMBOLS: tuple[str, ...] = (*CORE13_SYMBOLS, 'AMD')
ALL25_TECH_SYMBOLS: tuple[str, ...] = (
    'SNDK', 'MU', 'WDC', 'STX', 'PSTG', 'NTAP',
    'NVDA', 'AMD', 'AVGO', 'INTC', 'TSM', 'ASML', 'MRVL', 'ARM', 'AMAT', 'LRCX', 'KLAC',
    'MSFT', 'META', 'GOOGL', 'AMZN', 'PLTR', 'ORCL', 'ANET', 'VRT',
)
BENCHMARK_SYMBOL = 'QQQ'
MAX_HOLD_1H_BARS = 90

# 内置 2024-12 ~ 2026-12 美联储 FOMC 议息会议决议日，用于离线的事件风险窗口标注
BUILTIN_FOMC_DATES: tuple[str, ...] = (
    '2024-12-18',
    '2025-01-29', '2025-03-19', '2025-05-07', '2025-06-18',
    '2025-07-30', '2025-09-17', '2025-10-29', '2025-12-10',
    '2026-01-28', '2026-03-18', '2026-04-29', '2026-06-17',
    '2026-07-29', '2026-09-16', '2026-10-28', '2026-12-09',
)

PoolPreset = Literal['core13', 'core14', 'all25', 'custom']
OffensiveRuleId = Literal['boll_rsi_resonance', 'platform_breakout']

PRESET_POOLS: dict[str, dict[str, Any]] = {
    'core13': {
        'id': 'core13',
        'label': '推荐 13 股（去 AMD）',
        'description': '核心科技股池剔除历史高回撤拖累标的 AMD，对应 2+2 最佳推荐方案。',
        'symbols': list(CORE13_SYMBOLS),
    },
    'core14': {
        'id': 'core14',
        'label': '核心 14 股（含 AMD）',
        'description': '与早期回归口径一致的 14 只核心美股科技股（包含 AMD）。',
        'symbols': list(CORE14_SYMBOLS),
    },
    'all25': {
        'id': 'all25',
        'label': '全量 25 股科技池',
        'description': '数仓内全部存储（6）+ 芯片半导体（11）+ 人工智能（8）共 25 只个股。',
        'symbols': list(ALL25_TECH_SYMBOLS),
    },
}

EXIT_REASON_LABELS: dict[str, str] = {
    'trailing_3p_stop': '初始 -3% 硬止损',
    'trailing_3p_exit': '三参数追踪止盈',
    'max_hold_exit': '满 90 柱到期离场',
    'open_at_end': '期末仍持仓（浮盈亏）',
}

RULE_LABELS: dict[str, str] = {
    'boll_rsi_resonance': 'BOLL+RSI 方案B',
    'platform_breakout': '平台整理突破',
    'defense_lines': '知行双线防守',
    'event_calendar': '关键日历提醒',
}


def default_warehouse_path() -> Path:
    """获取跨工作树共享的本地 DuckDB 历史数仓路径。"""
    raw = os.environ.get('QUANT_REGISTRY_DIR', '').strip()
    base = Path(raw).expanduser() if raw else Path.home() / '.us_stock_screener' / 'registry'
    return base / 'market_warehouse.duckdb'


def _round_opt(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _date_to_start_ts(d: date) -> int:
    return int(datetime.combine(d, time(0, 0), tzinfo=NY).timestamp())


def _date_to_end_ts(d: date) -> int:
    return int(datetime.combine(d, time(23, 59, 59), tzinfo=NY).timestamp())


def _format_ny(ts: int) -> str:
    return datetime.fromtimestamp(ts, NY).strftime('%Y-%m-%d %H:%M')


def _format_ny_day(ts: int) -> str:
    return datetime.fromtimestamp(ts, NY).strftime('%Y-%m-%d')


def _normalize_symbol_list(symbols: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in symbols:
        sym = raw.strip().upper()
        if not sym or sym.startswith('^') or sym in seen:
            continue
        seen.add(sym)
        cleaned.append(sym)
    return cleaned[:50]


def _build_strategy_spec() -> dict[str, Any]:
    """返回当前固化 2+2 纯规则策略的结构化说明（不含任何训练模型）。"""
    boll_p = BollRsiParams()
    pb_p = PlatformBreakoutParams()
    return {
        'name': '2+2 固化纯规则组合（方案 2+）',
        'version': 'rules-only-v1.1.0',
        'model_included': False,
        'execution_model': '严格无前视 · 次柱/次日开盘成交 · 单票不重叠 · 默认双边 20bp 手续费与滑点',
        'exit_policy': f'统一三参数追踪出场：初始硬止损 -{boll_p.stop_pct:.1f}% / 激活目标 +{boll_p.target_pct:.1f}% / 创新高后预留利润 {boll_p.retain_profit_pct:.0f}% / 最长持有 {MAX_HOLD_1H_BARS} 根 1h 柱',
        'rules': [
            {
                'rule_id': 'boll_rsi_resonance',
                'role': '进攻主力',
                'name': '布林+RSI震荡共振（方案 B）',
                'version': '1.1.0',
                'interval': boll_p.interval,
                'summary': '前一日日线知行多头且 QQQ > MA50 双门控；1h BOLL(20, 2.0) 收复下轨与 RSI(14) 上穿 40 回 [40, 60] 严格同柱共振抄底。',
                'params': {
                    'boll_period': boll_p.boll_period,
                    'boll_std': boll_p.boll_std,
                    'rsi_period': boll_p.rsi_period,
                    'rsi_low': boll_p.rsi_low,
                    'rsi_high': boll_p.rsi_high,
                    'stop_pct': boll_p.stop_pct,
                    'target_pct': boll_p.target_pct,
                    'retain_profit_pct': boll_p.retain_profit_pct,
                },
            },
            {
                'rule_id': 'platform_breakout',
                'role': '进攻补位',
                'name': '平台整理突破',
                'version': '1.0.0',
                'interval': '1d',
                'summary': f'日线前 {pb_p.platform_days} 日箱体振幅 ≤ {pb_p.range_pct_max:.1f}%，收盘突破箱体上沿、量比 ≥ {pb_p.vol_ratio_min:.1f}x 且涨幅 ≥ {pb_p.min_change_pct:.1f}%；次交易日首根 1h 开盘介入。',
                'params': {
                    'platform_days': pb_p.platform_days,
                    'range_pct_max': pb_p.range_pct_max,
                    'vol_ratio_min': pb_p.vol_ratio_min,
                    'min_change_pct': pb_p.min_change_pct,
                },
            },
            {
                'rule_id': 'defense_lines',
                'role': '防守护栏',
                'name': '知行双线',
                'version': '1.0.0',
                'interval': '1d',
                'summary': '仅针对持仓期间标注接近或跌破白线（双层 EMA10）/ 黄线（四均线多空线）的中期防线提醒，不改变入场信号。',
                'params': {'warn_threshold_pct': 1.5},
            },
            {
                'rule_id': 'event_calendar',
                'role': '避险护栏',
                'name': '关键日历提醒',
                'version': '1.0.0',
                'interval': '1d',
                'summary': '整合本地已登记日程与内置 2024-12 ~ 2026-12 FOMC 会议日期，在提前 3 天窗口内标注重大事件风险，辅助规避跳空缺口。',
                'params': {'lead_days': 3},
            },
        ],
    }


class RuleReplayRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    pool: PoolPreset = 'core13'
    symbols: list[str] = Field(default_factory=list)
    start_date: str | None = None
    end_date: str | None = None
    fee_bps: float = Field(default=20.0, ge=0.0, le=200.0)
    max_slots: int = Field(default=4, ge=1, le=20)
    enabled_rules: list[OffensiveRuleId] = Field(
        default_factory=lambda: ['boll_rsi_resonance', 'platform_breakout']
    )
    include_defense_guard: bool = True
    include_event_guard: bool = True


class ReplayTrade(BaseModel):
    trade_id: str
    symbol: str
    rule_id: OffensiveRuleId
    rule_name: str
    signal_time: int
    signal_date: str
    entry_time: int
    entry_date: str
    entry_price: float
    exit_time: int
    exit_date: str
    exit_price: float
    exit_reason: str
    exit_reason_label: str
    bars_held: int
    holding_days: float
    gross_pnl_pct: float
    fee_pct: float
    net_pnl_pct: float
    is_win: bool
    is_open_at_end: bool
    hard_stop: float
    target_line: float
    final_exit_line: float
    mfe_pct: float
    mae_pct: float
    gap_slippage_pct: float
    activated: bool
    daily_trend_bull: bool | None
    qqq_bull: bool | None
    box_high: float | None = None
    box_low: float | None = None
    vol_ratio: float | None = None
    change_pct: float | None = None
    defense_warnings: list[str] = Field(default_factory=list)
    event_warnings: list[str] = Field(default_factory=list)
    portfolio_accepted: bool = True
    attribution_code: str
    attribution_label: str
    attribution_detail: str


class ReplayTimelineEvent(BaseModel):
    event_id: str
    symbol: str
    time: int
    date_label: str
    event_type: Literal['ENTRY', 'EXIT_WIN', 'EXIT_LOSS', 'DEFENSE_WARN', 'EVENT_WARN']
    rule_id: str
    rule_name: str
    price: float | None = None
    title: str
    detail: str
    pnl_pct: float | None = None
    trade_id: str | None = None
    severity: Literal['info', 'win', 'loss', 'warn'] = 'info'


class ReplayAttributionItem(BaseModel):
    code: str
    label: str
    count: int
    share_pct: float
    avg_pnl_pct: float
    total_pnl_pct: float
    detail: str


class ReplayRuleStats(BaseModel):
    rule_id: str
    rule_name: str
    trade_count: int
    win_count: int
    loss_count: int
    win_rate_pct: float
    profit_factor: float | None
    avg_pnl_pct: float
    total_simple_pnl_pct: float
    avg_win_pct: float
    avg_loss_pct: float
    avg_holding_days: float
    max_win_pct: float | None
    max_loss_pct: float | None


class ReplaySymbolStats(BaseModel):
    symbol: str
    trade_count: int
    win_count: int
    loss_count: int
    boll_count: int
    breakout_count: int
    win_rate_pct: float
    profit_factor: float | None
    avg_pnl_pct: float
    total_simple_pnl_pct: float
    max_win_pct: float | None
    max_loss_pct: float | None
    defense_warn_count: int
    event_warn_count: int


class ReplayMonthlyStats(BaseModel):
    month: str
    trade_count: int
    win_count: int
    loss_count: int
    win_rate_pct: float
    avg_pnl_pct: float
    total_simple_pnl_pct: float


class ReplayEquityPoint(BaseModel):
    time: int
    date: str
    equity: float
    return_pct: float
    drawdown_pct: float
    active_slots: int


class ReplayBenchmarkPoint(BaseModel):
    time: int
    date: str
    return_pct: float


class ReplaySummary(BaseModel):
    total_trades: int
    win_count: int
    loss_count: int
    open_at_end_count: int
    overlapped_signal_count: int
    months_covered: float
    monthly_frequency: float
    win_rate_pct: float
    profit_factor: float | None
    payoff_ratio: float | None
    avg_pnl_pct: float
    avg_win_pct: float
    avg_loss_pct: float
    total_simple_pnl_pct: float
    max_win_pct: float | None
    max_loss_pct: float | None
    avg_holding_days: float
    portfolio_accepted_trades: int
    portfolio_skipped_trades: int
    portfolio_total_return_pct: float
    portfolio_max_drawdown_pct: float
    benchmark_return_pct: float
    benchmark_symbol: str = BENCHMARK_SYMBOL
    rule_breakdown: list[ReplayRuleStats]
    exit_reason_breakdown: list[dict[str, Any]]
    win_attribution_breakdown: list[ReplayAttributionItem]
    loss_attribution_breakdown: list[ReplayAttributionItem]
    monthly_breakdown: list[ReplayMonthlyStats]


class RuleReplayResult(BaseModel):
    strategy_spec: dict[str, Any]
    pool: PoolPreset
    symbols: list[str]
    start_date: str
    end_date: str
    fee_bps: float
    max_slots: int
    enabled_rules: list[OffensiveRuleId]
    include_defense_guard: bool
    include_event_guard: bool
    summary: ReplaySummary
    symbol_stats: list[ReplaySymbolStats]
    equity_curve: list[ReplayEquityPoint]
    benchmark_curve: list[ReplayBenchmarkPoint]
    trades: list[ReplayTrade]
    events: list[ReplayTimelineEvent]
    warnings: list[str] = Field(default_factory=list)


class ReplayKlineBar(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class ReplayIndicatorPoint(BaseModel):
    time: int
    value: float


class RuleReplayKlineResult(BaseModel):
    symbol: str
    interval: Literal['1h', '1d']
    start_date: str
    end_date: str
    bars: list[ReplayKlineBar]
    indicators: dict[str, list[ReplayIndicatorPoint]]


def _calc_pf(values: list[float]) -> float | None:
    gross_win = sum(v for v in values if v > 0)
    gross_loss = abs(sum(v for v in values if v <= 0))
    if gross_loss == 0:
        return round(gross_win, 2) if gross_win > 0 else None
    return round(gross_win / gross_loss, 2)


def _calc_stats_bucket(values: list[float], hold_days: list[float]) -> dict[str, Any]:
    n = len(values)
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v <= 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    return {
        'trade_count': n,
        'win_count': len(wins),
        'loss_count': len(losses),
        'win_rate_pct': round(len(wins) / n * 100.0, 2) if n else 0.0,
        'profit_factor': _calc_pf(values),
        'avg_pnl_pct': round(sum(values) / n, 2) if n else 0.0,
        'total_simple_pnl_pct': round(sum(values), 2),
        'avg_win_pct': round(avg_win, 2),
        'avg_loss_pct': round(avg_loss, 2),
        'avg_holding_days': round(sum(hold_days) / n, 1) if n else 0.0,
        'max_win_pct': round(max(values), 2) if values else None,
        'max_loss_pct': round(min(values), 2) if values else None,
    }


def _classify_attribution(
    *,
    rule_id: OffensiveRuleId,
    exit_reason: str,
    net_pnl_pct: float,
    gap_slippage_pct: float,
    activated: bool,
    daily_trend_bull: bool | None,
    qqq_bull: bool | None,
    mfe_pct: float,
    mae_pct: float,
    change_pct: float | None,
    event_warnings: list[str],
) -> tuple[str, str, str]:
    """根据规则类型、出场路径、市场环境与极值回撤自动归因每笔盈利或亏损。"""
    if net_pnl_pct > 0:
        if rule_id == 'platform_breakout':
            if activated or exit_reason == 'trailing_3p_exit':
                return (
                    'win_breakout_run',
                    '平台蓄势有效放量突破',
                    f'窄幅箱体突破后动能延续，最高浮盈 +{mfe_pct:.2f}%，激活三参数追踪止盈锁定 +{net_pnl_pct:.2f}%。',
                )
            return (
                'win_max_hold_trend',
                '温和趋势延续到期收盈',
                f'平台突破后未触及 -3% 硬止损，区间最高 +{mfe_pct:.2f}%，稳步收盈 +{net_pnl_pct:.2f}%。',
            )
        if activated or exit_reason == 'trailing_3p_exit':
            return (
                'win_3p_trend_run',
                '顺势回调 + 三参数让利润奔跑',
                f'双多头门控下 1h 共振抄底，突破 +6% 后由 70% 追踪线抬升离场，最高 +{mfe_pct:.2f}%，实得 +{net_pnl_pct:.2f}%。',
            )
        return (
            'win_max_hold_trend',
            '温和趋势延续到期收盈',
            f'抄底后保持在止损线上方运行，最高浮盈 +{mfe_pct:.2f}%，最终稳步收盈 +{net_pnl_pct:.2f}%。',
        )

    # 亏损归因：优先识别最显著的亏损机制
    if exit_reason == 'trailing_3p_stop' and (gap_slippage_pct >= 0.35 or net_pnl_pct <= -3.8):
        ev_note = f'（持仓命中事件窗口：{event_warnings[0]}）' if event_warnings else ''
        return (
            'loss_gap_through_stop',
            '隔夜跳空/消息缺口击穿止损',
            f'触发初始 -3% 硬止损时开盘跳空穿线（额外滑点 {gap_slippage_pct:.2f}%），实亏 {net_pnl_pct:.2f}%{ev_note}。',
        )

    if rule_id == 'platform_breakout':
        if qqq_bull is False or daily_trend_bull is False:
            bad_ctx = 'QQQ 低于 MA50' if qqq_bull is False else '个股日线非知行多头'
            return (
                'loss_breakout_regime_mismatch',
                '逆势平台假突破（缺少趋势护栏）',
                f'平台突破未叠加多头门控，入场时 {bad_ctx}，突破缺乏持续买盘跟进而回落（{net_pnl_pct:.2f}%）。',
            )
        chg_txt = f'突破当日已涨 +{change_pct:.2f}%，' if change_pct is not None and change_pct >= 3.0 else ''
        return (
            'loss_breakout_chase_fail',
            '放量突破次日追高回吐（假突破）',
            f'{chg_txt}次日开盘介入后最高仅 +{mfe_pct:.2f}% 即遇抛压跌破箱体上沿并触发止损（{net_pnl_pct:.2f}%）。',
        )

    if exit_reason in ('max_hold_exit', 'open_at_end'):
        return (
            'loss_time_decay',
            '横盘磨耗到期小亏',
            f'持仓期间最高仅 +{mfe_pct:.2f}%、最低 {mae_pct:.2f}%，始终未能走出趋势波段，到期小亏 {net_pnl_pct:.2f}%。',
        )

    return (
        'loss_pullback_false_bounce',
        '顺势回调抄底演变为趋势转弱（假反弹）',
        f'BOLL+RSI 抄底触发后反抽乏力（最高仅 +{mfe_pct:.2f}%），随后跌穿 -3% 硬止损（实亏 {net_pnl_pct:.2f}%）。',
    )


class RuleReplayService:
    """只读历史规则回放服务，直接消费本地 DuckDB 数仓与现网 watch_rules 计算函数。"""

    def __init__(self, storage: Storage | None = None, warehouse_path: Path | None = None) -> None:
        self.storage = storage
        self.warehouse_path = warehouse_path or default_warehouse_path()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        try:
            import duckdb
        except ModuleNotFoundError as exc:
            raise FileNotFoundError('未安装可选依赖 duckdb，历史规则回放功能暂不可用') from exc
        if not self.warehouse_path.exists():
            raise FileNotFoundError(f'本地历史数仓不存在：{self.warehouse_path}')
        return duckdb.connect(str(self.warehouse_path), read_only=True)

    def _load_bars(
        self,
        con: duckdb.DuckDBPyConnection,
        symbol: str,
        interval: Interval,
        min_ts: int | None = None,
        max_ts: int | None = None,
    ) -> list[Candle]:
        clauses = ['symbol = ?', 'interval = ?', 'is_rth = true']
        params: list[Any] = [symbol, interval]
        if min_ts is not None:
            clauses.append('time >= ?')
            params.append(min_ts)
        if max_ts is not None:
            clauses.append('time <= ?')
            params.append(max_ts)
        sql = (
            f"SELECT time, open, high, low, close, volume FROM bars "
            f"WHERE {' AND '.join(clauses)} ORDER BY time ASC"
        )
        rows = con.execute(sql, params).fetchall()
        # 严格按时间戳去重，避免轻量图表组件报错。
        dedup: dict[int, Candle] = {}
        for r in rows:
            ts = int(r[0])
            dedup[ts] = Candle(
                time=ts,
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                volume=float(r[5] or 0.0),
            )
        return [dedup[k] for k in sorted(dedup)]

    def _load_calendar_events(self) -> list[tuple[str | None, date, int, str]]:
        """整合内置 FOMC 与 screener.db 已登记的 event_calendar 事件。"""
        events: list[tuple[str | None, date, int, str]] = [
            (None, date.fromisoformat(ds), 3, f'FOMC 议息决议 ({ds})')
            for ds in BUILTIN_FOMC_DATES
        ]
        if self.storage is None:
            return events
        try:
            cfg = self.storage.watch_rule_config('event_calendar')
            if cfg is None:
                return events
            raw_json = cfg.params.get('events_json', '[]')
            parsed = json.loads(str(raw_json))
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    r_date = str(item.get('remind_date', '')).strip()
                    if not r_date:
                        continue
                    sym = str(item.get('symbol', '')).strip().upper() or None
                    ev_type = str(item.get('event_type', '事件'))
                    lead = max(0, min(30, int(item.get('lead_days', 3))))
                    events.append((sym, date.fromisoformat(r_date), lead, f'{ev_type} ({r_date})'))
        except Exception:
            # 读取自定义日历失败不应阻断历史规则回放主流程。
            pass
        return events

    def _available_range(self, con: duckdb.DuckDBPyConnection) -> tuple[str | None, str | None, list[str]]:
        row = con.execute(
            "SELECT MIN(time), MAX(time) FROM bars WHERE interval = '1h' AND is_rth = true AND symbol = 'QQQ'"
        ).fetchone()
        if not row or row[0] is None or row[1] is None:
            return None, None, []
        min_d = datetime.fromtimestamp(int(row[0]), NY).date()
        max_d = datetime.fromtimestamp(int(row[1]), NY).date()
        sym_rows = con.execute(
            "SELECT DISTINCT symbol FROM bars WHERE interval = '1h' AND is_rth = true ORDER BY symbol"
        ).fetchall()
        return min_d.isoformat(), max_d.isoformat(), [str(r[0]) for r in sym_rows]

    def meta(self) -> dict[str, Any]:
        """返回数仓覆盖区间、预设标的池、入库规则摘要与 2+2 固化策略说明。"""
        warehouse_exists = self.warehouse_path.exists()
        min_date: str | None = None
        max_date: str | None = None
        available_symbols: list[str] = []
        if warehouse_exists:
            try:
                con = self._connect()
            except FileNotFoundError:
                warehouse_exists = False
            else:
                try:
                    min_date, max_date, available_symbols = self._available_range(con)
                finally:
                    con.close()

        default_end = max_date or date.today().isoformat()
        try:
            end_d = date.fromisoformat(default_end)
            default_start = (end_d - timedelta(days=730)).isoformat()
            if min_date and default_start < min_date:
                default_start = min_date
        except ValueError:
            default_start = '2024-12-18'

        stored_rules: list[dict[str, Any]] = []
        if self.storage is not None:
            for rid in ('boll_rsi_resonance', 'platform_breakout', 'defense_lines', 'event_calendar'):
                cfg = self.storage.watch_rule_config(rid)
                stored_rules.append({
                    'rule_id': rid,
                    'rule_name': RULE_LABELS.get(rid, rid),
                    'stored': cfg is not None,
                    'enabled': bool(cfg.enabled) if cfg is not None else False,
                    'scope': cfg.scope if cfg is not None else None,
                })

        return {
            'warehouse_exists': warehouse_exists,
            'warehouse_path': str(self.warehouse_path),
            'min_date': min_date,
            'max_date': max_date,
            'default_start_date': default_start,
            'default_end_date': default_end,
            'available_symbols_count': len(available_symbols),
            'pools': list(PRESET_POOLS.values()),
            'stored_rules': stored_rules,
            'strategy_spec': _build_strategy_spec(),
        }

    def _resolve_symbols(self, req: RuleReplayRequest) -> list[str]:
        if req.pool == 'custom':
            return _normalize_symbol_list(req.symbols)
        preset = PRESET_POOLS.get(req.pool) or PRESET_POOLS['core13']
        return list(preset['symbols'])

    def _event_hits_in_window(
        self,
        symbol: str,
        start_d: date,
        end_d: date,
        events: list[tuple[str | None, date, int, str]],
    ) -> list[tuple[date, str]]:
        matched: list[tuple[date, str]] = []
        seen: set[tuple[date, str]] = set()
        for ev_sym, ev_date, lead_days, label in events:
            if ev_sym is not None and ev_sym != symbol:
                continue
            win_start = ev_date - timedelta(days=lead_days)
            if win_start <= end_d and ev_date >= start_d:
                hit_d = max(start_d, win_start)
                key = (hit_d, label)
                if key not in seen:
                    seen.add(key)
                    matched.append(key)
        matched.sort(key=lambda x: x[0])
        return matched

    def run(self, req: RuleReplayRequest) -> RuleReplayResult:
        """执行从早到今的纯规则路径回放，完整保留亏损触发点并输出盈亏归因。"""
        symbols = self._resolve_symbols(req)
        if not symbols:
            raise ValueError('回放标的池不能为空')
        enabled_rules: list[OffensiveRuleId] = list(dict.fromkeys(req.enabled_rules))
        if not enabled_rules:
            raise ValueError('至少启用一条进攻规则（BOLL+RSI 方案B 或 平台整理突破）')

        boll_p = BollRsiParams()
        pb_p = PlatformBreakoutParams()
        fee_pct = round(req.fee_bps / 100.0, 4)
        calendar_events = self._load_calendar_events() if req.include_event_guard else []
        warnings: list[str] = []

        con = self._connect()
        try:
            min_avail, max_avail, avail_set_list = self._available_range(con)
            if not min_avail or not max_avail:
                raise ValueError('本地数仓暂无 1h 历史数据')
            avail_set = set(avail_set_list)

            end_d = date.fromisoformat(req.end_date) if req.end_date else date.fromisoformat(max_avail)
            start_d = (
                date.fromisoformat(req.start_date)
                if req.start_date
                else max(date.fromisoformat(min_avail), end_d - timedelta(days=730))
            )
            if start_d > end_d:
                raise ValueError('起始日期不能晚于结束日期')

            start_ts = _date_to_start_ts(start_d)
            end_ts = _date_to_end_ts(end_d)
            # 日线预热 220 自然日确保 114 日知行黄线与 QQQ MA50 在回放首日即有效
            warmup_1d_ts = _date_to_start_ts(start_d - timedelta(days=220))
            # 小时线预热 45 自然日确保 BOLL(20) 与 RSI(14) 预热完成
            warmup_1h_ts = _date_to_start_ts(start_d - timedelta(days=45))

            qqq_1d = self._load_bars(con, BENCHMARK_SYMBOL, '1d', warmup_1d_ts, end_ts)
            if not qqq_1d:
                raise ValueError('数仓缺失 QQQ 日线基准数据，无法执行大盘门控回放')
            qqq_idx = _build_qqq_ma50_index(qqq_1d)

            all_trades: list[ReplayTrade] = []
            all_events: list[ReplayTimelineEvent] = []
            overlapped_signals = 0
            symbol_warn_counts: dict[str, tuple[int, int]] = {}
            valid_symbols: list[str] = []

            for sym in symbols:
                if sym not in avail_set:
                    warnings.append(f'{sym} 在数仓中缺少 1h 数据，已跳过')
                    continue
                b1h = self._load_bars(con, sym, '1h', warmup_1h_ts, end_ts)
                b1d = self._load_bars(con, sym, '1d', warmup_1d_ts, end_ts)
                if len(b1h) < 40 or len(b1d) < 30:
                    warnings.append(f'{sym} 历史 K 线样本不足（1h={len(b1h)}, 1d={len(b1d)}），已跳过')
                    continue
                valid_symbols.append(sym)
                sym_trades, sym_events, sym_overlap, d_warns, e_warns = self._replay_symbol(
                    symbol=sym,
                    b1h=b1h,
                    b1d=b1d,
                    qqq_idx=qqq_idx,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    fee_pct=fee_pct,
                    enabled_rules=enabled_rules,
                    include_defense_guard=req.include_defense_guard,
                    include_event_guard=req.include_event_guard,
                    calendar_events=calendar_events,
                    boll_p=boll_p,
                    pb_p=pb_p,
                )
                all_trades.extend(sym_trades)
                all_events.extend(sym_events)
                overlapped_signals += sym_overlap
                symbol_warn_counts[sym] = (d_warns, e_warns)

            benchmark_curve = self._build_benchmark_curve(qqq_1d, start_ts, end_ts)
        finally:
            con.close()

        # 按时间从早到今严格排序
        all_trades.sort(key=lambda t: (t.entry_time, t.symbol, t.rule_id))
        all_events.sort(key=lambda e: (e.time, e.symbol, e.event_type))

        # 4 槽等权复利组合模拟（只计算有空余槽位的交易，但不删除任何单票亏损触发点）
        equity_curve, port_ret_pct, port_mdd_pct, accepted_cnt, skipped_cnt = self._simulate_portfolio(
            all_trades,
            max_slots=req.max_slots,
            benchmark_curve=benchmark_curve,
        )

        bench_ret_pct = benchmark_curve[-1].return_pct if benchmark_curve else 0.0
        months_covered = max(1.0, (end_d - start_d).days / 30.4375)
        summary = self._build_summary(
            trades=all_trades,
            months_covered=months_covered,
            overlapped_signals=overlapped_signals,
            accepted_cnt=accepted_cnt,
            skipped_cnt=skipped_cnt,
            port_ret_pct=port_ret_pct,
            port_mdd_pct=port_mdd_pct,
            bench_ret_pct=bench_ret_pct,
        )
        symbol_stats = self._build_symbol_stats(valid_symbols, all_trades, symbol_warn_counts)

        return RuleReplayResult(
            strategy_spec=_build_strategy_spec(),
            pool=req.pool,
            symbols=valid_symbols,
            start_date=start_d.isoformat(),
            end_date=end_d.isoformat(),
            fee_bps=req.fee_bps,
            max_slots=req.max_slots,
            enabled_rules=enabled_rules,
            include_defense_guard=req.include_defense_guard,
            include_event_guard=req.include_event_guard,
            summary=summary,
            symbol_stats=symbol_stats,
            equity_curve=equity_curve,
            benchmark_curve=benchmark_curve,
            trades=all_trades,
            events=all_events,
            warnings=warnings,
        )

    def _replay_symbol(
        self,
        *,
        symbol: str,
        b1h: list[Candle],
        b1d: list[Candle],
        qqq_idx: list[Any],
        start_ts: int,
        end_ts: int,
        fee_pct: float,
        enabled_rules: list[OffensiveRuleId],
        include_defense_guard: bool,
        include_event_guard: bool,
        calendar_events: list[tuple[str | None, date, int, str]],
        boll_p: BollRsiParams,
        pb_p: PlatformBreakoutParams,
    ) -> tuple[list[ReplayTrade], list[ReplayTimelineEvent], int, int, int]:
        daily_idx = _build_daily_trend_index(b1d)
        closes_1h = [b.close for b in b1h]
        _, upper, lower = _calc_boll(closes_1h, boll_p.boll_period, boll_p.boll_std)
        rsi_1h = _rsi(closes_1h, boll_p.rsi_period)

        # 预计算日线平台突破信号（严格使用已闭合日线及其前 N 日箱体）
        pb_by_day: dict[date, dict[str, Any]] = {}
        if 'platform_breakout' in enabled_rules:
            need = max(pb_p.platform_days + 2, 7)
            for j in range(need - 1, len(b1d)):
                last = b1d[j]
                prev = b1d[j - 1]
                box = b1d[j - pb_p.platform_days : j]
                box_hi = max(x.high for x in box)
                box_lo = min(x.low for x in box)
                if box_lo <= 0 or prev.close <= 0:
                    continue
                range_pct = (box_hi - box_lo) / box_lo * 100.0
                if range_pct > pb_p.range_pct_max or last.close <= box_hi:
                    continue
                avg_vol = sum(x.volume for x in b1d[j - 5 : j]) / 5.0
                vol_ratio = (last.volume / avg_vol) if avg_vol > 0 else 0.0
                chg_pct = (last.close - prev.close) / prev.close * 100.0
                if vol_ratio >= pb_p.vol_ratio_min and chg_pct >= pb_p.min_change_pct:
                    pb_by_day[market_day(last.time, '1d')] = {
                        'signal_time': last.time,
                        'box_high': round(box_hi, 4),
                        'box_low': round(box_lo, 4),
                        'range_pct': round(range_pct, 2),
                        'vol_ratio': round(vol_ratio, 2),
                        'change_pct': round(chg_pct, 2),
                    }

        # 预计算持仓期间知行双线防守预警（仅在持仓期间输出）
        defense_by_day: dict[date, tuple[int, str, str, float]] = {}
        if include_defense_guard:
            for j in range(114, len(b1d)):
                bar_d = b1d[j]
                if bar_d.time < start_ts or bar_d.time > end_ts:
                    continue
                ev = evaluate_defense_lines(symbol, '1d', b1d[: j + 1], source='local', warn_threshold_pct=1.5)
                if ev.status in ('PRE_BREAK_WHITE', 'BROKEN_WHITE', 'PRE_BREAK_YELLOW', 'BROKEN_YELLOW'):
                    d_key = market_day(bar_d.time, '1d')
                    reason_text = ev.reasons[0] if ev.reasons else ev.status
                    defense_by_day[d_key] = (bar_d.time, ev.status, reason_text, bar_d.close)

        trades: list[ReplayTrade] = []
        events: list[ReplayTimelineEvent] = []
        overlapped = 0
        defense_warn_count = 0
        event_warn_count = 0
        seen_pb_days: set[date] = set()

        min_i = max(boll_p.boll_period, boll_p.rsi_period) + 1
        i = min_i
        trade_seq = 0
        use_boll = 'boll_rsi_resonance' in enabled_rules
        use_pb = 'platform_breakout' in enabled_rules

        while i < len(b1h):
            bar = b1h[i]
            if bar.time < start_ts or bar.time > end_ts:
                i += 1
                continue

            cur_day = market_day(bar.time, '1h')
            prev_day = market_day(b1h[i - 1].time, '1h')

            triggered_rule: OffensiveRuleId | None = None
            entry_idx = -1
            signal_time = bar.time
            entry_price = 0.0
            pb_meta: dict[str, Any] | None = None
            daily_bull: bool | None = None
            qqq_bull: bool | None = None

            # 1) 优先检查前一日已闭合日线是否命中平台突破 -> 当日首根 1h 开盘介入
            if use_pb and prev_day < cur_day and prev_day in pb_by_day and prev_day not in seen_pb_days:
                seen_pb_days.add(prev_day)
                pb_meta = pb_by_day[prev_day]
                triggered_rule = 'platform_breakout'
                signal_time = int(pb_meta['signal_time'])
                entry_idx = i
                entry_price = bar.open
                dt_pt = _lookup_prior(daily_idx, cur_day, inclusive=False)
                qt_pt = _lookup_prior(qqq_idx, cur_day, inclusive=False)
                daily_bull = bool(dt_pt.is_bull) if dt_pt is not None else None
                qqq_bull = bool(qt_pt.is_bull) if qt_pt is not None else None
            # 2) 其次检查 BOLL+RSI 方案 B 严格同柱共振 -> 下一根 1h 开盘介入
            elif use_boll and i + 1 < len(b1h):
                side = _detect_entry(b1h, i, upper, lower, rsi_1h, boll_p)
                if side == 'long':
                    dt_pt = _lookup_prior(daily_idx, cur_day, inclusive=False)
                    qt_pt = _lookup_prior(qqq_idx, cur_day, inclusive=False)
                    if dt_pt is not None and dt_pt.is_bull and qt_pt is not None and qt_pt.is_bull:
                        triggered_rule = 'boll_rsi_resonance'
                        signal_time = bar.time
                        entry_idx = i + 1
                        entry_price = b1h[entry_idx].open
                        daily_bull = True
                        qqq_bull = True

            if triggered_rule is None:
                i += 1
                continue

            entry_bar = b1h[entry_idx]
            if entry_price <= 0:
                i += 1
                continue

            trade_seq += 1
            trade_id = f'{symbol}-{trade_seq:03d}'
            fake_entry = Candle(
                time=entry_bar.time,
                open=entry_price,
                high=entry_price,
                low=entry_price,
                close=entry_price,
                volume=entry_bar.volume,
            )
            pos = _open_position('long', entry_idx, fake_entry, boll_p)

            max_high = entry_price
            min_low = entry_price
            exit_idx = entry_idx
            exit_reason = 'open_at_end'
            exit_price = b1h[entry_idx].close
            gap_slippage_pct = 0.0
            is_open_at_end = False

            # 持仓期间严格包含 entry_idx 当根 K 线，避免遗漏首柱止损；同时统计被屏蔽的重叠信号
            for k in range(entry_idx, len(b1h)):
                cur = b1h[k]
                max_high = max(max_high, cur.high)
                min_low = min(min_low, cur.low)
                if k > entry_idx and k + 1 < len(b1h) and use_boll:
                    if _detect_entry(b1h, k, upper, lower, rsi_1h, boll_p) == 'long':
                        d_k = market_day(cur.time, '1h')
                        dt_k = _lookup_prior(daily_idx, d_k, inclusive=False)
                        qt_k = _lookup_prior(qqq_idx, d_k, inclusive=False)
                        if dt_k and dt_k.is_bull and qt_k and qt_k.is_bull:
                            overlapped += 1

                line_before = pos.active_exit_line
                ev = _step_position(pos, cur, boll_p)
                bars_held = k - entry_idx
                if ev is not None:
                    exit_reason, exit_price = ev
                    exit_idx = k
                    if exit_reason == 'trailing_3p_stop':
                        gap_slippage_pct = max(0.0, (line_before - exit_price) / entry_price * 100.0)
                    break
                if bars_held >= MAX_HOLD_1H_BARS:
                    exit_reason = 'max_hold_exit'
                    exit_price = cur.close
                    exit_idx = k
                    break
                if k == len(b1h) - 1:
                    exit_reason = 'open_at_end'
                    exit_price = cur.close
                    exit_idx = k
                    is_open_at_end = True
                    break

            exit_bar = b1h[exit_idx]
            entry_d = market_day(entry_bar.time, '1h')
            exit_d = market_day(exit_bar.time, '1h')
            gross_pnl_pct = (exit_price / entry_price - 1.0) * 100.0
            net_pnl_pct = gross_pnl_pct - fee_pct
            mfe_pct = max(0.0, (max_high / entry_price - 1.0) * 100.0)
            mae_pct = min(0.0, (min_low / entry_price - 1.0) * 100.0)
            bars_held_final = max(1, exit_idx - entry_idx + 1)
            holding_days = round(max(0.1, (exit_bar.time - entry_bar.time) / 86400.0), 1)

            # 收集持仓期间的知行双线防守提醒与日历事件风险提醒
            defense_warnings: list[str] = []
            if include_defense_guard:
                for d_key, (d_ts, d_status, d_reason, d_close) in sorted(defense_by_day.items()):
                    if entry_d <= d_key <= exit_d:
                        defense_warnings.append(f'{d_key.isoformat()} {d_reason}')
                        defense_warn_count += 1
                        events.append(ReplayTimelineEvent(
                            event_id=f'{trade_id}-def-{d_key.isoformat()}',
                            symbol=symbol,
                            time=d_ts,
                            date_label=d_key.isoformat(),
                            event_type='DEFENSE_WARN',
                            rule_id='defense_lines',
                            rule_name=RULE_LABELS['defense_lines'],
                            price=round(d_close, 4),
                            title=f'知行双线提醒 · {d_status}',
                            detail=d_reason,
                            trade_id=trade_id,
                            severity='warn',
                        ))

            event_warnings: list[str] = []
            if include_event_guard:
                ev_hits = self._event_hits_in_window(symbol, entry_d, exit_d, calendar_events)
                for hit_d, ev_label in ev_hits:
                    event_warnings.append(ev_label)
                    event_warn_count += 1
                    ev_ts = int(datetime.combine(hit_d, time(9, 30), tzinfo=NY).timestamp())
                    events.append(ReplayTimelineEvent(
                        event_id=f'{trade_id}-ev-{hit_d.isoformat()}-{len(event_warnings)}',
                        symbol=symbol,
                        time=ev_ts,
                        date_label=hit_d.isoformat(),
                        event_type='EVENT_WARN',
                        rule_id='event_calendar',
                        rule_name=RULE_LABELS['event_calendar'],
                        price=round(entry_price, 4),
                        title=f'事件避险窗口 · {ev_label}',
                        detail=f'持仓或开仓日期处于 {ev_label} 前 3 天风险窗口，需警惕跳空缺口。',
                        trade_id=trade_id,
                        severity='warn',
                    ))

            attr_code, attr_label, attr_detail = _classify_attribution(
                rule_id=triggered_rule,
                exit_reason=exit_reason,
                net_pnl_pct=net_pnl_pct,
                gap_slippage_pct=gap_slippage_pct,
                activated=pos.activated,
                daily_trend_bull=daily_bull,
                qqq_bull=qqq_bull,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                change_pct=float(pb_meta['change_pct']) if pb_meta else None,
                event_warnings=event_warnings,
            )

            trade = ReplayTrade(
                trade_id=trade_id,
                symbol=symbol,
                rule_id=triggered_rule,
                rule_name=RULE_LABELS[triggered_rule],
                signal_time=signal_time,
                signal_date=_format_ny(signal_time),
                entry_time=entry_bar.time,
                entry_date=_format_ny(entry_bar.time),
                entry_price=round(entry_price, 4),
                exit_time=exit_bar.time,
                exit_date=_format_ny(exit_bar.time),
                exit_price=round(exit_price, 4),
                exit_reason=exit_reason,
                exit_reason_label=EXIT_REASON_LABELS.get(exit_reason, exit_reason),
                bars_held=bars_held_final,
                holding_days=holding_days,
                gross_pnl_pct=round(gross_pnl_pct, 2),
                fee_pct=round(fee_pct, 2),
                net_pnl_pct=round(net_pnl_pct, 2),
                is_win=net_pnl_pct > 0,
                is_open_at_end=is_open_at_end,
                hard_stop=round(pos.hard_stop, 4),
                target_line=round(pos.target_line, 4),
                final_exit_line=round(pos.active_exit_line, 4),
                mfe_pct=round(mfe_pct, 2),
                mae_pct=round(mae_pct, 2),
                gap_slippage_pct=round(gap_slippage_pct, 2),
                activated=pos.activated,
                daily_trend_bull=daily_bull,
                qqq_bull=qqq_bull,
                box_high=pb_meta['box_high'] if pb_meta else None,
                box_low=pb_meta['box_low'] if pb_meta else None,
                vol_ratio=pb_meta['vol_ratio'] if pb_meta else None,
                change_pct=pb_meta['change_pct'] if pb_meta else None,
                defense_warnings=defense_warnings,
                event_warnings=event_warnings,
                attribution_code=attr_code,
                attribution_label=attr_label,
                attribution_detail=attr_detail,
            )
            trades.append(trade)

            events.append(ReplayTimelineEvent(
                event_id=f'{trade_id}-in',
                symbol=symbol,
                time=entry_bar.time,
                date_label=_format_ny(entry_bar.time),
                event_type='ENTRY',
                rule_id=triggered_rule,
                rule_name=RULE_LABELS[triggered_rule],
                price=round(entry_price, 4),
                title=f'{RULE_LABELS[triggered_rule]} · 入场 @ {entry_price:.2f}',
                detail=f'硬止损 {pos.hard_stop:.2f}（-3%） / 激活目标 {pos.target_line:.2f}（+6%）',
                trade_id=trade_id,
                severity='info',
            ))
            events.append(ReplayTimelineEvent(
                event_id=f'{trade_id}-out',
                symbol=symbol,
                time=exit_bar.time,
                date_label=_format_ny(exit_bar.time),
                event_type='EXIT_WIN' if net_pnl_pct > 0 else 'EXIT_LOSS',
                rule_id=triggered_rule,
                rule_name=RULE_LABELS[triggered_rule],
                price=round(exit_price, 4),
                title=f'{EXIT_REASON_LABELS.get(exit_reason, exit_reason)} · {net_pnl_pct:+.2f}%',
                detail=attr_label,
                pnl_pct=round(net_pnl_pct, 2),
                trade_id=trade_id,
                severity='win' if net_pnl_pct > 0 else 'loss',
            ))

            i = max(i + 1, exit_idx + 1)

        return trades, events, overlapped, defense_warn_count, event_warn_count

    def _build_benchmark_curve(self, qqq_1d: list[Candle], start_ts: int, end_ts: int) -> list[ReplayBenchmarkPoint]:
        sliced = [b for b in qqq_1d if start_ts <= b.time <= end_ts]
        if not sliced:
            return []
        base = sliced[0].close
        if base <= 0:
            return []
        return [
            ReplayBenchmarkPoint(
                time=b.time,
                date=_format_ny_day(b.time),
                return_pct=round((b.close / base - 1.0) * 100.0, 2),
            )
            for b in sliced
        ]

    def _simulate_portfolio(
        self,
        trades: list[ReplayTrade],
        *,
        max_slots: int,
        benchmark_curve: list[ReplayBenchmarkPoint],
    ) -> tuple[list[ReplayEquityPoint], float, float, int, int]:
        """按 max_slots 等权复利模拟资金曲线，并标注每笔交易是否进入组合。"""
        active: list[tuple[int, float, float]] = []  # (exit_time, alloc_equity, net_pnl_pct)
        equity = 100.0
        cash = 100.0
        accepted = 0
        skipped = 0
        accepted_events: list[ReplayTrade] = []

        def settle_up_to(ts: int) -> None:
            nonlocal cash, equity
            still: list[tuple[int, float, float]] = []
            for ex_t, alloc, pnl_pct in active:
                if ex_t <= ts:
                    proceeds = alloc * (1.0 + pnl_pct / 100.0)
                    cash += proceeds
                else:
                    still.append((ex_t, alloc, pnl_pct))
            active[:] = still
            equity = cash + sum(x[1] for x in active)

        for tr in trades:
            settle_up_to(tr.entry_time)
            if len(active) < max_slots:
                slot_alloc = equity / float(max_slots)
                if slot_alloc > cash:
                    slot_alloc = cash
                cash -= slot_alloc
                active.append((tr.exit_time, slot_alloc, tr.net_pnl_pct))
                tr.portfolio_accepted = True
                accepted += 1
                accepted_events.append(tr)
            else:
                tr.portfolio_accepted = False
                skipped += 1

        # 按日历基准采样已平仓复利净值曲线
        curve: list[ReplayEquityPoint] = []
        peak = 100.0
        max_dd = 0.0
        exits_sorted = sorted(accepted_events, key=lambda x: x.exit_time)
        sim_equity = 100.0
        idx = 0
        if benchmark_curve:
            for bp in benchmark_curve:
                day_end = bp.time + 86399
                while idx < len(exits_sorted) and exits_sorted[idx].exit_time <= day_end:
                    tr = exits_sorted[idx]
                    sim_equity *= 1.0 + (tr.net_pnl_pct / 100.0) / float(max_slots)
                    idx += 1
                peak = max(peak, sim_equity)
                dd = (sim_equity / peak - 1.0) * 100.0 if peak > 0 else 0.0
                max_dd = min(max_dd, dd)
                active_cnt = sum(1 for t in accepted_events if t.entry_time <= day_end < t.exit_time)
                curve.append(ReplayEquityPoint(
                    time=bp.time,
                    date=bp.date,
                    equity=round(sim_equity, 2),
                    return_pct=round(sim_equity - 100.0, 2),
                    drawdown_pct=round(dd, 2),
                    active_slots=active_cnt,
                ))
        while idx < len(exits_sorted):
            tr = exits_sorted[idx]
            sim_equity *= 1.0 + (tr.net_pnl_pct / 100.0) / float(max_slots)
            peak = max(peak, sim_equity)
            dd = (sim_equity / peak - 1.0) * 100.0 if peak > 0 else 0.0
            max_dd = min(max_dd, dd)
            idx += 1

        return curve, round(sim_equity - 100.0, 2), round(max_dd, 2), accepted, skipped

    def _build_summary(
        self,
        *,
        trades: list[ReplayTrade],
        months_covered: float,
        overlapped_signals: int,
        accepted_cnt: int,
        skipped_cnt: int,
        port_ret_pct: float,
        port_mdd_pct: float,
        bench_ret_pct: float,
    ) -> ReplaySummary:
        vals = [t.net_pnl_pct for t in trades]
        holds = [t.holding_days for t in trades]
        overall = _calc_stats_bucket(vals, holds)
        payoff = (
            round(overall['avg_win_pct'] / abs(overall['avg_loss_pct']), 2)
            if overall['avg_loss_pct'] < 0
            else None
        )

        # 按进攻规则拆解
        by_rule: dict[str, list[ReplayTrade]] = defaultdict(list)
        for t in trades:
            by_rule[t.rule_id].append(t)
        rule_breakdown = [
            ReplayRuleStats(
                rule_id=rid,
                rule_name=RULE_LABELS.get(rid, rid),
                **_calc_stats_bucket([x.net_pnl_pct for x in ts], [x.holding_days for x in ts]),
            )
            for rid, ts in sorted(by_rule.items())
        ]

        # 按出场原因拆解
        by_exit: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            by_exit[t.exit_reason].append(t.net_pnl_pct)
        exit_breakdown = [
            {
                'exit_reason': r,
                'label': EXIT_REASON_LABELS.get(r, r),
                'count': len(vs),
                'share_pct': round(len(vs) / len(trades) * 100.0, 1) if trades else 0.0,
                'avg_pnl_pct': round(sum(vs) / len(vs), 2) if vs else 0.0,
                'min_pnl_pct': round(min(vs), 2) if vs else 0.0,
                'max_pnl_pct': round(max(vs), 2) if vs else 0.0,
            }
            for r, vs in sorted(by_exit.items(), key=lambda kv: -len(kv[1]))
        ]

        # 盈利 / 亏损归因拆解
        def aggregate_attr(subset: list[ReplayTrade]) -> list[ReplayAttributionItem]:
            total = len(subset)
            grouped: dict[str, list[ReplayTrade]] = defaultdict(list)
            for t in subset:
                grouped[t.attribution_code].append(t)
            items = [
                ReplayAttributionItem(
                    code=code,
                    label=ts[0].attribution_label,
                    count=len(ts),
                    share_pct=round(len(ts) / total * 100.0, 1) if total else 0.0,
                    avg_pnl_pct=round(sum(x.net_pnl_pct for x in ts) / len(ts), 2),
                    total_pnl_pct=round(sum(x.net_pnl_pct for x in ts), 2),
                    detail=ts[0].attribution_detail,
                )
                for code, ts in grouped.items()
            ]
            items.sort(key=lambda x: -x.count)
            return items

        win_attrs = aggregate_attr([t for t in trades if t.is_win])
        loss_attrs = aggregate_attr([t for t in trades if not t.is_win])

        # 按月聚合
        by_month: dict[str, list[ReplayTrade]] = defaultdict(list)
        for t in trades:
            by_month[t.entry_date[:7]].append(t)
        monthly_breakdown = [
            ReplayMonthlyStats(
                month=m,
                trade_count=len(ts),
                win_count=sum(1 for x in ts if x.is_win),
                loss_count=sum(1 for x in ts if not x.is_win),
                win_rate_pct=round(sum(1 for x in ts if x.is_win) / len(ts) * 100.0, 1),
                avg_pnl_pct=round(sum(x.net_pnl_pct for x in ts) / len(ts), 2),
                total_simple_pnl_pct=round(sum(x.net_pnl_pct for x in ts), 2),
            )
            for m, ts in sorted(by_month.items())
        ]

        return ReplaySummary(
            total_trades=overall['trade_count'],
            win_count=overall['win_count'],
            loss_count=overall['loss_count'],
            open_at_end_count=sum(1 for t in trades if t.is_open_at_end),
            overlapped_signal_count=overlapped_signals,
            months_covered=round(months_covered, 1),
            monthly_frequency=round(len(trades) / months_covered, 1),
            win_rate_pct=overall['win_rate_pct'],
            profit_factor=overall['profit_factor'],
            payoff_ratio=payoff,
            avg_pnl_pct=overall['avg_pnl_pct'],
            avg_win_pct=overall['avg_win_pct'],
            avg_loss_pct=overall['avg_loss_pct'],
            total_simple_pnl_pct=overall['total_simple_pnl_pct'],
            max_win_pct=overall['max_win_pct'],
            max_loss_pct=overall['max_loss_pct'],
            avg_holding_days=overall['avg_holding_days'],
            portfolio_accepted_trades=accepted_cnt,
            portfolio_skipped_trades=skipped_cnt,
            portfolio_total_return_pct=port_ret_pct,
            portfolio_max_drawdown_pct=port_mdd_pct,
            benchmark_return_pct=bench_ret_pct,
            rule_breakdown=rule_breakdown,
            exit_reason_breakdown=exit_breakdown,
            win_attribution_breakdown=win_attrs,
            loss_attribution_breakdown=loss_attrs,
            monthly_breakdown=monthly_breakdown,
        )

    def _build_symbol_stats(
        self,
        symbols: list[str],
        trades: list[ReplayTrade],
        warn_counts: dict[str, tuple[int, int]],
    ) -> list[ReplaySymbolStats]:
        by_sym: dict[str, list[ReplayTrade]] = defaultdict(list)
        for t in trades:
            by_sym[t.symbol].append(t)
        rows: list[ReplaySymbolStats] = []
        for sym in symbols:
            ts = by_sym.get(sym, [])
            b = _calc_stats_bucket([x.net_pnl_pct for x in ts], [x.holding_days for x in ts])
            d_w, e_w = warn_counts.get(sym, (0, 0))
            rows.append(ReplaySymbolStats(
                symbol=sym,
                trade_count=b['trade_count'],
                win_count=b['win_count'],
                loss_count=b['loss_count'],
                boll_count=sum(1 for x in ts if x.rule_id == 'boll_rsi_resonance'),
                breakout_count=sum(1 for x in ts if x.rule_id == 'platform_breakout'),
                win_rate_pct=b['win_rate_pct'],
                profit_factor=b['profit_factor'],
                avg_pnl_pct=b['avg_pnl_pct'],
                total_simple_pnl_pct=b['total_simple_pnl_pct'],
                max_win_pct=b['max_win_pct'],
                max_loss_pct=b['max_loss_pct'],
                defense_warn_count=d_w,
                event_warn_count=e_w,
            ))
        rows.sort(key=lambda r: (-r.total_simple_pnl_pct, -r.trade_count, r.symbol))
        return rows

    def kline_payload(
        self,
        symbol: str,
        interval: Literal['1h', '1d'] = '1h',
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> RuleReplayKlineResult:
        """返回单只标的真实历史 K 线与对齐后的规则指标线（1h: BOLL/RSI；1d: 知行白黄线）。"""
        sym = symbol.strip().upper()
        if not sym:
            raise ValueError('标的代码不能为空')
        boll_p = BollRsiParams()
        con = self._connect()
        try:
            _, max_avail, _ = self._available_range(con)
            if not max_avail:
                raise ValueError('本地数仓暂无历史数据')
            end_d = date.fromisoformat(end_date) if end_date else date.fromisoformat(max_avail)
            start_d = date.fromisoformat(start_date) if start_date else (end_d - timedelta(days=730))
            start_ts = _date_to_start_ts(start_d)
            end_ts = _date_to_end_ts(end_d)
            warmup_days = 220 if interval == '1d' else 45
            warmup_ts = _date_to_start_ts(start_d - timedelta(days=warmup_days))
            bars_all = self._load_bars(con, sym, interval, warmup_ts, end_ts)
        finally:
            con.close()

        indicators: dict[str, list[ReplayIndicatorPoint]] = {}
        bars_out: list[ReplayKlineBar] = []
        if interval == '1h':
            closes = [b.close for b in bars_all]
            mid, upper, lower = _calc_boll(closes, boll_p.boll_period, boll_p.boll_std)
            rsi = _rsi(closes, boll_p.rsi_period)
            u_pts: list[ReplayIndicatorPoint] = []
            m_pts: list[ReplayIndicatorPoint] = []
            l_pts: list[ReplayIndicatorPoint] = []
            r_pts: list[ReplayIndicatorPoint] = []
            for b, u, m, l, rv in zip(bars_all, upper, mid, lower, rsi):
                if start_ts <= b.time <= end_ts:
                    bars_out.append(ReplayKlineBar(
                        time=b.time, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume
                    ))
                    if u is not None and math.isfinite(u):
                        u_pts.append(ReplayIndicatorPoint(time=b.time, value=round(u, 4)))
                    if m is not None and math.isfinite(m):
                        m_pts.append(ReplayIndicatorPoint(time=b.time, value=round(m, 4)))
                    if l is not None and math.isfinite(l):
                        l_pts.append(ReplayIndicatorPoint(time=b.time, value=round(l, 4)))
                    if rv is not None and math.isfinite(rv):
                        r_pts.append(ReplayIndicatorPoint(time=b.time, value=round(rv, 2)))
            indicators = {'boll_upper': u_pts, 'boll_mid': m_pts, 'boll_lower': l_pts, 'rsi14': r_pts}
        else:
            closes = [b.close for b in bars_all]
            _, white = calc_double_ema(closes)
            yellow = calc_yellow_line(closes)
            w_pts: list[ReplayIndicatorPoint] = []
            y_pts: list[ReplayIndicatorPoint] = []
            for b, w, y in zip(bars_all, white, yellow):
                if start_ts <= b.time <= end_ts:
                    bars_out.append(ReplayKlineBar(
                        time=b.time, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume
                    ))
                    if w is not None and math.isfinite(w):
                        w_pts.append(ReplayIndicatorPoint(time=b.time, value=round(w, 4)))
                    if y is not None and math.isfinite(y):
                        y_pts.append(ReplayIndicatorPoint(time=b.time, value=round(y, 4)))
            indicators = {'white_line': w_pts, 'yellow_line': y_pts}

        return RuleReplayKlineResult(
            symbol=sym,
            interval=interval,
            start_date=start_d.isoformat(),
            end_date=end_d.isoformat(),
            bars=bars_out,
            indicators=indicators,
        )
