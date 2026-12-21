"""规则契约和已闭合行情口径；与通知及下单逻辑无关。"""
import hashlib
from datetime import UTC, date, datetime, time
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from ..schemas import Candle, Interval, Source, Symbol, WatchRuleEvent as WatchRuleEvent, WatchRuleHit as WatchRuleHit

NY = ZoneInfo('America/New_York')
DURATION = {'1m': 60, '5m': 300, '15m': 900, '1h': 3600}
Value = str | int | float | bool
Scope = Literal['watchlist', 'positions', 'all', 'custom']


class WatchRuleFieldSpec(BaseModel):
    key: str
    label: str
    kind: Literal['number', 'select', 'boolean']
    default: Value
    options: list[Value] = Field(default_factory=list)
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None


class WatchRuleDefinition(BaseModel):
    id: str
    version: str = '1.0.0'
    name: str
    description: str
    badge: str = '内置核心'
    default_enabled: bool = False
    default_notify_ras: bool = False
    fields: list[WatchRuleFieldSpec] = Field(default_factory=list)


class WatchRuleConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    enabled: bool = False
    notify_ras: bool = False
    scope: Scope = 'watchlist'
    custom_symbols: list[Symbol] = Field(default_factory=list,max_length=50)
    cooldown_minutes: int = Field(default=60,ge=1,le=1440)
    params: dict[str, Value] = Field(default_factory=dict)


class WatchRuleItem(BaseModel):
    definition: WatchRuleDefinition
    config: WatchRuleConfig


class WatchRuleScan(BaseModel):
    symbols: list[Symbol] | None = Field(default=None,max_length=50)
    draft_config: WatchRuleConfig | None = None


class WatchRuleBatchScan(BaseModel):
    rule_ids: list[str] | None = Field(default=None, max_length=20)
    symbols: list[Symbol] | None = Field(default=None, max_length=50)
    mode: Literal['or', 'and'] = 'or'
    min_hits: int = Field(default=1, ge=1, le=20)


class WatchRuleScanResult(BaseModel):
    hits: list[WatchRuleHit]
    errors: dict[str,str] = Field(default_factory=dict)


class WatchRuleBatchRow(BaseModel):
    symbol: Symbol
    hit_count: int
    rule_ids: list[str]
    hits: list[WatchRuleHit]


class WatchRuleBatchScanResult(BaseModel):
    rows: list[WatchRuleBatchRow]
    total_hits: int
    scanned_rules: list[str]
    scanned_symbols: list[str]
    errors: dict[str, str] = Field(default_factory=dict)


def config_digest(config: WatchRuleConfig) -> str:
    """规范化规则配置的稳定指纹，用于异步扫描返回前检测并发改动。"""
    raw = config.model_dump_json(exclude_none=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


class WatchRuleHandler(Protocol):
    definition: WatchRuleDefinition

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig: ...
    def intervals(self, config: WatchRuleConfig) -> tuple[Interval,...]: ...
    def evaluate(self,symbol: str, config: WatchRuleConfig, candles: dict[Interval,list[Candle]],
                 source: Source, now: int) -> WatchRuleHit | None: ...


def market_day(ts: int, interval: Interval) -> date:
    utc=datetime.fromtimestamp(ts,UTC)
    return utc.date() if interval=='1d' and utc.time()==time.min else utc.astimezone(NY).date()


def closed_time(ts: int, interval: Interval) -> int:
    if interval!='1d':
        return ts+DURATION[interval]
    return int(datetime.combine(market_day(ts,interval),time(16),tzinfo=NY).timestamp())


def filter_completed_candles(candles: list[Candle], interval: Interval, cutoff_ts: int,
                             observed_at_ts: int|None=None) -> list[Candle]:
    # 拉取时间也必须经过收盘；否则缓存快照跨边界后仍然是残柱。
    cutoff=min(cutoff_ts,observed_at_ts) if observed_at_ts is not None else cutoff_ts
    by_close={closed_time(b.time,interval):b for b in candles if closed_time(b.time,interval)<=cutoff}
    return [by_close[t] for t in sorted(by_close)]


def with_params(config: WatchRuleConfig, params: BaseModel) -> WatchRuleConfig:
    return config.model_copy(update={'params':params.model_dump()})
