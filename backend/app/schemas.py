from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator
from urllib.parse import urlsplit


def normalize_symbol(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9^][A-Z0-9.^=\-]{0,14}$"), BeforeValidator(normalize_symbol)]
Interval = Literal['1m', '5m', '15m', '1h', '1d']
Source = Literal['alpaca', 'yahoo', 'finnhub', 'mock', 'local']
PositivePrice = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class AppSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    proxy_url: str = 'http://127.0.0.1:7890'
    finnhub_api_key: str = ''
    alpaca_api_key: str = ''
    alpaca_api_secret: str = ''
    data_source: Literal['auto', 'alpaca', 'yahoo', 'finnhub', 'mock'] = 'auto'
    refresh_interval_sec: int = Field(default=3, ge=1, le=300)
    color_scheme: Literal['us', 'cn'] = 'us'
    time_zone: Literal['et', 'cn'] = 'et'
    hsbc_commission_min: float = Field(default=18.0, ge=0, allow_inf_nan=False)
    hsbc_trade25_enabled: bool = False
    hsbc_trade25_remaining_usd: float = Field(default=32000.0, ge=0, allow_inf_nan=False)

    @field_validator('proxy_url')
    @classmethod
    def validate_proxy(cls, value: str) -> str:
        value = value.strip()
        if value:
            try:
                parts = urlsplit(value)
                if parts.scheme in ('http', 'https') and parts.hostname and (parts.port is None or parts.port > 0):
                    return value
            except ValueError:
                pass
            raise ValueError('请输入有效的 HTTP(S) 代理地址，或留空直连')
        return value

    @field_validator('finnhub_api_key', 'alpaca_api_key', 'alpaca_api_secret')
    @classmethod
    def trim_key(cls, value: str) -> str:
        return value.strip()


class ProxyTestRequest(BaseModel):
    proxy_url: str


class ProxyTestResult(BaseModel):
    ok: bool
    latency_ms: int
    message: str


class QuoteData(BaseModel):
    symbol: Symbol
    price: float
    change: float | None = None
    change_percent: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    volume: int | None = None
    market_cap: float | None = None
    pe_ratio: float | None = None
    week52_high: float | None = None
    week52_low: float | None = None
    bid: float | None = None
    bid_size: int | None = None
    ask: float | None = None
    ask_size: int | None = None
    spread: float | None = None
    source: Source
    updated_at: datetime


