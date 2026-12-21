"""白名单声明式多条件观察规则：零 eval、零任意表达式执行，仅在已闭合 K 线上求值。"""
from __future__ import annotations

import json
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ...cross_predictor import _atr, _ema, _macd_hist, _rsi, _sma
from ...schemas import Candle, Interval, Source
from ..base import (
    DURATION,
    WatchRuleConfig,
    WatchRuleDefinition,
    WatchRuleFieldSpec,
    WatchRuleHit,
    closed_time,
    with_params,
)

ALLOWED_FIELDS: frozenset[str] = frozenset({
    'close', 'open', 'high', 'low', 'volume', 'change_pct',
    'ma5', 'ma10', 'ma20', 'ma60',
    'rsi14', 'boll_upper', 'boll_lower',
    'macd_dif', 'macd_dea', 'macd_hist',
    'vol_ratio_5d', 'atr_pct',
})
ALLOWED_OPS: tuple[str, ...] = ('>', '>=', '<', '<=', '==', '!=')
DEFAULT_CONDITIONS: list[dict[str, str | float]] = [
    {'field': 'rsi14', 'op': '<', 'right': 35},
    {'field': 'close', 'op': '>', 'right': 'field:ma20'},
]


class ConditionSpec(BaseModel):
    model_config = ConfigDict(extra='forbid')
    field: str
    op: Literal['>', '>=', '<', '<=', '==', '!=']
    right: float | str

    @field_validator('field')
    @classmethod
    def check_field(cls, value: str) -> str:
        name = value.strip()
        if name not in ALLOWED_FIELDS:
            raise ValueError(f'字段 {name!r} 不在白名单内')
        return name

    @field_validator('right')
    @classmethod
    def check_right(cls, value: float | str) -> float | str:
        if isinstance(value, bool):
            raise ValueError('右值不能为布尔值')
        if isinstance(value, (int, float)):
            num = float(value)
            if not math.isfinite(num):
                raise ValueError('右值必须为有限数字')
            return num
        text = value.strip()
        if text.startswith('field:'):
            ref = text.removeprefix('field:').strip()
            if ref not in ALLOWED_FIELDS:
                raise ValueError(f'引用字段 {ref!r} 不在白名单内')
            return f'field:{ref}'
        try:
            num = float(text)
        except ValueError as exc:
            raise ValueError('右值必须是数字或 field:<白名单字段>') from exc
        if not math.isfinite(num):
            raise ValueError('右值必须为有限数字')
        return num


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    interval: Literal['15m', '1h', '1d'] = '1d'
    logic: Literal['and', 'or'] = 'and'
    max_bar_age_bars: int = Field(default=3, ge=1, le=12)
    conditions_json: str = Field(default=json.dumps(DEFAULT_CONDITIONS, ensure_ascii=False))

    @field_validator('conditions_json')
    @classmethod
    def check_conditions(cls, value: str) -> str:
        try:
            raw = json.loads(value)
        except ValueError as exc:
            raise ValueError('conditions_json 不是合法 JSON') from exc
        if not isinstance(raw, list) or not (1 <= len(raw) <= 6):
            raise ValueError('条件数量必须在 1～6 条之间')
        parsed = [ConditionSpec.model_validate(item) for item in raw]
        return json.dumps([item.model_dump() for item in parsed], ensure_ascii=False)


def _compute_snapshot(bars: list[Candle]) -> dict[str, float | None]:
    closes = [b.close for b in bars]
    last = bars[-1]
    prev_close = bars[-2].close if len(bars) >= 2 else None
    change_pct = ((last.close - prev_close) / prev_close * 100.0) if prev_close and prev_close > 0 else None

    ma20_seq = _sma(closes, 20)
    ma20 = ma20_seq[-1]
    boll_upper: float | None = None
    boll_lower: float | None = None
    if ma20 is not None and len(closes) >= 20:
        window = closes[-20:]
        variance = sum((x - ma20) ** 2 for x in window) / 20.0
        std = math.sqrt(variance)
        boll_upper = ma20 + 2.0 * std
        boll_lower = ma20 - 2.0 * std

    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    difs = [a - b if a is not None and b is not None else None for a, b in zip(ema12, ema26)]
    macd_dif = difs[-1]
    valid_difs = [v for v in difs if v is not None]
    macd_dea = _ema(valid_difs, 9)[-1] if len(valid_difs) >= 9 else None
    macd_hist = _macd_hist(closes)[-1] if len(closes) >= 35 else None

    vols = [float(b.volume or 0) for b in bars]
    vol_ratio_5d: float | None = None
    if len(vols) >= 6:
        avg5 = sum(vols[-6:-1]) / 5.0
        if avg5 > 0:
            vol_ratio_5d = vols[-1] / avg5

    atr_val = _atr(bars, 14)[-1] if len(bars) >= 15 else None
    atr_pct = (atr_val / last.close * 100.0) if atr_val is not None and last.close > 0 else None

    return {
        'close': last.close,
        'open': last.open,
        'high': last.high,
        'low': last.low,
        'volume': float(last.volume or 0),
        'change_pct': change_pct,
        'ma5': _sma(closes, 5)[-1],
        'ma10': _sma(closes, 10)[-1],
        'ma20': ma20,
        'ma60': _sma(closes, 60)[-1],
        'rsi14': _rsi(closes, 14)[-1],
        'boll_upper': boll_upper,
        'boll_lower': boll_lower,
        'macd_dif': macd_dif,
        'macd_dea': macd_dea,
        'macd_hist': macd_hist,
        'vol_ratio_5d': vol_ratio_5d,
        'atr_pct': atr_pct,
    }


