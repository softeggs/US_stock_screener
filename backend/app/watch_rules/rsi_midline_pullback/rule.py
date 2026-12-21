"""RSI 中轴回踩（美股日线已闭合口径）：多头趋势中 RSI 回落至 50 中轴区间企稳。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ...cross_predictor import _rsi, _sma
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
    rsi_period: int = Field(default=14, ge=6, le=24)
    mid_low: float = Field(default=45.0, ge=30.0, le=55.0)
    mid_high: float = Field(default=60.0, ge=45.0, le=70.0)
    strong_lookback: int = Field(default=5, ge=2, le=15)
    strong_threshold: float = Field(default=65.0, ge=55.0, le=85.0)


class RsiMidlinePullbackRule:
    definition = WatchRuleDefinition(
        id='rsi_midline_pullback',
        version='1.0.0',
        name='RSI 中轴回踩',
        badge='实验观察',
        default_enabled=False,
        description='收盘位于 MA60 上方且近 N 日曾处于强势区，今日 RSI 回落至中轴区间企稳；仅本地观察提示。',
        fields=[
            WatchRuleFieldSpec(key='rsi_period', label='RSI 周期', kind='number', default=14, minimum=6, maximum=24),
            WatchRuleFieldSpec(key='mid_low', label='中轴下沿', kind='number', default=45.0, minimum=30.0, maximum=55.0),
            WatchRuleFieldSpec(key='mid_high', label='中轴上沿', kind='number', default=60.0, minimum=45.0, maximum=70.0),
            WatchRuleFieldSpec(key='strong_lookback', label='强势记忆回看', kind='number', default=5, minimum=2, maximum=15),
            WatchRuleFieldSpec(key='strong_threshold', label='强势 RSI 阈值', kind='number', default=65.0, minimum=55.0, maximum=85.0),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        p = Parameters.model_validate(config.params)
        if p.mid_low >= p.mid_high:
            raise ValueError('mid_low 必须小于 mid_high')
        return with_params(config, p)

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
        if len(seq) < max(60, p.rsi_period + p.strong_lookback + 2):
            return None
        last = seq[-1]
        if now - closed_time(last.time, '1d') > 86400 * 4:
            return None

        closes = [b.close for b in seq]
        ma60 = _sma(closes, 60)[-1]
        rsi_seq = _rsi(closes, p.rsi_period)
        rsi_now = rsi_seq[-1]
        if ma60 is None or rsi_now is None or last.close <= ma60:
            return None
        if not (p.mid_low <= rsi_now <= p.mid_high):
            return None
        recent_rsi = [v for v in rsi_seq[-(p.strong_lookback + 1):-1] if v is not None]
        if not recent_rsi or max(recent_rsi) < p.strong_threshold:
            return None

        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval='1d',
            source=source,
            closed_ts=closed_time(last.time, '1d'),
            title=f'RSI 中轴回踩 · RSI {rsi_now:.1f}',
            stage='confirmed',
            risk_valid=True,
            details={
                'rsi': round(rsi_now, 2),
                'recent_rsi_max': round(max(recent_rsi), 2),
                'ma60': round(ma60, 4),
                'reference_price': last.close,
                'overlay': {
                    'label': f'RSI 中轴回踩 · {symbol} (1d)',
                    'focus_time': last.time,
                    'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'circle', 'color': '#38bdf8', 'text': f'RSI {rsi_now:.0f}'}],
                    'price_lines': [{'price': ma60, 'color': '#fb923c', 'title': 'MA60 趋势', 'style': 'dashed'}],
                },
                'disclaimer': '仅观察参考，不构成自动下单。',
            },
        )
