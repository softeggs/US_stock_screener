"""均线粘合突破（美股日线已闭合口径）：MA5/10/20 连续收敛后放量阳线突破。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ...cross_predictor import _sma
from ...schemas import Candle, Interval, Source
from ..base import (
    WatchRuleConfig,
    WatchRuleDefinition,
    WatchRuleFieldSpec,
    WatchRuleHit,
    closed_time,
    with_params,
)


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    squeeze_days: int = Field(default=5, ge=3, le=15)
    spread_pct_max: float = Field(default=2.5, ge=0.5, le=10.0)
    vol_ratio_min: float = Field(default=1.3, ge=1.0, le=6.0)
    min_change_pct: float = Field(default=2.0, ge=0.0, le=15.0)


class MaSqueezeBreakoutRule:
    definition = WatchRuleDefinition(
        id='ma_squeeze_breakout',
        version='1.0.0',
        name='均线粘合突破',
        badge='实验观察',
        default_enabled=False,
        description='MA5/10/20 连续 K 日离散度收敛后放量突破三线之上；仅本地观察提示。',
        fields=[
            WatchRuleFieldSpec(key='squeeze_days', label='粘合天数', kind='number', default=5, minimum=3, maximum=15),
            WatchRuleFieldSpec(key='spread_pct_max', label='最大离散度（%）', kind='number', default=2.5, minimum=0.5, maximum=10.0, step=0.2),
            WatchRuleFieldSpec(key='vol_ratio_min', label='最低量比', kind='number', default=1.3, minimum=1.0, maximum=6.0, step=0.1),
            WatchRuleFieldSpec(key='min_change_pct', label='最低涨幅（%）', kind='number', default=2.0, minimum=0.0, maximum=15.0, step=0.2),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        return with_params(config, Parameters.model_validate(config.params))

    def intervals(self, config: WatchRuleConfig) -> tuple[Interval, ...]:
        del config
        return ('1d',)

    def evaluate(
        self,
        symbol: str,
        config: WatchRuleConfig,
        candles: dict[Interval, list[Candle]],
        source: Source,
        now: int,
    ) -> WatchRuleHit | None:
        p = Parameters.model_validate(config.params)
        seq = candles['1d']
        if len(seq) < 20 + p.squeeze_days + 1:
            return None
        last = seq[-1]
        prev = seq[-2]
        if now - closed_time(last.time, '1d') > 86400 * 4:
            return None

        closes = [b.close for b in seq]
        ma5 = _sma(closes, 5)
        ma10 = _sma(closes, 10)
        ma20 = _sma(closes, 20)
        spreads: list[float] = []
        for idx in range(len(seq) - 1 - p.squeeze_days, len(seq) - 1):
            vals = (ma5[idx], ma10[idx], ma20[idx])
            if any(v is None or v <= 0 for v in vals):
                return None
            hi = max(v for v in vals if v is not None)
            lo = min(v for v in vals if v is not None)
            spreads.append((hi - lo) / lo * 100.0)
        if not spreads or max(spreads) > p.spread_pct_max:
            return None

        cur_mas = (ma5[-1], ma10[-1], ma20[-1])
        if any(v is None for v in cur_mas):
            return None
        ma_top = max(v for v in cur_mas if v is not None)
        ma20_last = ma20[-1]
        assert ma20_last is not None
        if last.close <= ma_top or prev.close <= 0:
            return None
        change_pct = (last.close - prev.close) / prev.close * 100.0
        avg_vol = sum(float(b.volume or 0) for b in seq[-6:-1]) / 5.0
        vol_ratio = (float(last.volume or 0) / avg_vol) if avg_vol > 0 else 0.0
        if change_pct < p.min_change_pct or vol_ratio < p.vol_ratio_min or last.close <= last.open:
            return None

        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval='1d',
            source=source,
            closed_ts=closed_time(last.time, '1d'),
            title=f'均线粘合突破 · 离散 {max(spreads):.2f}% / 量比 {vol_ratio:.2f}x',
            stage='confirmed',
            risk_valid=True,
            details={
                'max_spread_pct': round(max(spreads), 2),
                'ma20': round(ma20_last, 4),
                'vol_ratio': round(vol_ratio, 2),
                'change_pct': round(change_pct, 2),
                'reference_price': last.close,
                'stop': round(ma20_last * 0.99, 4),
                'overlay': {
                    'label': f'均线粘合突破 · {symbol} (1d)',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'arrowUp', 'color': '#beb3ff', 'text': '粘合突破'}],
                    'price_lines': [{'price': ma20_last, 'color': '#38bdf8', 'title': 'MA20 参考', 'style': 'dashed'}],
                },
                'disclaimer': '仅观察参考，不构成自动下单。',
            },
        )
