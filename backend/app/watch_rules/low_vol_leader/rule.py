"""低波动趋势龙头（美股日线已闭合口径）：正动量 + 低年化波动率 + 站上 MA20。"""
from __future__ import annotations

import math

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
    momentum_days: int = Field(default=20, ge=5, le=60)
    vol_max: float = Field(default=0.30, ge=0.05, le=1.50)
    require_above_ma20: bool = True


class LowVolLeaderRule:
    definition = WatchRuleDefinition(
        id='low_vol_leader',
        version='1.0.0',
        name='低波动趋势龙头',
        badge='实验观察',
        default_enabled=False,
        description='N 日动量为正、20 日年化波动率低于阈值且稳居 MA20 上方；适合稳健大票观察。',
        fields=[
            WatchRuleFieldSpec(key='momentum_days', label='动量周期', kind='number', default=20, minimum=5, maximum=60),
            WatchRuleFieldSpec(key='vol_max', label='最大年化波动率', kind='number', default=0.30, minimum=0.05, maximum=1.50, step=0.05),
            WatchRuleFieldSpec(key='require_above_ma20', label='要求站上 MA20', kind='boolean', default=True),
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
        need = max(p.momentum_days + 1, 21)
        if len(seq) < need:
            return None
        last = seq[-1]
        if now - closed_time(last.time, '1d') > 86400 * 4:
            return None

        base = seq[-(p.momentum_days + 1)].close
        if base <= 0:
            return None
        momentum_pct = (last.close - base) / base * 100.0
        if momentum_pct <= 0:
            return None

        returns: list[float] = []
        for a, b in zip(seq[-21:-1], seq[-20:]):
            if a.close <= 0:
                return None
            returns.append((b.close - a.close) / a.close)
        mean = sum(returns) / len(returns)
        var = sum((r - mean) ** 2 for r in returns) / max(len(returns) - 1, 1)
        ann_vol = math.sqrt(var) * math.sqrt(252.0)
        if ann_vol >= p.vol_max:
            return None

        closes = [b.close for b in seq]
        ma20 = _sma(closes, 20)[-1]
        if p.require_above_ma20 and (ma20 is None or last.close <= ma20):
            return None

        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval='1d',
            source=source,
            closed_ts=closed_time(last.time, '1d'),
            title=f'低波趋势 · 动量 {momentum_pct:+.1f}% / 波动 {ann_vol*100:.1f}%',
            stage='confirmed',
            risk_valid=True,
            details={
                'momentum_pct': round(momentum_pct, 2),
                'annual_vol_pct': round(ann_vol * 100.0, 2),
                'ma20': round(ma20, 4) if ma20 is not None else None,
                'reference_price': last.close,
                'overlay': {
                    'label': f'低波趋势 · {symbol} (1d)',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'circle', 'color': '#34d399', 'text': '低波'}],
                    'price_lines': ([{'price': ma20, 'color': '#38bdf8', 'title': 'MA20', 'style': 'dashed'}] if ma20 is not None else []),
                },
                'disclaimer': '仅观察参考，不构成自动下单。',
            },
        )
