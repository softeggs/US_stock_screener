"""同源技术指标纯函数内核。

严格保持与主线 backend/app/cross_predictor.py 及 backend/app/defense_lines.py
100% 一致的数学计算口径，同时补齐 VWAP、唐奇安通道与美股 ORB 开盘区间指标。
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from .schemas import BarRecord

NY_TZ = ZoneInfo('America/New_York')
WHITE_EMA_PERIOD = 10
YELLOW_SMA_PERIODS: tuple[int, int, int, int] = (14, 28, 57, 114)


def finite(value: float | int | None, fallback: float = 0.0) -> float:
    """将 None / NaN / Inf 安全规整为有限浮点数。"""
    if value is None:
        return fallback
    val = float(value)
    return val if math.isfinite(val) else fallback


def calc_sma(values: Sequence[float], period: int) -> list[float | None]:
    """计算简单移动平均线（与主线 _sma 完全一致）。"""
    result: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return result
    window_sum = 0.0
    for i, val in enumerate(values):
        window_sum += val
        if i >= period:
            window_sum -= values[i - period]
        if i >= period - 1:
            result[i] = window_sum / period
    return result


def calc_ema(values: Sequence[float], period: int) -> list[float | None]:
    """计算指数移动平均线（与主线 _ema 完全一致）。"""
    result: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return result
    k = 2.0 / (period + 1.0)
    prev = sum(values[:period]) / period
    result[period - 1] = prev
    for i in range(period, len(values)):
        prev = prev + (values[i] - prev) * k
        result[i] = prev
    return result


def calc_double_ema(
    closes: Sequence[float],
    period: int = WHITE_EMA_PERIOD,
) -> tuple[list[float | None], list[float | None]]:
    """计算知行白线 EMA(EMA(C, 10), 10)（与 defense_lines.calc_double_ema 完全一致）。"""
    n = len(closes)
    ema1 = calc_ema(closes, period)
    ema2: list[float | None] = [None] * n
    valid_ema1 = [v for v in ema1 if v is not None]
    if len(valid_ema1) < period:
        return ema1, ema2
    nested = calc_ema(valid_ema1, period)
    offset = period - 1
    for i, val in enumerate(nested):
        if val is not None and offset + i < n:
            ema2[offset + i] = val
    return ema1, ema2


def calc_yellow_line(
    closes: Sequence[float],
    periods: Sequence[int] = YELLOW_SMA_PERIODS,
) -> list[float | None]:
    """计算知行黄线 (MA14 + MA28 + MA57 + MA114) / 4（与 defense_lines.calc_yellow_line 完全一致）。"""
    n = len(closes)
    result: list[float | None] = [None] * n
    if not periods or n < max(periods):
        return result
    smas = [calc_sma(closes, p) for p in periods]
    count = float(len(periods))
    for i in range(n):
        vals = [series[i] for series in smas]
        if all(v is not None for v in vals):
            result[i] = sum(v for v in vals if v is not None) / count
    return result


def solve_white_break_price(
    prev_ema1: float,
    prev_ema2: float,
    period: int = WHITE_EMA_PERIOD,
) -> float:
    """闭式求解下一根收盘价刚好触及白线的临界价。"""
    k = 2.0 / (period + 1.0)
    return (prev_ema2 + k * prev_ema1) / (1.0 + k)


def solve_yellow_break_price(
    prev_closes: Sequence[float],
    periods: Sequence[int] = YELLOW_SMA_PERIODS,
) -> float | None:
    """闭式求解下一根收盘价刚好触及黄线的临界价。"""
    if not periods or len(prev_closes) < max(periods) - 1:
        return None
    m = float(len(periods))
    c0 = 0.0
    alpha = 0.0
    for p in periods:
        tail_sum = sum(prev_closes[-(p - 1) :]) if p > 1 else 0.0
        c0 += (tail_sum / p) / m
        alpha += (1.0 / p) / m
    if alpha >= 1.0 - 1e-12:
        return None
    return c0 / (1.0 - alpha)


def calc_atr(bars: Sequence[BarRecord], period: int = 14) -> list[float | None]:
    """使用 Wilder 平滑计算 ATR(14)（与 cross_predictor._atr 完全一致）。"""
    n = len(bars)
    result: list[float | None] = [None] * n
    if n < period + 1:
        return result
    tr_list: list[float] = []
    for i, bar in enumerate(bars):
        hi = finite(bar.high, finite(bar.close))
        lo = finite(bar.low, finite(bar.close))
        if i == 0:
            tr = max(0.0, hi - lo)
        else:
            prev_close = finite(bars[i - 1].close)
            tr = max(0.0, hi - lo, abs(hi - prev_close), abs(lo - prev_close))
        tr_list.append(tr)
    atr_val = sum(tr_list[1 : period + 1]) / period
    result[period] = atr_val
    for i in range(period + 1, n):
        atr_val = (atr_val * (period - 1) + tr_list[i]) / period
        result[i] = atr_val
    return result


def calc_macd(
    closes: Sequence[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """计算 MACD(12, 26, 9) 的 DIF、DEA 与柱状图（DIF - DEA）。"""
    n = len(closes)
    difs_full: list[float | None] = [None] * n
    deas_full: list[float | None] = [None] * n
    hist_full: list[float | None] = [None] * n
    ema_fast = calc_ema(closes, fast)
    ema_slow = calc_ema(closes, slow)
    difs: list[float] = []
    dif_indices: list[int] = []
    for i in range(n):
        f_val, s_val = ema_fast[i], ema_slow[i]
        if f_val is not None and s_val is not None:
            dif = f_val - s_val
            difs.append(dif)
            dif_indices.append(i)
            difs_full[i] = dif
    if len(difs) < signal:
        return difs_full, deas_full, hist_full
    deas = calc_ema(difs, signal)
    for pos, orig_i in enumerate(dif_indices):
        dea_val = deas[pos]
        if dea_val is not None:
            deas_full[orig_i] = dea_val
            hist_full[orig_i] = difs[pos] - dea_val
    return difs_full, deas_full, hist_full


def calc_rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """使用 Wilder 平滑计算 RSI(14)（与 cross_predictor._rsi 完全一致）。"""
    n = len(closes)
    result: list[float | None] = [None] * n
    if n <= period:
        return result
    gain = 0.0
    loss = 0.0
    for i in range(1, n):
        delta = closes[i] - closes[i - 1]
        up = max(delta, 0.0)
        down = max(-delta, 0.0)
        if i <= period:
            gain += up / period
            loss += down / period
        else:
            gain = (gain * (period - 1) + up) / period
            loss = (loss * (period - 1) + down) / period
        if i >= period:
            if loss <= 1e-12:
                result[i] = 100.0 if gain > 1e-12 else 50.0
            else:
                rs = gain / loss
                result[i] = 100.0 - 100.0 / (1.0 + rs)
    return result


def calc_boll(
    closes: Sequence[float],
    period: int = 20,
    mult: float = 2.0,
) -> list[dict[str, float] | None]:
    """计算布林带 BOLL(20, 2)（与 mcp_server._boll 完全一致）。"""
    n = len(closes)
    mid_seq = calc_sma(closes, period)
    out: list[dict[str, float] | None] = [None] * n
    for i in range(period - 1, n):
        mid = mid_seq[i]
        if mid is None:
            continue
        window = closes[i - period + 1 : i + 1]
        std = math.sqrt(sum((x - mid) ** 2 for x in window) / period)
        out[i] = {
            'upper': mid + mult * std,
            'middle': mid,
            'lower': mid - mult * std,
            'bandwidth': (2.0 * mult * std / mid) if mid > 1e-9 else 0.0,
            'pct_b': ((closes[i] - (mid - mult * std)) / (2.0 * mult * std)) if std > 1e-9 else 0.5,
        }
    return out


def calc_intraday_vwap(bars: Sequence[BarRecord]) -> list[float | None]:
    """按美东交易日每日重置计算锚定日内 VWAP 序列。"""
    n = len(bars)
    out: list[float | None] = [None] * n
    cur_day: str | None = None
    cum_pv = 0.0
    cum_vol = 0.0
    for i, bar in enumerate(bars):
        day = datetime.fromtimestamp(bar.time, UTC).astimezone(NY_TZ).strftime('%Y-%m-%d')
        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_vol = 0.0
        typical = (bar.high + bar.low + bar.close) / 3.0
        vol = max(float(bar.volume), 1.0)
        cum_pv += typical * vol
        cum_vol += vol
        out[i] = cum_pv / cum_vol if cum_vol > 0 else bar.close
    return out


def calc_donchian(
    bars: Sequence[BarRecord],
    period: int = 20,
) -> tuple[list[float | None], list[float | None]]:
    """计算唐奇安通道上轨（过去 N 根不含当根最高）与下轨（过去 N 根不含当根最低）。"""
    n = len(bars)
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    if n <= period:
        return upper, lower
    for i in range(period, n):
        window = bars[i - period : i]
        upper[i] = max(b.high for b in window)
        lower[i] = min(b.low for b in window)
    return upper, lower


def calc_opening_range(
    bars: Sequence[BarRecord],
    opening_minutes: int = 30,
) -> list[dict[str, float | bool] | None]:
    """计算美东开盘前 opening_minutes 分钟的 ORB 箱体上下沿及当根是否已过开盘观察窗。"""
    n = len(bars)
    out: list[dict[str, float | bool] | None] = [None] * n
    cur_day: str | None = None
    or_high: float | None = None
    or_low: float | None = None
    cutoff_minute = 9 * 60 + 30 + opening_minutes
    for i, bar in enumerate(bars):
        dt = datetime.fromtimestamp(bar.time, UTC).astimezone(NY_TZ)
        day = dt.strftime('%Y-%m-%d')
        minute_of_day = dt.hour * 60 + dt.minute
        if day != cur_day:
            cur_day = day
            or_high = None
            or_low = None
        if 9 * 60 + 30 <= minute_of_day < cutoff_minute:
            or_high = bar.high if or_high is None else max(or_high, bar.high)
            or_low = bar.low if or_low is None else min(or_low, bar.low)
            out[i] = {
                'high': or_high,
                'low': or_low,
                'mid': (or_high + or_low) / 2.0,
                'ready': False,
            }
        elif minute_of_day >= cutoff_minute and or_high is not None and or_low is not None:
            out[i] = {
                'high': or_high,
                'low': or_low,
                'mid': (or_high + or_low) / 2.0,
                'ready': True,
            }
    return out


def evaluate_cross_snapshot(
    bars: Sequence[BarRecord],
    higher_bars: Sequence[BarRecord] | None = None,
    fast_period: int = 5,
    slow_period: int = 20,
    lookback_chop: int = 20,
    max_est_bars: int = 3,
) -> dict[str, Any]:
    """复刻主线 cross_predictor.predict_cross 核心输出，供策略 S2 无网络依赖调用。"""
    min_bars = max(30, slow_period + 4)
    if len(bars) < min_bars:
        return {
            'signal_type': 'NEUTRAL',
            'quality': 'LOW_TRAP',
            'confidence': 0,
            'warnings': [],
            'vol_ratio': 0.0,
        }

    closes = [b.close for b in bars]
    volumes = [float(b.volume) for b in bars]
    t = len(bars) - 1
    current_price = closes[t]
    ma_fast_seq = calc_sma(closes, fast_period)
    ma_slow_seq = calc_sma(closes, slow_period)
    atr_seq = calc_atr(bars, 14)
    vol_ma_seq = calc_sma(volumes, 20)
    hist_seq = calc_macd(closes, 12, 26, 9)[2]
    rsi_seq = calc_rsi(closes, 14)

    ma_fast_now = ma_fast_seq[t]
    ma_slow_now = ma_slow_seq[t]
    if ma_fast_now is None or ma_slow_now is None:
        return {
            'signal_type': 'NEUTRAL',
            'quality': 'LOW_TRAP',
            'confidence': 0,
            'warnings': [],
            'vol_ratio': 0.0,
        }

    gaps = [
        (ma_fast_seq[i] - ma_slow_seq[i]) if (ma_fast_seq[i] is not None and ma_slow_seq[i] is not None) else None
        for i in range(len(bars))
    ]
    gap_now = gaps[t]
    gap_prev1 = gaps[t - 1]
    gap_prev2 = gaps[t - 2]
    assert gap_now is not None and gap_prev1 is not None

    sum_fast_prev = sum(closes[t - fast_period + 2 : t + 1]) if fast_period > 1 else 0.0
    sum_slow_prev = sum(closes[t - slow_period + 2 : t + 1]) if slow_period > 1 else 0.0
    trigger_price = (fast_period * sum_slow_prev - slow_period * sum_fast_prev) / (slow_period - fast_period)
    atr_now = max(finite(atr_seq[t], 0.0), 1e-6)
    atr_distance = abs(trigger_price - current_price) / atr_now

    est_bars: float | None = None
    if abs(gap_now) < abs(gap_prev1):
        velocity = abs(gap_prev1) - abs(gap_now)
        if velocity > 1e-9:
            est_bars = abs(gap_now) / velocity

    lookback_start = max(1, t - lookback_chop + 1)
    cross_count = 0
    for i in range(lookback_start, t + 1):
        g_cur, g_pre = gaps[i], gaps[i - 1]
        if g_cur is None or g_pre is None:
            continue
        if (g_pre <= 0 < g_cur) or (g_pre >= 0 > g_cur):
            cross_count += 1

    slow_10 = ma_slow_seq[max(0, t - 10)]
    slow_change_pct = abs(ma_slow_now - slow_10) / max(slow_10, 1e-9) if slow_10 else 0.0

    signal_type = 'NEUTRAL'
    if cross_count >= 3 and slow_change_pct < 0.015:
        signal_type = 'CHOP_INVALID'
    elif gap_prev1 <= 0.0 < gap_now:
        signal_type = 'GOLDEN_CONFIRMED'
    elif gap_prev1 >= 0.0 > gap_now:
        signal_type = 'DEATH_CONFIRMED'
    elif (est_bars is not None and est_bars <= max_est_bars) or atr_distance <= 1.5:
        if gap_now < 0.0:
            signal_type = 'PRE_GOLDEN_CROSS'
        elif gap_now > 0.0:
            signal_type = 'PRE_DEATH_CROSS'

    vol_ma_now = finite(vol_ma_seq[t], 0.0)
    vol_ratio = (volumes[t] / vol_ma_now) if vol_ma_now > 1e-9 else 0.0
    if signal_type in ('CHOP_INVALID', 'NEUTRAL'):
        return {
            'signal_type': signal_type,
            'quality': 'LOW_TRAP' if signal_type == 'CHOP_INVALID' else 'MEDIUM',
            'confidence': 15 if signal_type == 'CHOP_INVALID' else 50,
            'warnings': ['CHOP_MARKET'] if signal_type == 'CHOP_INVALID' else [],
            'vol_ratio': vol_ratio,
            'trigger_price': trigger_price,
        }

    bullish = signal_type in ('PRE_GOLDEN_CROSS', 'GOLDEN_CONFIRMED')
    deduction_slow = closes[t - slow_period + 1]
    slow_prev3 = ma_slow_seq[t - 3] or ma_slow_now
    slow_slope = (ma_slow_now - slow_prev3) / (3.0 * max(slow_prev3, 1e-9))

    score = 0
    warnings: list[str] = []
    slope_ok = slow_slope >= -0.001 if bullish else slow_slope <= 0.001
    deduct_ok = current_price >= deduction_slow if bullish else current_price <= deduction_slow
    trap_risk = slow_slope < -0.003 if bullish else slow_slope > 0.003
    if trap_risk:
        warnings.append('TRAP_RISK')
    elif slope_ok and deduct_ok:
        score += 30
    elif slope_ok or deduct_ok:
        score += 15

    if (current_price > ma_slow_now) if bullish else (current_price < ma_slow_now):
        score += 20
    if gap_prev2 is not None and abs(gap_now) < abs(gap_prev1) < abs(gap_prev2):
        score += 10
    if atr_distance <= 1.0:
        score += 10
    elif atr_distance <= 2.0:
        score += 5
    if vol_ratio >= 1.2:
        score += 10

    hist_now, hist_prev = hist_seq[t], hist_seq[t - 1]
    if hist_now is not None and hist_prev is not None:
        if (bullish and hist_now > hist_prev) or (not bullish and hist_now < hist_prev):
            score += 5
    rsi_now = rsi_seq[t]
    if rsi_now is not None:
        if bullish:
            if rsi_now < 70.0:
                score += 5
            if rsi_now >= 72.0:
                warnings.append('OVERBOUGHT_WARNING')
        else:
            if rsi_now > 30.0:
                score += 5
            if rsi_now <= 28.0:
                warnings.append('OVERSOLD_WARNING')

    if higher_bars and len(higher_bars) >= slow_period + 3:
        h_closes = [b.close for b in higher_bars]
        hf = calc_sma(h_closes, fast_period)[-1]
        hs = calc_sma(h_closes, slow_period)[-1]
        hs3 = calc_sma(h_closes, slow_period)[-4]
        if hf is not None and hs is not None and hs3 is not None and hs3 > 0:
            htf_slope = (hs - hs3) / (3.0 * hs3)
            if bullish and hf > hs and htf_slope >= -0.001:
                score += 10
            elif bullish and hf < hs and htf_slope < -0.002:
                warnings.append('COUNTER_TREND_WARNING')

    confidence = max(0, min(100, score))
    quality = 'LOW_TRAP' if ('TRAP_RISK' in warnings or confidence < 45) else ('HIGH' if confidence >= 75 else 'MEDIUM')
    return {
        'signal_type': signal_type,
        'quality': quality,
        'confidence': confidence,
        'warnings': warnings,
        'vol_ratio': vol_ratio,
        'trigger_price': trigger_price,
    }