def _compare(left: float, op: str, right: float) -> bool:
    if op == '>':
        return left > right
    if op == '>=':
        return left >= right
    if op == '<':
        return left < right
    if op == '<=':
        return left <= right
    if op == '==':
        return abs(left - right) <= 1e-6
    return abs(left - right) > 1e-6


class CustomConditionRule:
    definition = WatchRuleDefinition(
        id='custom_condition',
        version='1.0.0',
        name='自定义条件组合',
        badge='通用规则',
        default_enabled=False,
        description='使用白名单字段与固定运算符组合 1～6 条已闭合 K 线条件（AND/OR）；零 eval、仅本地观察提示。',
        fields=[
            WatchRuleFieldSpec(key='interval', label='周期', kind='select', default='1d', options=['15m', '1h', '1d']),
            WatchRuleFieldSpec(key='logic', label='组合逻辑', kind='select', default='and', options=['and', 'or']),
            WatchRuleFieldSpec(key='max_bar_age_bars', label='提示有效柱数', kind='number', default=3, minimum=1, maximum=12),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        try:
            params = Parameters.model_validate(config.params)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        return with_params(config, params)

    def intervals(self, config: WatchRuleConfig) -> tuple[Interval, ...]:
        return (Parameters.model_validate(config.params).interval,)

    def evaluate(
        self,
        symbol: str,
        config: WatchRuleConfig,
        candles: dict[Interval, list[Candle]],
        source: Source,
        now: int,
    ) -> WatchRuleHit | None:
        p = Parameters.model_validate(config.params)
        seq = candles[p.interval]
        if not seq:
            return None
        max_age = p.max_bar_age_bars * (DURATION[p.interval] if p.interval != '1d' else 86400)
        if now - closed_time(seq[-1].time, p.interval) > max_age:
            return None

        conditions = [ConditionSpec.model_validate(item) for item in json.loads(p.conditions_json)]
        snapshot = _compute_snapshot(seq)
        outcomes: list[bool] = []
        matched_desc: list[str] = []
        for cond in conditions:
            lv = snapshot.get(cond.field)
            rv = snapshot.get(cond.right.removeprefix('field:')) if isinstance(cond.right, str) else cond.right
            if lv is None or rv is None or not math.isfinite(lv) or not math.isfinite(rv):
                outcomes.append(False)
                continue
            ok = _compare(lv, cond.op, rv)
            outcomes.append(ok)
            if ok:
                rlabel = cond.right if isinstance(cond.right, str) else f'{rv:g}'
                matched_desc.append(f'{cond.field}({lv:.2f}) {cond.op} {rlabel}({rv:.2f})')

        hit_ok = all(outcomes) if p.logic == 'and' else any(outcomes)
        if not hit_ok:
            return None
        last = seq[-1]
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval=p.interval,
            source=source,
            closed_ts=closed_time(last.time, p.interval),
            title=f'条件组合命中（{p.logic.upper()}）',
            stage='confirmed',
            risk_valid=None,
            details={
                'logic': p.logic,
                'matched': matched_desc,
                'reference_price': last.close,
                'overlay': {
                    'label': f'自定义条件 · {symbol} ({p.interval})',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'circle', 'color': '#beb3ff', 'text': 'HIT'}],
                    'price_lines': [{'price': last.close, 'color': '#beb3ff', 'title': '命中收盘', 'style': 'dashed'}],
                },
                'disclaimer': '仅本地条件观察，不构成自动下单或投资建议。',
            },
        )
