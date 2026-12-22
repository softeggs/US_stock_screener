"""交易决策模型、白盒归因、回测验证与实时模拟盘共用数据契约（Pydantic v2）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .config import Interval

RegimeState = Literal['BULL_TREND', 'CHOPPY', 'RISK_OFF']
TradeSide = Literal['BUY', 'SELL']
ExitReason = Literal[
    'SIGNAL_EXIT',
    'STOP_LOSS_ATR',
    'STOP_LOSS_YELLOW',
    'STOP_LOSS_ORB',
    'TAKE_PROFIT',
    'TRAILING_3P_STOP',
    'TRAILING_3P_EXIT',
    'TIMEOUT_EXIT',
    'REGIME_RISK_OFF',
    'MANUAL_RESET',
]


class BarRecord(BaseModel):
    """标准 OHLCV K 线记录，携带常规时段（RTH）标记。"""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    is_rth: bool = True


class IndexQuoteTrend(BaseModel):
    """单个宽基/行业/宏观风向标的状态快照。"""

    symbol: str
    label: str
    category: Literal['broad', 'sector', 'macro']
    price: float
    change_pct: float | None = None
    trend_status: Literal['BULL', 'NEUTRAL', 'BEAR', 'ELEVATED', 'UNKNOWN'] = 'UNKNOWN'
    dist_to_white_pct: float | None = None
    dist_to_yellow_pct: float | None = None
    source: str = 'unknown'


class MarketRegimeSnapshot(BaseModel):
    """三层大盘宏观温度快照，供策略门控、GUI 顶部温度条与 MCP 同步展示。"""

    regime: RegimeState
    regime_label_cn: str
    allow_new_longs: bool
    position_scale: float = Field(ge=0.0, le=1.0)
    vix_level: float | None = None
    vix_change_pct: float | None = None
    tnx_level: float | None = None
    tnx_change_pct: float | None = None
    smh_vs_qqq_5d_pct: float | None = None
    qqq_vs_spy_5d_pct: float | None = None
    indices: list[IndexQuoteTrend] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    updated_at: datetime


class RuleSubScores(BaseModel):
    """经典先验策略白盒规则四维子评分（满分 100）。"""

    trend: float = Field(ge=0.0, le=30.0)
    pattern: float = Field(ge=0.0, le=30.0)
    volume: float = Field(ge=0.0, le=20.0)
    macro: float = Field(ge=0.0, le=20.0)
    total: float = Field(ge=0.0, le=100.0)


class ShapContribution(BaseModel):
    """单笔交易 LightGBM 原生 TreeSHAP 特征贡献拆解项。"""

    feature: str
    feature_cn: str
    value: float | None = None
    contribution: float


class DecisionExplanation(BaseModel):
    """五要素白盒结构化决策解释包（强制伴随每笔信号与交割记录）。"""

    strategy_id: str
    strategy_name: str
    regime_check: str
    entry_conditions: list[str] = Field(default_factory=list)
    exit_plan: dict[str, Any] = Field(default_factory=dict)
    sub_scores: RuleSubScores
    summary_cn: str
    shap_top5: list[ShapContribution] = Field(default_factory=list)


class CandidateSignal(BaseModel):
    """先验策略池输出的标准化买卖候选信号。"""

    symbol: str
    timestamp: int
    execution_interval: Interval
    side: TradeSide
    strategy_id: str
    strategy_name: str
    entry_price_ref: float
    stop_loss_price: float
    take_profit_price: float | None = None
    max_hold_bars: int = 36
    atr14: float = 0.0
    explanation: DecisionExplanation


class ModelScoreResult(BaseModel):
    """决策模型对候选信号的打分与仓位授权输出。"""

    approved: bool
    win_probability: float = Field(ge=0.0, le=1.0)
    position_weight: float = Field(ge=0.0, le=1.0)
    model_version: str
    external_signal_weight: float = 0.0
    reject_reason: str | None = None
    shap_top5: list[ShapContribution] = Field(default_factory=list)


class PortfolioRiskConfig(BaseModel):
    """组合级四重刚性风控参数。"""

    max_single_weight: float = Field(default=0.25, gt=0.0, le=1.0)
    max_sector_weight: float = Field(default=0.50, gt=0.0, le=1.0)
    risk_per_trade_pct: float = Field(default=0.015, gt=0.0, le=0.2)
    drawdown_reduce_pct: float = Field(default=0.12, gt=0.0, le=0.8)
    drawdown_pause_pct: float = Field(default=0.18, gt=0.0, le=0.9)
    vix_block_level: float = Field(default=28.0, gt=5.0, le=100.0)
    vix_spike_block_pct: float = Field(default=12.0, gt=1.0, le=100.0)


class BacktestRequest(BaseModel):
    """零费率纯净历史验证请求。"""

    model_versions: list[str] = Field(min_length=1, max_length=5)
    symbols: list[str] = Field(min_length=1, max_length=40)
    initial_capital: float = Field(default=50000.0, ge=1000.0, le=100_000_000.0)
    start_date: str
    end_date: str
    execution_interval: Literal['5m', '15m', '1h'] = '15m'
    allow_single_full_weight: bool = True
    risk_config: PortfolioRiskConfig = Field(default_factory=PortfolioRiskConfig)


class BacktestOrderRecord(BaseModel):
    """历史回测与实时模拟单笔交割记录（零费率纯净模式）。"""

    order_id: str
    symbol: str
    sector: str | None = None
    side: TradeSide
    signal_time: int
    fill_time: int
    fill_price: float
    shares: int
    notional: float
    fee: float = 0.0
    realized_pnl: float | None = None
    realized_pnl_pct: float | None = None
    win_probability: float | None = None
    exit_reason: str | None = None
    explanation: DecisionExplanation


class EquityPoint(BaseModel):
    """净值与水下回撤时间序列采样点。"""

    time: int
    equity: float
    return_pct: float
    drawdown_pct: float
    cash: float
    position_count: int = 0


class BenchmarkCurve(BaseModel):
    """同期买入持有基准曲线（SPY / QQQ / SMH 等）。"""

    symbol: str
    points: list[dict[str, float | int]] = Field(default_factory=list)
    total_return_pct: float = 0.0


class BacktestMetrics(BaseModel):
    """核心绩效评估指标汇总。"""

    total_return_pct: float
    annualized_return_pct: float
    sharpe_ratio: float
    max_drawdown_pct: float
    win_rate_pct: float
    profit_factor: float
    trade_count: int
    closed_trade_count: int
    final_equity: float
    commission_total: float = 0.0


class BacktestRunResult(BaseModel):
    """单模型单次历史验证完整输出。"""

    run_id: str
    model_version: str
    model_name: str
    symbols: list[str]
    initial_capital: float
    start_date: str
    end_date: str
    execution_interval: Literal['5m', '15m', '1h']
    pure_zero_fee: bool = True
    metrics: BacktestMetrics
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    benchmarks: list[BenchmarkCurve] = Field(default_factory=list)
    orders: list[BacktestOrderRecord] = Field(default_factory=list)
    evidence: dict[str, Any] | None = None
    created_at: datetime


class ModelManifest(BaseModel):
    """版本化模型归档元数据（Git 轻量化追踪 + 共享区权重映射）。"""

    version: str
    name: str
    model_type: Literal['rule_only', 'lightgbm_meta', 'deep_learning']
    description: str
    execution_interval: Literal['5m', '15m', '1h'] = '15m'
    symbols: list[str] = Field(default_factory=list)
    feature_names: list[str] = Field(default_factory=list)
    enabled_strategies: list[str] = Field(default_factory=list)
    prob_threshold: float = 0.52
    external_signal_weight: float = 0.0
    train_window: str = ''
    train_end_date: str = ''
    val_end_date: str = ''
    holdout_start_date: str = ''
    calibrated_threshold: float | None = None
    exit_profile: dict[str, Any] = Field(default_factory=dict)
    git_commit: str = ''
    weight_filename: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    eval_summary: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class LiveSessionConfig(BaseModel):
    """实时开盘模拟沙盒配置。"""

    session_id: str = 'default-live'
    model_version: str = 'v0.0.0-rule-baseline'
    initial_capital: float = Field(default=50000.0, ge=1000.0, le=100_000_000.0)
    symbols: list[str] = Field(default_factory=list)
    execution_interval: Literal['5m', '15m', '1h'] = '15m'
    notify_ras: bool = False
    risk_config: PortfolioRiskConfig = Field(default_factory=PortfolioRiskConfig)


class LivePositionRecord(BaseModel):
    """实时模拟盘当前虚拟持仓。"""

    symbol: str
    sector: str | None = None
    shares: int
    avg_cost: float
    current_price: float
    market_value: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    stop_loss_price: float
    take_profit_price: float | None = None
    dist_to_stop_pct: float
    strategy_id: str
    opened_at: int


class LiveOrderRecord(BaseModel):
    """实时模拟盘历史虚拟成交记录。"""

    order_id: str
    session_id: str
    symbol: str
    side: TradeSide
    fill_time: int
    fill_price: float
    shares: int
    notional: float
    fee: float = 0.0
    realized_pnl: float | None = None
    exit_reason: str | None = None
    win_probability: float | None = None
    explanation: DecisionExplanation


class LiveSignalRecord(BaseModel):
    """实时模拟盯盘扫描信号流（含通过、观望与拦截原因）。"""

    signal_id: str
    session_id: str
    symbol: str
    timestamp: int
    action: Literal['BUY_EXECUTED', 'SELL_EXECUTED', 'WATCH', 'REJECTED']
    strategy_id: str
    strategy_name: str
    rule_score: float
    win_probability: float | None = None
    price: float
    summary_cn: str
    explanation: DecisionExplanation | None = None


class LivePortfolioSnapshot(BaseModel):
    """实时模拟工作台全量状态视图（GUI 与 MCP 同源契约）。"""

    session_id: str
    status: Literal['running', 'paused']
    model_version: str
    execution_interval: Literal['5m', '15m']
    notify_ras: bool
    pure_zero_fee: bool = True
    hsbc_isolated: bool = True
    initial_capital: float
    cash: float
    market_value: float
    total_equity: float
    total_pnl: float
    total_pnl_pct: float
    realized_pnl: float
    unrealized_pnl: float
    last_scan_at: datetime | None = None
    symbols: list[str] = Field(default_factory=list)
    positions: list[LivePositionRecord] = Field(default_factory=list)
    recent_orders: list[LiveOrderRecord] = Field(default_factory=list)
    recent_signals: list[LiveSignalRecord] = Field(default_factory=list)
    weights_sha256: str | None = None
    halt_reason: str | None = None
    snapshot_frozen_at: str | None = None
