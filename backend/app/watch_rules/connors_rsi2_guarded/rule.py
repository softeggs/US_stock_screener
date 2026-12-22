"""Connors RSI(2) 门控均值回归规则（仅日线已闭合观察提示，不挂紧止损、不自动下单）。

推荐组合层用法（来自本地历史回测 absorption_study）：
- 同日多票触发时按前一日 RSI(2) 升序优先，且每日最多新开 1 槽（max_new_per_day=1）；
- 与 boll_rsi_resonance 固定 2+2 分槽（总槽位上限 4，单槽 25%）；
- 默认关闭 QQQ>MA50 门控（实证明显削弱急跌均值回归收益），如需保守抗跌可手动开启。
"""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...cross_predictor import _sma
from ...defense_lines import calc_double_ema, calc_yellow_line
from ...schemas import Candle, Interval, Source
from ..base import (
    WatchRuleConfig,
    WatchRuleDefinition,
    WatchRuleFieldSpec,
    WatchRuleHit,
    closed_time,
    market_day,
    with_params,
)

ExitMode = Literal['prev_high', 'sma5']
DISCLAIMER = (
    '仅观察参考，不构成自动下单或投资建议；本规则不挂紧止损，'
    '推荐组合层控制：每日最多新开 1 槽、同日多票按 RSI(2) 升序优先、与 BOLL+RSI 方案 B 固定 2+2 分槽。'
)


def _wilder_rsi(closes: list[float], period: int = 2) -> list[float | None]:
    """Wilder RMA 口径 RSI（首值用前 period 个涨跌幅算术均值初始化）。"""
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return out
    deltas = [closes[i] - closes[i - 1] for i in range(1, period + 1)]
    gain = sum(max(d, 0.0) for d in deltas) / float(period)
    loss = sum(max(-d, 0.0) for d in deltas) / float(period)

    def _to_rsi(g: float, l: float) -> float:
        if l == 0.0:
            return 100.0 if g > 0.0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[period] = _to_rsi(gain, loss)
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        gain = (gain * (period - 1) + max(d, 0.0)) / float(period)
        loss = (loss * (period - 1) + max(-d, 0.0)) / float(period)
        out[i] = _to_rsi(gain, loss)
    return out


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rsi_threshold: float = Field(default=10.0, ge=1.0, le=30.0)
    sma_trend_period: int = Field(default=200, ge=50, le=250)
    exit_mode: ExitMode = 'prev_high'
    require_zhixing_bull: bool = False
    qqq_gate: bool = False
    emit_exit_ref: bool = True
    max_bar_age_days: int = Field(default=4, ge=1, le=10)


