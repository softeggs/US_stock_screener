"""Connors RSI(2) 门控均值回归规则（v1.1.0：单买点 + 三档场景离场并行监控 + Ras 开关）。

推荐组合层用法（来自本地历史回测 absorption_study）：
- 同日多票触发时按前一日 RSI(2) 升序优先，且每日最多新开 1 槽（max_new_per_day=1）；
- 与 boll_rsi_resonance 固定 2+2 分槽（总槽位上限 4，单槽 25%）；
- 默认关闭 QQQ>MA50 门控（实证明显削弱急跌均值回归收益），如需保守抗跌可手动开启；
- 三档离场参考线（prev_high / rsi70 / trail5）并行展示，由用户结合市场状态三选一；
  不建议默认把真实单笔仓位硬拆 1/3+1/3+1/3 死锁槽位。
"""
from __future__ import annotations

import math
from typing import Any, Literal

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

ExitMode = Literal['prev_high', 'sma5', 'rsi70', 'trail5']
DISCLAIMER = (
    '仅观察参考，不构成自动下单或投资建议；三档离场状态均为已闭合日线虚拟追踪，'
    '不读取真实持仓；推荐组合层：每日最多新开 1 槽、同日按 RSI(2) 升序、与 BOLL+RSI 固定 2+2 分槽。'
)
EXIT_LEG_META: dict[str, tuple[str, str, str]] = {
    'prev_high': ('震荡档 · 突破前高', '小幅震荡 / 弱市', '#facc15'),
    'rsi70': ('轮动档 · RSI(2)>阈值', '常规轮动市', '#f59e0b'),
    'trail5': ('趋势档 · 回撤追踪', '单边强趋势', '#30d158'),
}


