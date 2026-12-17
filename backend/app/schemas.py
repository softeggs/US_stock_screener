from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator
from urllib.parse import urlsplit


def normalize_symbol(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9.^=\-]{0,14}$"), BeforeValidator(normalize_symbol)]
Interval = Literal['1m', '5m', '15m', '1h', '1d']
Source = Literal['alpaca', 'yahoo', 'finnhub', 'mock']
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


class QuoteUpdate(BaseModel):
    quotes: list[QuoteData]
    alerts: list[AlertEvent]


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