class ConnorsRsi2GuardedRule:
    definition = WatchRuleDefinition(
        id='connors_rsi2_guarded',
        version='1.0.0',
        name='Connors RSI-2 均值回归',
        badge='实验观察',
        default_enabled=False,
        default_notify_ras=False,
        description=(
            '日线收盘 > SMA(200) 且 Wilder RSI(2) < 10（可选严格抗熊 5）观察低吸机会；'
            '收盘 > 前日高点（或 SMA5）作为离场参考，不挂紧止损。'
            '推荐组合层控制：max_new_per_day=1 + RSI(2) 升序 + 与 BOLL+RSI 固定 2+2 分槽。'
        ),
        fields=[
            WatchRuleFieldSpec(key='rsi_threshold', label='RSI(2) 入场阈值', kind='number', default=10.0, minimum=1.0, maximum=30.0, step=0.5),
            WatchRuleFieldSpec(key='sma_trend_period', label='趋势均线周期', kind='number', default=200, minimum=50, maximum=250, step=10),
            WatchRuleFieldSpec(key='exit_mode', label='离场参考模式', kind='select', default='prev_high', options=['prev_high', 'sma5']),
            WatchRuleFieldSpec(key='require_zhixing_bull', label='叠加日线知行多头门控', kind='boolean', default=False),
            WatchRuleFieldSpec(key='qqq_gate', label='叠加 QQQ>MA50 门控（Fail-Closed）', kind='boolean', default=False),
            WatchRuleFieldSpec(key='emit_exit_ref', label='同时提示离场参考', kind='boolean', default=True),
            WatchRuleFieldSpec(key='max_bar_age_days', label='提示有效天数', kind='number', default=4, minimum=1, maximum=10),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        try:
            p = Parameters.model_validate(config.params)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        return with_params(config, p)

    def intervals(self, config: WatchRuleConfig) -> tuple[Interval, ...]:
        del config
        return ('1d',)

    def benchmark_requests(self, config: WatchRuleConfig) -> tuple[tuple[str, Interval], ...]:
        p = Parameters.model_validate(config.params)
        if p.qqq_gate:
            return (('QQQ', '1d'),)
        return ()

    def evaluate(
        self,
        symbol: str,
        config: WatchRuleConfig,
        candles: dict[Interval, list[Candle]],
        source: Source,
        now: int,
        benchmarks: dict[tuple[str, Interval], list[Candle]] | None = None,
    ) -> WatchRuleHit | None:
        p = Parameters.model_validate(config.params)
        seq = candles['1d']
        need = max(p.sma_trend_period, 114 if p.require_zhixing_bull else 5, 5)
        if len(seq) < need:
            return None

        last = seq[-1]
        prev = seq[-2]
        if now - closed_time(last.time, '1d') > p.max_bar_age_days * 86400:
            return None

        closes = [b.close for b in seq]
        sma_trend = _sma(closes, p.sma_trend_period)
        sma5 = _sma(closes, 5)
        rsi2 = _wilder_rsi(closes, 2)

        trend_v = sma_trend[-1]
        rsi_v = rsi2[-1]
        sma5_v = sma5[-1]
        if trend_v is None or rsi_v is None or not math.isfinite(trend_v) or not math.isfinite(rsi_v):
            return None

        last_day = market_day(last.time, '1d')

        # 1) 入场观察判定：close > SMA(trend) 且 Wilder RSI(2) < threshold
        entry_hit = last.close > trend_v and rsi_v < p.rsi_threshold
        if entry_hit:
            zhixing_checked = False
            zhixing_white: float | None = None
            zhixing_yellow: float | None = None
            if p.require_zhixing_bull:
                # 复用 defense_lines.py 既有纯函数，避免公式漂移
                _, white_seq = calc_double_ema(closes)
                yellow_seq = calc_yellow_line(closes)
                w, y = white_seq[-1], yellow_seq[-1]
                if w is None or y is None or not math.isfinite(w) or not math.isfinite(y):
                    return None
                if not (w >= y and last.close >= y):
                    return None
                zhixing_checked = True
                zhixing_white = round(w, 4)
                zhixing_yellow = round(y, 4)

            qqq_checked = False
            qqq_close: float | None = None
            qqq_ma50: float | None = None
            if p.qqq_gate:
                # Fail-Closed：QQQ 数据缺失、未预热满 50 日或非多头一律拦截
                qqq_bars = (benchmarks or {}).get(('QQQ', '1d'))
                if qqq_bars is None and symbol == 'QQQ':
                    qqq_bars = seq
                if not qqq_bars or len(qqq_bars) < 50:
                    return None
                # 严格因果：仅使用 <= 当前已闭合交易日的 QQQ 日线
                qqq_causal = [b for b in qqq_bars if market_day(b.time, '1d') <= last_day]
                if len(qqq_causal) < 50:
                    return None
                q_ma50_seq = _sma([b.close for b in qqq_causal], 50)
                q_ma = q_ma50_seq[-1]
                q_last = qqq_causal[-1]
                if q_ma is None or not math.isfinite(q_ma) or q_last.close <= q_ma:
                    return None
                qqq_checked = True
                qqq_close = round(q_last.close, 4)
                qqq_ma50 = round(q_ma, 4)

            exit_ref_price = round(prev.high, 4) if p.exit_mode == 'prev_high' else (round(sma5_v, 4) if sma5_v is not None else None)
            exit_ref_label = '前日高点' if p.exit_mode == 'prev_high' else 'SMA5'
            price_lines: list[dict[str, object]] = [
                {'price': round(trend_v, 4), 'color': '#38bdf8', 'title': f'SMA{p.sma_trend_period}', 'style': 'dotted'},
            ]
            if exit_ref_price is not None:
                price_lines.append({'price': exit_ref_price, 'color': '#30d158', 'title': f'离场参考({exit_ref_label})', 'style': 'dashed'})

            details: dict[str, object] = {
                'signal_type': 'entry_long',
                'direction': 'long',
                'rsi2': round(rsi_v, 2),
                'rsi_threshold': p.rsi_threshold,
                'sma_trend_period': p.sma_trend_period,
                'sma_trend': round(trend_v, 4),
                'sma5': round(sma5_v, 4) if sma5_v is not None else None,
                'prev_high': round(prev.high, 4),
                'exit_mode': p.exit_mode,
                'exit_ref_price': exit_ref_price,
                'reference_price': round(last.close, 4),
                'zhixing_bull_checked': zhixing_checked,
                'qqq_bull_checked': qqq_checked,
                'portfolio_guidance': 'max_new_per_day=1；同日多票按 RSI(2) 升序优先；与 BOLL+RSI 方案B 固定 2+2 分槽。',
                'overlay': {
                    'label': f'Connors RSI-2 回调观察 · {symbol} (1d)',
                    'focus_time': last.time,
                    'markers': [{
                        'time': last.time,
                        'position': 'belowBar',
                        'shape': 'arrowUp',
                        'color': '#30d158',
                        'text': f'RSI2 {rsi_v:.1f}',
                    }],
                    'price_lines': price_lines,
                },
                'disclaimer': DISCLAIMER,
            }
            if zhixing_white is not None and zhixing_yellow is not None:
                details['daily_white'] = zhixing_white
                details['daily_yellow'] = zhixing_yellow
            if qqq_close is not None and qqq_ma50 is not None:
                details['qqq_close'] = qqq_close
                details['qqq_ma50'] = qqq_ma50

            return WatchRuleHit(
                rule_id=self.definition.id,
                version=self.definition.version,
                symbol=symbol,
                interval='1d',
                source=source,
                closed_ts=closed_time(last.time, '1d'),
                title=f'Connors RSI-2 低吸观察 · RSI2={rsi_v:.1f}',
                stage='confirmed',
                risk_valid=None,
                details=details,
            )

        # 2) 离场参考提示（不读真实持仓，仅当昨日处于超卖且今日满足退出条件时提示）
        if p.emit_exit_ref and rsi2[-2] is not None and rsi2[-2] < p.rsi_threshold:
            if p.exit_mode == 'prev_high':
                triggered = last.close > prev.high
                ref_price = round(prev.high, 4)
                ref_label = '突破前高'
            else:
                triggered = sma5_v is not None and last.close > sma5_v
                ref_price = round(sma5_v, 4) if sma5_v is not None else round(prev.high, 4)
                ref_label = '收复 SMA5'
            if triggered:
                return WatchRuleHit(
                    rule_id=self.definition.id,
                    version=self.definition.version,
                    symbol=symbol,
                    interval='1d',
                    source=source,
                    closed_ts=closed_time(last.time, '1d'),
                    title=f'Connors RSI-2 离场参考 · {ref_label}',
                    stage='preview',
                    risk_valid=None,
                    details={
                        'signal_type': 'exit_ref_long',
                        'direction': 'long',
                        'exit_mode': p.exit_mode,
                        'exit_ref_price': ref_price,
                        'reference_price': round(last.close, 4),
                        'rsi2': round(rsi_v, 2),
                        'prev_rsi2': round(float(rsi2[-2]), 2),
                        'prev_high': round(prev.high, 4),
                        'sma5': round(sma5_v, 4) if sma5_v is not None else None,
                        'overlay': {
                            'label': f'Connors RSI-2 离场参考 · {symbol} (1d)',
                            'focus_time': last.time,
                            'markers': [{
                                'time': last.time,
                                'position': 'aboveBar',
                                'shape': 'circle',
                                'color': '#f59e0b',
                                'text': ref_label,
                            }],
                            'price_lines': [
                                {'price': ref_price, 'color': '#f59e0b', 'title': f'离场参考({ref_label})', 'style': 'dashed'},
                            ],
                        },
                        'disclaimer': DISCLAIMER,
                    },
                )

        return None
