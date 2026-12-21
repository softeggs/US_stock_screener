"""平台整理突破（美股日线已闭合口径）：近 N 日箱体振幅收敛后放量突破上沿。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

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
    platform_days: int = Field(default=10, ge=5, le=40)
    range_pct_max: float = Field(default=8.0, ge=2.0, le=25.0)
    vol_ratio_min: float = Field(default=1.5, ge=1.0, le=6.0)
    min_change_pct: float = Field(default=1.0, ge=0.0, le=15.0)


class PlatformBreakoutRule:
    definition = WatchRuleDefinition(
        id='platform_breakout',
        version='1.0.0',
        name='平台整理突破',
        badge='实验观察',
        default_enabled=False,
        description='日线近 N 日窄幅横盘（箱体振幅收敛）后放量突破平台上沿；仅本地观察提示。',
        fields=[
            WatchRuleFieldSpec(key='platform_days', label='平台天数', kind='number', default=10, minimum=5, maximum=40),
            WatchRuleFieldSpec(key='range_pct_max', label='最大振幅（%）', kind='number', default=8.0, minimum=2.0, maximum=25.0, step=0.5),
            WatchRuleFieldSpec(key='vol_ratio_min', label='最低量比', kind='number', default=1.5, minimum=1.0, maximum=6.0, step=0.1),
            WatchRuleFieldSpec(key='min_change_pct', label='最低涨幅（%）', kind='number', default=1.0, minimum=0.0, maximum=15.0, step=0.2),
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
        need = max(p.platform_days + 2, 7)
        if len(seq) < need:
            return None
        last = seq[-1]
        prev = seq[-2]
        if now - closed_time(last.time, '1d') > 86400 * 4:
            return None

        box = seq[-(p.platform_days + 1):-1]
        box_hi = max(b.high for b in box)
        box_lo = min(b.low for b in box)
        if box_lo <= 0 or prev.close <= 0:
            return None
        range_pct = (box_hi - box_lo) / box_lo * 100.0
        if range_pct > p.range_pct_max or last.close <= box_hi:
            return None

        avg_vol = sum(float(b.volume or 0) for b in seq[-6:-1]) / 5.0
        vol_ratio = (float(last.volume or 0) / avg_vol) if avg_vol > 0 else 0.0
        change_pct = (last.close - prev.close) / prev.close * 100.0
        if vol_ratio < p.vol_ratio_min or change_pct < p.min_change_pct:
            return None

        stop = round(box_lo * 0.995, 4)
        risk_pct = (last.close - stop) / last.close * 100.0 if last.close > 0 else 0.0
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval='1d',
            source=source,
            closed_ts=closed_time(last.time, '1d'),
            title=f'平台突破 · 振幅 {range_pct:.1f}% / 量比 {vol_ratio:.2f}x',
            stage='confirmed',
            risk_valid=0.5 <= risk_pct <= 10.0,
            details={
                'box_high': round(box_hi, 4),
                'box_low': round(box_lo, 4),
                'range_pct': round(range_pct, 2),
                'vol_ratio': round(vol_ratio, 2),
                'change_pct': round(change_pct, 2),
                'reference_price': last.close,
                'stop': stop,
                'overlay': {
                    'label': f'平台整理突破 · {symbol} (1d)',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'arrowUp', 'color': '#30d158', 'text': '突破'}],
                    'price_lines': [
                        {'price': box_hi, 'color': '#38bdf8', 'title': '箱体上沿', 'style': 'dashed'},
                        {'price': box_lo, 'color': '#f59e0b', 'title': '箱体下沿', 'style': 'dotted'},
                    ],
                },
                'disclaimer': '仅观察参考，不构成自动下单；箱体下沿仅供参考止损位。',
            },
        )
