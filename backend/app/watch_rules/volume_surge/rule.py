"""放量异动规则：基于已闭合 K 线检测成交量相对前 N 根均量突增。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    interval: Literal['15m', '1h', '1d'] = '1h'
    lookback_bars: int = Field(default=20, ge=5, le=60)
    min_vol_ratio: float = Field(default=2.0, ge=1.2, le=10.0)
    direction: Literal['any', 'up', 'down'] = 'up'
    min_change_pct: float = Field(default=1.0, ge=0.0, le=20.0)
    max_bar_age_bars: int = Field(default=2, ge=1, le=6)


class VolumeSurgeRule:
    definition = WatchRuleDefinition(
        id='volume_surge',
        version='1.0.0',
        name='放量异动观察',
        badge='通用规则',
        default_enabled=False,
        description='监测已闭合 K 线成交量较前 N 根均量显著放大，并可叠加涨跌幅方向过滤；仅本地提示。',
        fields=[
            WatchRuleFieldSpec(key='interval', label='周期', kind='select', default='1h', options=['15m', '1h', '1d']),
            WatchRuleFieldSpec(key='lookback_bars', label='均量回看柱数', kind='number', default=20, minimum=5, maximum=60),
            WatchRuleFieldSpec(key='min_vol_ratio', label='最低量比', kind='number', default=2.0, minimum=1.2, maximum=10.0, step=0.1),
            WatchRuleFieldSpec(key='direction', label='方向过滤', kind='select', default='up', options=['up', 'down', 'any']),
            WatchRuleFieldSpec(key='min_change_pct', label='最低涨跌幅（%）', kind='number', default=1.0, minimum=0.0, maximum=20.0, step=0.2),
            WatchRuleFieldSpec(key='max_bar_age_bars', label='提示有效柱数', kind='number', default=2, minimum=1, maximum=6),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        return with_params(config, Parameters.model_validate(config.params))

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
        if len(seq) < p.lookback_bars + 2:
            return None
        last = seq[-1]
        prev = seq[-2]
        max_age = p.max_bar_age_bars * (DURATION[p.interval] if p.interval != '1d' else 86400)
        if now - closed_time(last.time, p.interval) > max_age:
            return None

        history_vols = [float(b.volume or 0) for b in seq[-(p.lookback_bars + 1):-1]]
        avg_vol = sum(history_vols) / len(history_vols)
        cur_vol = float(last.volume or 0)
        if avg_vol <= 0 or cur_vol <= 0:
            return None
        vol_ratio = cur_vol / avg_vol
        if vol_ratio < p.min_vol_ratio:
            return None

        if prev.close <= 0:
            return None
        change_pct = (last.close - prev.close) / prev.close * 100.0
        if p.direction == 'up' and change_pct < p.min_change_pct:
            return None
        if p.direction == 'down' and change_pct > -p.min_change_pct:
            return None
        if p.direction == 'any' and abs(change_pct) < p.min_change_pct:
            return None

        is_up = change_pct >= 0
        color = '#30d158' if is_up else '#ff453a'
        label = '放量上攻' if is_up else '放量下跌'
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval=p.interval,
            source=source,
            closed_ts=closed_time(last.time, p.interval),
            title=f'{label} · 量比 {vol_ratio:.2f}x',
            stage='confirmed',
            risk_valid=None,
            details={
                'vol_ratio': round(vol_ratio, 2),
                'change_pct': round(change_pct, 2),
                'volume': int(cur_vol),
                'avg_volume': int(avg_vol),
                'reference_price': last.close,
                'overlay': {
                    'label': f'{label} {vol_ratio:.2f}x · {symbol} ({p.interval})',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar' if is_up else 'aboveBar', 'shape': 'arrowUp' if is_up else 'arrowDown', 'color': color, 'text': f'{vol_ratio:.1f}x'}],
                    'price_lines': [{'price': last.close, 'color': color, 'title': '放量收盘', 'style': 'dashed'}],
                },
                'disclaimer': '放量提示仅反映成交量突变，不构成买卖指令。',
            },
        )
