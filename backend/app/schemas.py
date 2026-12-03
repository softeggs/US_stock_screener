from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator
from urllib.parse import urlsplit


def normalize_symbol(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9.^=\-]{0,14}$"), BeforeValidator(normalize_symbol)]
Interval = Literal['1m', '5m', '15m', '1h', '1d']
Source = Literal['yahoo', 'finnhub', 'mock']
PositivePrice = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class AppSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    proxy_url: str = 'http://127.0.0.1:7890'
    finnhub_api_key: str = ''
    data_source: Literal['auto', 'yahoo', 'finnhub', 'mock'] = 'auto'
    refresh_interval_sec: int = Field(default=3, ge=1, le=300)
    color_scheme: Literal['us', 'cn'] = 'us'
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

    @field_validator('finnhub_api_key')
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