def _wilder_rsi_with_state(
    closes: list[float], period: int = 2
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Wilder RMA 口径 RSI（同时返回递推 avg_gain / avg_loss 供闭式反推临界价）。"""
    n = len(closes)
    rsi_out: list[float | None] = [None] * n
    gain_out: list[float | None] = [None] * n
    loss_out: list[float | None] = [None] * n
    if n <= period:
        return rsi_out, gain_out, loss_out

    deltas = [closes[i] - closes[i - 1] for i in range(1, period + 1)]
    gain = sum(max(d, 0.0) for d in deltas) / float(period)
    loss = sum(max(-d, 0.0) for d in deltas) / float(period)

    def _to_rsi(g: float, l: float) -> float:
        if l == 0.0:
            return 100.0 if g > 0.0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    rsi_out[period] = _to_rsi(gain, loss)
    gain_out[period] = gain
    loss_out[period] = loss
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        gain = (gain * (period - 1) + max(d, 0.0)) / float(period)
        loss = (loss * (period - 1) + max(-d, 0.0)) / float(period)
        rsi_out[i] = _to_rsi(gain, loss)
        gain_out[i] = gain
        loss_out[i] = loss
    return rsi_out, gain_out, loss_out


def _wilder_rsi(closes: list[float], period: int = 2) -> list[float | None]:
    """Wilder RMA 口径 RSI（向后兼容旧导入签名）。"""
    rsi_out, _, _ = _wilder_rsi_with_state(closes, period)
    return rsi_out


def _solve_rsi_trigger_close(
    prev_avg_gain: float | None,
    prev_avg_loss: float | None,
    prev_close: float,
    period: int = 2,
    target_rsi: float = 70.0,
) -> float | None:
    """闭式反推下一交易日收涨至何价可使 Wilder RSI(period) 恰好达到 target_rsi。"""
    if (
        prev_avg_gain is None
        or prev_avg_loss is None
        or not math.isfinite(prev_avg_gain)
        or not math.isfinite(prev_avg_loss)
        or not math.isfinite(prev_close)
        or not (0.0 < target_rsi < 100.0)
    ):
        return None
    if prev_avg_loss == 0.0:
        return None
    rs_target = target_rsi / (100.0 - target_rsi)
    # 若假设次日收涨 Δ >= 0，则次日 loss = ((period - 1) / period) * prev_avg_loss
    k = float(period - 1)
    delta = rs_target * k * prev_avg_loss - k * prev_avg_gain
    if not math.isfinite(delta) or delta < 0.0:
        return None
    return round(prev_close + delta, 4)


def _passes_optional_gates(
    symbol: str,
    seq: list[Candle],
    idx: int,
    closes: list[float],
    white_seq: list[float | None] | None,
    yellow_seq: list[float | None] | None,
    p: 'Parameters',
    benchmarks: dict[tuple[str, Interval], list[Candle]] | None,
) -> tuple[bool, dict[str, Any]]:
    """检查知行多头与 QQQ>MA50 可选门控（QQQ 严格 Fail-Closed，均严格因果 <= idx）。"""
    meta: dict[str, Any] = {'zhixing_bull_checked': False, 'qqq_bull_checked': False}
    bar = seq[idx]
    if p.require_zhixing_bull:
        if white_seq is None or yellow_seq is None:
            return False, meta
        w, y = white_seq[idx], yellow_seq[idx]
        if w is None or y is None or not math.isfinite(w) or not math.isfinite(y):
            return False, meta
        if not (w >= y and bar.close >= y):
            return False, meta
        meta['zhixing_bull_checked'] = True
        meta['daily_white'] = round(w, 4)
        meta['daily_yellow'] = round(y, 4)

    if p.qqq_gate:
        bar_day = market_day(bar.time, '1d')
        qqq_bars = (benchmarks or {}).get(('QQQ', '1d'))
        if qqq_bars is None and symbol == 'QQQ':
            qqq_bars = seq
        if not qqq_bars or len(qqq_bars) < 50:
            return False, meta
        qqq_causal = [b for b in qqq_bars if market_day(b.time, '1d') <= bar_day]
        if len(qqq_causal) < 50:
            return False, meta
        q_ma50_seq = _sma([b.close for b in qqq_causal], 50)
        q_ma = q_ma50_seq[-1]
        q_last = qqq_causal[-1]
        if q_ma is None or not math.isfinite(q_ma) or q_last.close <= q_ma:
            return False, meta
        meta['qqq_bull_checked'] = True
        meta['qqq_close'] = round(q_last.close, 4)
        meta['qqq_ma50'] = round(q_ma, 4)

    return True, meta


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    rsi_threshold: float = Field(default=10.0, ge=1.0, le=30.0)
    sma_trend_period: int = Field(default=200, ge=50, le=250)
    exit_mode: ExitMode = 'prev_high'
    require_zhixing_bull: bool = False
    qqq_gate: bool = False
    emit_exit_ref: bool = True
    max_bar_age_days: int = Field(default=4, ge=1, le=10)
    # v1.1.0 新增：三档并行离场监控与 Ras 提醒开关
    parallel_exit_monitor: bool = True
    exit_ras_notify: bool = True
    rsi_exit_threshold: float = Field(default=70.0, ge=50.0, le=95.0)
    trail_drawdown_pct: float = Field(default=5.0, ge=1.0, le=15.0)
    track_lookback_days: int = Field(default=30, ge=5, le=60)


def _build_overlay(
    symbol: str,
    focus_bar: Candle,
    sig_bar: Candle,
    sig_rsi: float,
    sma_trend_v: float,
    sma_trend_period: int,
    exit_profiles: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """构建兼容 buildGenericOverlay 的三色离场参考线 overlay。"""
    markers: list[dict[str, Any]] = [{
        'time': sig_bar.time,
        'position': 'belowBar',
        'shape': 'arrowUp',
        'color': '#30d158',
        'text': f'RSI2 {sig_rsi:.1f}',
    }]
    price_lines: list[dict[str, Any]] = [
        {'price': round(sma_trend_v, 4), 'color': '#38bdf8', 'title': f'SMA{sma_trend_period}', 'style': 'dotted'},
    ]
    for leg_key in ('prev_high', 'rsi70', 'trail5'):
        prof = exit_profiles.get(leg_key)
        if not prof:
            continue
        label, _, color = EXIT_LEG_META[leg_key]
        status = prof.get('status')
        ref_price = prof.get('ref_price')
        if isinstance(ref_price, (int, float)) and math.isfinite(ref_price) and ref_price > 0:
            short_title = label.split(' · ')[0]
            suffix = '已触发' if status == 'triggered' else ('追踪' if status == 'activated' else '参考')
            price_lines.append({
                'price': round(float(ref_price), 4),
                'color': color,
                'title': f'{short_title}({suffix})',
                'style': 'solid' if status == 'triggered' else 'dashed',
            })
        if status == 'triggered' and prof.get('trigger_time') == focus_bar.time:
            markers.append({
                'time': focus_bar.time,
                'position': 'aboveBar',
                'shape': 'circle',
                'color': color,
                'text': label.split(' · ')[0],
            })
    return {
        'label': f'Connors RSI-2 三档观察 · {symbol} (1d)',
        'focus_time': focus_bar.time,
        'markers': markers,
        'price_lines': price_lines,
    }


def trace_virtual_exits(
    symbol: str,
    seq: list[Candle],
    source: Source,
    p: Parameters,
    *,
    benchmarks: dict[tuple[str, Interval], list[Candle]] | None = None,
    recent_triggered_days: int = 5,
) -> dict[str, Any] | None:
    """基于已闭合日线严格因果推演最近一次买点后的三档并行离场状态（不读真实持仓）。"""
    need = max(p.sma_trend_period, 114 if p.require_zhixing_bull else 5, 5)
    if len(seq) < need:
        return None

    closes = [b.close for b in seq]
    sma_trend = _sma(closes, p.sma_trend_period)
    sma5 = _sma(closes, 5)
    rsi2, avg_gains, avg_losses = _wilder_rsi_with_state(closes, 2)
    white_seq: list[float | None] | None = None
    yellow_seq: list[float | None] | None = None
    if p.require_zhixing_bull:
        _, white_seq = calc_double_ema(closes)
        yellow_seq = calc_yellow_line(closes)

    n = len(seq)
    search_start = max(p.sma_trend_period - 1, 2, n - p.track_lookback_days)
    # 定位回看窗口内最近一次满足全部入场条件的信号日（保持前向因果扫描，仅记录未重入的首个有效段或最新信号）
    sig_idx: int | None = None
    sig_gate_meta: dict[str, Any] = {}
    for idx in range(n - 1, search_start - 1, -1):
        tv = sma_trend[idx]
        rv = rsi2[idx]
        if tv is None or rv is None or not math.isfinite(tv) or not math.isfinite(rv):
            continue
        if seq[idx].close > tv and rv < p.rsi_threshold:
            ok, g_meta = _passes_optional_gates(symbol, seq, idx, closes, white_seq, yellow_seq, p, benchmarks)
            if ok:
                sig_idx = idx
                sig_gate_meta = g_meta
                break

    if sig_idx is None:
        return None

    sig_bar = seq[sig_idx]
    sig_rsi = float(rsi2[sig_idx])  # type: ignore[arg-type]
    sig_sma_trend = float(sma_trend[sig_idx])  # type: ignore[arg-type]
    last = seq[-1]
    last_idx = n - 1
    last_rsi = float(rsi2[last_idx]) if rsi2[last_idx] is not None else None
    last_sma_trend = float(sma_trend[last_idx]) if sma_trend[last_idx] is not None else sig_sma_trend
    last_sma5 = float(sma5[last_idx]) if sma5[last_idx] is not None else None
    sig_day_str = market_day(sig_bar.time, '1d').isoformat()
    last_day_str = market_day(last.time, '1d').isoformat()

    is_signal_bar = sig_idx == last_idx
    if is_signal_bar:
        entry_status = 'pending_next_open'
        entry_price = round(last.close, 4)
        entry_day_str = None
        bars_held = 0
        unrealized_pct = 0.0
    else:
        entry_status = 'tracking'
        entry_bar = seq[sig_idx + 1]
        entry_price = round(entry_bar.open, 4)
        entry_day_str = market_day(entry_bar.time, '1d').isoformat()
        bars_held = last_idx - (sig_idx + 1) + 1
        unrealized_pct = round((last.close / entry_bar.open - 1.0) * 100.0, 2) if entry_bar.open > 0 else 0.0

    # 初始化三条独立退出腿
    legs: dict[str, dict[str, Any]] = {
        'prev_high': {
            'label': EXIT_LEG_META['prev_high'][0],
            'scene': EXIT_LEG_META['prev_high'][1],
            'color': EXIT_LEG_META['prev_high'][2],
            'status': 'watching',
            'ref_price': round(last.high, 4),
            'dist_pct': round((last.high / last.close - 1.0) * 100.0, 2) if last.close > 0 else None,
            'trigger_date': None,
            'trigger_time': None,
            'trigger_price': None,
            'trigger_idx': None,
            'est_pnl_pct': None,
        },
        'rsi70': {
            'label': f'轮动档 · RSI(2)>{p.rsi_exit_threshold:g}',
            'scene': EXIT_LEG_META['rsi70'][1],
            'color': EXIT_LEG_META['rsi70'][2],
            'status': 'watching',
            'ref_price': None,
            'current_rsi2': round(last_rsi, 2) if last_rsi is not None else None,
            'target_rsi2': p.rsi_exit_threshold,
            'dist_pct': None,
            'trigger_date': None,
            'trigger_time': None,
            'trigger_price': None,
            'trigger_idx': None,
            'est_pnl_pct': None,
        },
        'trail5': {
            'label': f'趋势档 · 回撤{p.trail_drawdown_pct:g}%追踪',
            'scene': EXIT_LEG_META['trail5'][1],
            'color': EXIT_LEG_META['trail5'][2],
            'status': 'watching',
            'activated': False,
            'peak_high': None,
            'ref_price': round(last.high, 4),
            'dist_pct': round((last.high / last.close - 1.0) * 100.0, 2) if last.close > 0 else None,
            'trail_drawdown_pct': p.trail_drawdown_pct,
            'trigger_date': None,
            'trigger_time': None,
            'trigger_price': None,
            'trigger_idx': None,
            'est_pnl_pct': None,
        },
    }

    just_triggered_legs: list[str] = []
    if not is_signal_bar and entry_price > 0:
        trail_active = False
        peak_high = seq[sig_idx + 1].high
        trail_stop: float | None = None
        for j in range(sig_idx + 1, n):
            bar = seq[j]
            prev_bar = seq[j - 1]
            bar_day = market_day(bar.time, '1d').isoformat()
            bar_rsi = rsi2[j]
            bar_pnl = round((bar.close / entry_price - 1.0) * 100.0, 2)

            # 1) 震荡档：收盘 > 前一日高点
            if legs['prev_high']['status'] != 'triggered' and bar.close > prev_bar.high:
                legs['prev_high'].update({
                    'status': 'triggered',
                    'ref_price': round(prev_bar.high, 4),
                    'dist_pct': 0.0,
                    'trigger_date': bar_day,
                    'trigger_time': bar.time,
                    'trigger_price': round(bar.close, 4),
                    'trigger_idx': j,
                    'est_pnl_pct': bar_pnl,
                })
                if j == last_idx:
                    just_triggered_legs.append('prev_high')

            # 2) 轮动档：Wilder RSI(2) > rsi_exit_threshold
            if legs['rsi70']['status'] != 'triggered' and bar_rsi is not None and bar_rsi > p.rsi_exit_threshold:
                legs['rsi70'].update({
                    'status': 'triggered',
                    'ref_price': round(bar.close, 4),
                    'dist_pct': 0.0,
                    'trigger_date': bar_day,
                    'trigger_time': bar.time,
                    'trigger_price': round(bar.close, 4),
                    'trigger_idx': j,
                    'est_pnl_pct': bar_pnl,
                })
                if j == last_idx:
                    just_triggered_legs.append('rsi70')

            # 3) 趋势档：突破前高激活，之后按峰值回撤 trail_drawdown_pct% 收盘追踪
            if legs['trail5']['status'] != 'triggered':
                if not trail_active and bar.close > prev_bar.high:
                    trail_active = True
                    peak_high = bar.high
                    trail_stop = peak_high * (1.0 - p.trail_drawdown_pct / 100.0)
                    legs['trail5']['status'] = 'activated'
                    legs['trail5']['activated'] = True
                elif trail_active:
                    if bar.high > peak_high:
                        peak_high = bar.high
                    cand_stop = peak_high * (1.0 - p.trail_drawdown_pct / 100.0)
                    trail_stop = cand_stop if trail_stop is None else max(trail_stop, cand_stop)
                    if bar.close < trail_stop:
                        legs['trail5'].update({
                            'status': 'triggered',
                            'peak_high': round(peak_high, 4),
                            'ref_price': round(trail_stop, 4),
                            'dist_pct': 0.0,
                            'trigger_date': bar_day,
                            'trigger_time': bar.time,
                            'trigger_price': round(bar.close, 4),
                            'trigger_idx': j,
                            'est_pnl_pct': bar_pnl,
                        })
                        if j == last_idx:
                            just_triggered_legs.append('trail5')

        if legs['trail5']['status'] == 'activated' and trail_stop is not None:
            legs['trail5']['peak_high'] = round(peak_high, 4)
            legs['trail5']['ref_price'] = round(trail_stop, 4)
            legs['trail5']['dist_pct'] = round((trail_stop / last.close - 1.0) * 100.0, 2) if last.close > 0 else None

    # 未触发的轮动档：闭式反推下一交易日需收盘价
    if legs['rsi70']['status'] != 'triggered':
        target_close = _solve_rsi_trigger_close(
            avg_gains[last_idx],
            avg_losses[last_idx],
            last.close,
            period=2,
            target_rsi=p.rsi_exit_threshold,
        )
        legs['rsi70']['ref_price'] = target_close
        legs['rsi70']['dist_pct'] = (
            round((target_close / last.close - 1.0) * 100.0, 2)
            if (target_close is not None and last.close > 0)
            else None
        )

    any_open = any(leg['status'] != 'triggered' for leg in legs.values())
    latest_trigger_idx = max(
        (int(leg['trigger_idx']) for leg in legs.values() if leg.get('trigger_idx') is not None),
        default=-1,
    )
    recently_completed = latest_trigger_idx >= 0 and (last_idx - latest_trigger_idx) <= recent_triggered_days
    is_active = is_signal_bar or any_open or recently_completed

    # 清理内部索引字段，保持 JSON 干净
    public_profiles: dict[str, dict[str, Any]] = {}
    for k, leg in legs.items():
        public_profiles[k] = {fk: fv for fk, fv in leg.items() if fk != 'trigger_idx'}

    overlay = _build_overlay(
        symbol=symbol,
        focus_bar=last,
        sig_bar=sig_bar,
        sig_rsi=sig_rsi,
        sma_trend_v=last_sma_trend,
        sma_trend_period=p.sma_trend_period,
        exit_profiles=public_profiles,
    )

    return {
        'symbol': symbol,
        'interval': '1d',
        'source': source,
        'signal_date': sig_day_str,
        'signal_time': sig_bar.time,
        'signal_rsi2': round(sig_rsi, 2),
        'as_of_date': last_day_str,
        'closed_ts': closed_time(last.time, '1d'),
        'entry_status': entry_status,
        'virtual_entry_date': entry_day_str,
        'virtual_entry_price': entry_price,
        'current_price': round(last.close, 4),
        'current_rsi2': round(last_rsi, 2) if last_rsi is not None else None,
        'sma_trend_period': p.sma_trend_period,
        'sma_trend': round(last_sma_trend, 4),
        'sma5': round(last_sma5, 4) if last_sma5 is not None else None,
        'prev_high': round(seq[-2].high, 4),
        'bars_held': bars_held,
        'unrealized_pnl_pct': unrealized_pct,
        'is_signal_bar': is_signal_bar,
        'is_active': is_active,
        'just_triggered_legs': just_triggered_legs,
        'exit_profiles': public_profiles,
        'overlay': overlay,
        'gate_meta': sig_gate_meta,
        'disclaimer': DISCLAIMER,
    }


class ConnorsRsi2GuardedRule:
    definition = WatchRuleDefinition(
        id='connors_rsi2_guarded',
        version='1.1.0',
        name='Connors RSI-2 均值回归',
        badge='实验观察',
        default_enabled=False,
        default_notify_ras=True,
        description=(
            '日线收盘 > SMA(200) 且 Wilder RSI(2) < 10（可选严格抗熊 5）观察低吸机会；'
            '并行追踪三档离场参考（震荡 prev_high / 轮动 rsi70 / 趋势 trail5），不挂紧止损、不自动下单。'
            '推荐组合层控制：max_new_per_day=1 + RSI(2) 升序 + 与 BOLL+RSI 固定 2+2 分槽。'
        ),
        fields=[
            WatchRuleFieldSpec(key='rsi_threshold', label='RSI(2) 入场阈值', kind='number', default=10.0, minimum=1.0, maximum=30.0, step=0.5),
            WatchRuleFieldSpec(key='sma_trend_period', label='趋势均线周期', kind='number', default=200, minimum=50, maximum=250, step=10),
            WatchRuleFieldSpec(key='exit_mode', label='主展示离场参考', kind='select', default='prev_high', options=['prev_high', 'sma5', 'rsi70', 'trail5']),
            WatchRuleFieldSpec(key='parallel_exit_monitor', label='并行追踪三档离场', kind='boolean', default=True),
            WatchRuleFieldSpec(key='rsi_exit_threshold', label='轮动档 RSI(2) 退出阈值', kind='number', default=70.0, minimum=50.0, maximum=95.0, step=1.0),
            WatchRuleFieldSpec(key='trail_drawdown_pct', label='趋势档追踪回撤（%）', kind='number', default=5.0, minimum=1.0, maximum=15.0, step=0.5),
            WatchRuleFieldSpec(key='track_lookback_days', label='虚拟追踪回看天数', kind='number', default=30, minimum=5, maximum=60, step=1),
            WatchRuleFieldSpec(key='require_zhixing_bull', label='叠加日线知行多头门控', kind='boolean', default=False),
            WatchRuleFieldSpec(key='qqq_gate', label='叠加 QQQ>MA50 门控（Fail-Closed）', kind='boolean', default=False),
            WatchRuleFieldSpec(key='emit_exit_ref', label='同时提示离场参考', kind='boolean', default=True),
            WatchRuleFieldSpec(key='exit_ras_notify', label='三档离场触发时推送 Ras', kind='boolean', default=True),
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

        # 并行追踪模式：统一推演三档离场状态（仅在买点日或任意腿当日新触发时产出事件）
        if p.parallel_exit_monitor:
            mon = trace_virtual_exits(symbol, seq, source, p, benchmarks=benchmarks)
            if mon is None:
                return None
            profiles = mon['exit_profiles']
            if mon['is_signal_bar']:
                active_mode = p.exit_mode
                if active_mode == 'sma5':
                    exit_ref_price = round(sma5_v, 4) if sma5_v is not None else None
                else:
                    exit_ref_price = profiles.get(active_mode, {}).get('ref_price')
                details: dict[str, Any] = {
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
                    'virtual_entry_date': mon['virtual_entry_date'],
                    'virtual_entry_price': mon['virtual_entry_price'],
                    'bars_held': mon['bars_held'],
                    'exit_profiles': profiles,
                    'exit_ras_notify': p.exit_ras_notify,
                    'portfolio_guidance': 'max_new_per_day=1；同日多票按 RSI(2) 升序优先；与 BOLL+RSI 方案B 固定 2+2 分槽。',
                    'overlay': mon['overlay'],
                    'disclaimer': DISCLAIMER,
                    **mon['gate_meta'],
                }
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

            just_legs: list[str] = mon['just_triggered_legs']
            if p.emit_exit_ref and just_legs:
                leg_names = ' / '.join(EXIT_LEG_META[k][0].split(' · ')[0] for k in just_legs if k in EXIT_LEG_META)
                return WatchRuleHit(
                    rule_id=self.definition.id,
                    version=self.definition.version,
                    symbol=symbol,
                    interval='1d',
                    source=source,
                    closed_ts=closed_time(last.time, '1d'),
                    title=f'Connors RSI-2 离场触发 · {leg_names}',
                    stage='preview',
                    risk_valid=None,
                    details={
                        'signal_type': 'exit_monitor',
                        'direction': 'long',
                        'exit_mode': p.exit_mode,
                        'reference_price': round(last.close, 4),
                        'rsi2': round(rsi_v, 2),
                        'prev_high': round(prev.high, 4),
                        'sma5': round(sma5_v, 4) if sma5_v is not None else None,
                        'virtual_entry_date': mon['virtual_entry_date'],
                        'virtual_entry_price': mon['virtual_entry_price'],
                        'bars_held': mon['bars_held'],
                        'just_triggered_legs': just_legs,
                        'exit_profiles': profiles,
                        'exit_ras_notify': p.exit_ras_notify,
                        'overlay': mon['overlay'],
                        'disclaimer': DISCLAIMER,
                    },
                )
            return None

        # 兼容关闭并行监控时的轻量单日判定路径
        white_seq = yellow_seq = None
        if p.require_zhixing_bull:
            _, white_seq = calc_double_ema(closes)
            yellow_seq = calc_yellow_line(closes)
        if last.close > trend_v and rsi_v < p.rsi_threshold:
            ok, g_meta = _passes_optional_gates(symbol, seq, len(seq) - 1, closes, white_seq, yellow_seq, p, benchmarks)
            if not ok:
                return None
            exit_ref_price = round(prev.high, 4) if p.exit_mode == 'prev_high' else (round(sma5_v, 4) if sma5_v is not None else None)
            exit_ref_label = '前日高点' if p.exit_mode == 'prev_high' else ('SMA5' if p.exit_mode == 'sma5' else p.exit_mode)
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
                details={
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
                    'overlay': {
                        'label': f'Connors RSI-2 回调观察 · {symbol} (1d)',
                        'focus_time': last.time,
                        'markers': [{'time': last.time, 'position': 'belowBar', 'shape': 'arrowUp', 'color': '#30d158', 'text': f'RSI2 {rsi_v:.1f}'}],
                        'price_lines': [
                            {'price': round(trend_v, 4), 'color': '#38bdf8', 'title': f'SMA{p.sma_trend_period}', 'style': 'dotted'},
                            *([{'price': exit_ref_price, 'color': '#30d158', 'title': f'离场参考({exit_ref_label})', 'style': 'dashed'}] if exit_ref_price is not None else []),
                        ],
                    },
                    'disclaimer': DISCLAIMER,
                    **g_meta,
                },
            )

        if p.emit_exit_ref and rsi2[-2] is not None and rsi2[-2] < p.rsi_threshold:
            if p.exit_mode == 'sma5':
                triggered = sma5_v is not None and last.close > sma5_v
                ref_price = round(sma5_v, 4) if sma5_v is not None else round(prev.high, 4)
                ref_label = '收复 SMA5'
            elif p.exit_mode == 'rsi70':
                triggered = rsi_v > p.rsi_exit_threshold
                ref_price = round(last.close, 4)
                ref_label = f'RSI(2)>{p.rsi_exit_threshold:g}'
            else:
                triggered = last.close > prev.high
                ref_price = round(prev.high, 4)
                ref_label = '突破前高'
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
                        'exit_ras_notify': p.exit_ras_notify,
                        'overlay': {
                            'label': f'Connors RSI-2 离场参考 · {symbol} (1d)',
                            'focus_time': last.time,
                            'markers': [{'time': last.time, 'position': 'aboveBar', 'shape': 'circle', 'color': '#f59e0b', 'text': ref_label}],
                            'price_lines': [{'price': ref_price, 'color': '#f59e0b', 'title': f'离场参考({ref_label})', 'style': 'dashed'}],
                        },
                        'disclaimer': DISCLAIMER,
                    },
                )
        return None