class Candle(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: int | None = None


class CandleSeries(BaseModel):
    symbol: Symbol
    interval: Interval
    source: Source
    candles: list[Candle]
    observed_at_ts: int | None = Field(default=None, exclude=True)


class WatchlistItem(BaseModel):
    symbol: Symbol


class AlertCreate(BaseModel):
    symbol: Symbol
    condition: Literal['above', 'below']
    target_price: PositivePrice
    note: str = Field(default='', max_length=500)
    ask_feedback: bool = False


class AlertItem(AlertCreate):
    id: int
    triggered: bool
    created_at: datetime


class TradePlanCreate(BaseModel):
    symbol: Symbol
    side: Literal['BUY', 'SELL']
    order_type: Literal['LIMIT', 'MARKET']
    price: PositivePrice
    shares: int = Field(gt=0, le=2_147_483_647)
    stop_loss: PositivePrice | None = None
    take_profit: PositivePrice | None = None
    note: str = Field(default='', max_length=500)


class TradePlanItem(TradePlanCreate):
    id: int
    created_at: datetime


class AlertEvent(BaseModel):
    alert: AlertItem
    quote: QuoteData


class WatchRuleHit(BaseModel):
    rule_id: str
    version: str
    symbol: Symbol
    interval: Interval
    source: Source
    closed_ts: int
    title: str
    stage: Literal['confirmed', 'preview'] = 'confirmed'
    risk_valid: bool | None = None
    details: dict[str, object] = Field(default_factory=dict)


class WatchRuleEvent(BaseModel):
    hit: WatchRuleHit
    triggered_at: datetime

    @property
    def event_key(self) -> str:
        h = self.hit
        return f'{h.rule_id}:{h.version}:{h.symbol}:{h.interval}:{h.closed_ts}:{h.stage}'


class QuoteUpdate(BaseModel):
    quotes: list[QuoteData]
    alerts: list[AlertEvent]
    defense_events: list['DefenseLineEvent'] = Field(default_factory=list)
    rule_events: list[WatchRuleEvent] = Field(default_factory=list)


SignalType = Literal[
    'PRE_GOLDEN_CROSS',
    'PRE_DEATH_CROSS',
    'GOLDEN_CONFIRMED',
    'DEATH_CONFIRMED',
    'CHOP_INVALID',
    'NEUTRAL',
]
SignalQuality = Literal['HIGH', 'MEDIUM', 'LOW_TRAP']


class CrossPredictorConfig(BaseModel):
    fast_period: int = Field(default=5, ge=2, le=60)
    slow_period: int = Field(default=20, ge=5, le=250)
    lookback_chop: int = Field(default=20, ge=5, le=100)
    max_est_bars: int = Field(default=3, ge=1, le=20)

    @field_validator('slow_period')
    @classmethod
    def check_periods(cls, value: int, info: object) -> int:
        data = getattr(info, 'data', {}) or {}
        fast = data.get('fast_period', 5)
        if value <= fast:
            raise ValueError('slow_period 必须大于 fast_period')
        return value


class CrossPredictRequest(BaseModel):
    symbol: Symbol
    interval: Interval = '1h'
    candles: list[Candle]
    config: CrossPredictorConfig = Field(default_factory=CrossPredictorConfig)
    higher_tf_candles: list[Candle] | None = None


class CrossPredictionResult(BaseModel):
    symbol: Symbol
    interval: Interval
    signal_type: SignalType
    quality: SignalQuality
    confidence: int = Field(ge=0, le=100)
    current_price: float
    ma_fast: float | None = None
    ma_slow: float | None = None
    trigger_price: float | None = None
    distance_pct: float | None = None
    est_bars: float | None = None
    deduction_slow: float | None = None
    vol_ratio: float | None = None
    warnings: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class ActiveViewState(BaseModel):
    symbol: Symbol = 'AAPL'
    interval: Interval = '5m'
    indicators: list[str] = Field(default_factory=lambda: ['MA5', 'MA20', '成交量', 'MACD'])
    updated_at: datetime | None = None


PositionSource = Literal['manual', 'paste', 'hsbc_sync']
NonNegativeFloat = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class PositionUpsert(BaseModel):
    symbol: Symbol
    shares: NonNegativeFloat
    available_shares: NonNegativeFloat | None = None
    avg_cost: NonNegativeFloat
    source: PositionSource = 'manual'
    note: str = Field(default='', max_length=500)

    @field_validator('available_shares')
    @classmethod
    def check_available(cls, value: float | None, info: object) -> float | None:
        if value is None:
            return None
        data = getattr(info, 'data', {}) or {}
        shares = data.get('shares')
        if shares is not None and value > shares + 1e-9:
            raise ValueError('可交易股数不能大于总持仓股数')
        return value

    @model_validator(mode='after')
    def check_positive_cost_for_active_shares(self) -> 'PositionUpsert':
        if self.shares > 0 and self.avg_cost <= 0:
            raise ValueError('持仓股数大于 0 时均价必须大于 0')
        return self


class PositionItem(BaseModel):
    symbol: Symbol
    shares: NonNegativeFloat
    available_shares: NonNegativeFloat
    avg_cost: NonNegativeFloat
    source: PositionSource = 'manual'
    note: str = Field(default='', max_length=500)
    updated_at: datetime


class PositionSyncRequest(BaseModel):
    positions: list[PositionUpsert]
    replace_all: bool = True
    auto_watch: bool = True


class PositionSyncResponse(BaseModel):
    synced: int
    positions: list[PositionItem]
    synced_at: datetime


class PositionParseRequest(BaseModel):
    raw_text: str = Field(min_length=1, max_length=50_000)


class PositionParseCandidate(BaseModel):
    symbol: Symbol
    shares: PositivePrice
    available_shares: NonNegativeFloat
    avg_cost: PositivePrice
    current_price: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None


class PositionParseResponse(BaseModel):
    items: list[PositionParseCandidate]
    warnings: list[str] = Field(default_factory=list)


DefenseInterval = Literal['1d', '1h']
DefenseScope = Literal['positions', 'positions_and_watchlist', 'custom']
DefenseStatus = Literal[
    'ABOVE_BOTH',
    'PRE_BREAK_WHITE',
    'BROKEN_WHITE',
    'PRE_BREAK_YELLOW',
    'BROKEN_YELLOW',
    'BEARISH_STRUCTURE',
    'INSUFFICIENT_DATA',
]
DefenseEventType = Literal[
    'PRE_BREAK_WHITE',
    'BROKEN_WHITE',
    'PRE_BREAK_YELLOW',
    'BROKEN_YELLOW',
]


class DefenseLineConfig(BaseModel):
    """知行双线（白线短期成本 / 黄线中期多空）防线监控配置。"""
    model_config = ConfigDict(extra='forbid')

    enabled: bool = False
    scope: DefenseScope = 'positions_and_watchlist'
    custom_symbols: list[Symbol] = Field(default_factory=list, max_length=50)
    interval: DefenseInterval = '1d'
    warn_threshold_pct: float = Field(default=1.5, ge=0.1, le=10.0, allow_inf_nan=False)
    cooldown_minutes: int = Field(default=60, ge=1, le=1440)
    notify_pre_white: bool = True
    notify_break_white: bool = True
    notify_pre_yellow: bool = True
    notify_break_yellow: bool = True
    attach_chart: bool = True


AlertFeedbackOptionId = Literal['positions', 'orders', 'defense_chart']


class AlertFollowupConfig(BaseModel):
    """预警下发后自动附带的选择反馈规则配置。"""
    model_config = ConfigDict(extra='forbid')

    enabled: bool = True
    # False 时仅对开启 ask_feedback 的价格预警附带追问（GUI 新建预警默认开启）；True 时覆盖所有历史/新建价格预警。
    apply_to_all_price_alerts: bool = False
    apply_to_defense_lines: bool = True
    price_alert_options: list[AlertFeedbackOptionId] = Field(
        default_factory=lambda: ['positions', 'orders', 'defense_chart'],
        max_length=8,
    )
    defense_line_options: list[AlertFeedbackOptionId] = Field(
        default_factory=lambda: ['positions', 'orders'],
        max_length=8,
    )
    question_template: str = Field(
        default='{symbol} 预警已触发，是否需要补充以下信息？',
        min_length=1,
        max_length=200,
    )

    @field_validator('price_alert_options', 'defense_line_options')
    @classmethod
    def deduplicate_options(cls, value: list[AlertFeedbackOptionId]) -> list[AlertFeedbackOptionId]:
        # 保持顺序去重，防止重复选项导致通知平台拒绝。
        return list(dict.fromkeys(value))


class NotificationSettings(BaseModel):
    """通用通知中心配置容器，便于后续扩展其他指标/交易通知规则。"""
    model_config = ConfigDict(extra='forbid')

    defense_lines: DefenseLineConfig = Field(default_factory=DefenseLineConfig)
    alert_followup: AlertFollowupConfig = Field(default_factory=AlertFollowupConfig)


class DefenseLineEvaluation(BaseModel):
    """单只标的的知行双线防线评估与边界预测结果。"""
    symbol: Symbol
    interval: Interval
    source: Source = 'mock'
    status: DefenseStatus
    current_price: float
    white_line: float | None = None
    yellow_line: float | None = None
    white_break_price: float | None = None
    yellow_break_price: float | None = None
    dist_to_white_pct: float | None = None
    dist_to_yellow_pct: float | None = None
    bar_count: int = 0
    reasons: list[str] = Field(default_factory=list)
    updated_at: datetime


class DefenseLineEvent(BaseModel):
    """防线突破边界预警或已突破报警事件。"""
    event_type: DefenseEventType
    evaluation: DefenseLineEvaluation
    triggered_at: datetime


class NotificationHistoryItem(BaseModel):
    """通知中心投递历史记录项。"""
    id: str
    kind: str
    symbol: str = ''
    summary: str = ''
    state: str
    attempts: int
    message: str | None = None
    created: int
    next_at: int
