"""轻量、可解释、确定性的均线金叉 / 死叉预测引擎（纯函数，无网络与数据库依赖）。"""

from __future__ import annotations

import math
from typing import Sequence

from .schemas import (
    Candle,
    CrossPredictionResult,
    CrossPredictorConfig,
    Interval,
    SignalQuality,
    SignalType,
)


def _finite(value: float | int | None, fallback: float = 0.0) -> float:
    """将可能为 None / NaN / Inf 的数值安全规整为有限浮点数。"""
    if value is None:
        return fallback
    val = float(value)
    return val if math.isfinite(val) else fallback


def _sma(values: Sequence[float], period: int) -> list[float | None]:
    """计算简单移动平均线，未满窗口位置返回 None。"""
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


def _ema(values: Sequence[float], period: int) -> list[float | None]:
    """计算指数移动平均线，与序列等长对齐。"""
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


def _atr(candles: Sequence[Candle], period: int = 14) -> list[float | None]:
    """使用 Wilder 平滑计算 ATR(14)。"""
    n = len(candles)
    result: list[float | None] = [None] * n
    if n < period + 1:
        return result
    tr_list: list[float] = []
    for i, bar in enumerate(candles):
        hi = _finite(bar.high, _finite(bar.close))
        lo = _finite(bar.low, _finite(bar.close))
        if i == 0:
            tr = max(0.0, hi - lo)
        else:
            prev_close = _finite(candles[i - 1].close)
            tr = max(0.0, hi - lo, abs(hi - prev_close), abs(lo - prev_close))
        tr_list.append(tr)
    atr_val = sum(tr_list[1 : period + 1]) / period
    result[period] = atr_val
    for i in range(period + 1, n):
        atr_val = (atr_val * (period - 1) + tr_list[i]) / period
        result[i] = atr_val
    return result


def _macd_hist(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> list[float | None]:
    """计算 MACD(12, 26, 9) 柱状图序列（DIF - DEA）。"""
    n = len(closes)
    result: list[float | None] = [None] * n
    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)
    difs: list[float] = []
    dif_indices: list[int] = []
    for i in range(n):
        f_val, s_val = ema_fast[i], ema_slow[i]
        if f_val is not None and s_val is not None:
            difs.append(f_val - s_val)
            dif_indices.append(i)
    if len(difs) < signal:
        return result
    deas = _ema(difs, signal)
    for idx_pos, orig_i in enumerate(dif_indices):
        dea_val = deas[idx_pos]
        if dea_val is not None:
            result[orig_i] = difs[idx_pos] - dea_val
    return result


def _rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """使用 Wilder 平滑计算 RSI(14)。"""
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


def _sanitize_candles(candles: Sequence[Candle]) -> list[Candle]:
    """过滤无效价格点并规整缺失成交量，确保计算输入稳定。"""
    cleaned: list[Candle] = []
    for bar in candles:
        close = _finite(bar.close, -1.0)
        if close <= 0:
            continue
        cleaned.append(
            Candle(
                time=bar.time,
                open=_finite(bar.open, close),
                high=_finite(bar.high, close),
                low=_finite(bar.low, close),
                close=close,
                volume=max(0, int(_finite(bar.volume, 0.0))),
            )
        )
    return cleaned


def _evaluate_higher_tf(
    higher_candles: Sequence[Candle],
    fast_period: int,
    slow_period: int,
    bullish: bool,
) -> tuple[int, list[str], list[str]]:
    """评估高周期趋势共振：同向多头/空头加 10 分，强逆势触发 COUNTER_TREND_WARNING。"""
    cleaned = _sanitize_candles(higher_candles)
    if len(cleaned) < slow_period + 3:
        return 0, [], []
    closes = [c.close for c in cleaned]
    ma_fast = _sma(closes, fast_period)
    ma_slow = _sma(closes, slow_period)
    f_now, s_now, s_prev3 = ma_fast[-1], ma_slow[-1], ma_slow[-4]
    if f_now is None or s_now is None or s_prev3 is None or s_prev3 <= 0:
        return 0, [], []
    htf_slope = (s_now - s_prev3) / (3.0 * s_prev3)
    if bullish:
        if f_now > s_now and htf_slope >= -0.001:
            return 10, [], ['大周期均线呈多头同向共振 (+10分)']
        if f_now < s_now and htf_slope < -0.002:
            return 0, ['COUNTER_TREND_WARNING'], ['大周期慢线仍陡峭向下，属逆大趋势反弹']
    else:
        if f_now < s_now and htf_slope <= 0.001:
            return 10, [], ['大周期均线呈空头同向共振 (+10分)']
        if f_now > s_now and htf_slope > 0.002:
            return 0, ['COUNTER_TREND_WARNING'], ['大周期慢线仍陡峭向上，属逆大趋势回踩']
    return 0, [], []


def predict_cross(
    symbol: str,
    interval: Interval,
    candles: Sequence[Candle],
    config: CrossPredictorConfig | None = None,
    higher_tf_candles: Sequence[Candle] | None = None,
) -> CrossPredictionResult:
    """计算单只标的的均线临界交叉价、收敛步数、信号分类与真假过滤置信度。"""
    cfg = config or CrossPredictorConfig()
    s_period = cfg.fast_period
    l_period = cfg.slow_period
    cleaned = _sanitize_candles(candles)
    min_bars = max(30, l_period + 4)

    if len(cleaned) < min_bars:
        last_price = cleaned[-1].close if cleaned else 0.0
        return CrossPredictionResult(
            symbol=symbol,
            interval=interval,
            signal_type='NEUTRAL',
            quality='LOW_TRAP',
            confidence=0,
            current_price=round(last_price, 4),
            reasons=[f'K线数量不足（当前 {len(cleaned)} 根，至少需要 {min_bars} 根）'],
        )

    closes = [c.close for c in cleaned]
    volumes = [float(c.volume or 0) for c in cleaned]
    t = len(cleaned) - 1
    current_price = closes[t]

    ma_fast_seq = _sma(closes, s_period)
    ma_slow_seq = _sma(closes, l_period)
    atr_seq = _atr(cleaned, 14)
    vol_ma_seq = _sma(volumes, 20)
    hist_seq = _macd_hist(closes, 12, 26, 9)
    rsi_seq = _rsi(closes, 14)

    ma_fast_now = ma_fast_seq[t]
    ma_slow_now = ma_slow_seq[t]
    if ma_fast_now is None or ma_slow_now is None:
        return CrossPredictionResult(
            symbol=symbol,
            interval=interval,
            signal_type='NEUTRAL',
            quality='LOW_TRAP',
            confidence=0,
            current_price=round(current_price, 4),
            reasons=['均线序列未就绪'],
        )

    # 1. 差值序列 gap[i] = MA_fast[i] - MA_slow[i]
    gaps: list[float | None] = [
        (ma_fast_seq[i] - ma_slow_seq[i]) if (ma_fast_seq[i] is not None and ma_slow_seq[i] is not None) else None
        for i in range(len(cleaned))
    ]
    gap_now = gaps[t]
    gap_prev1 = gaps[t - 1]
    gap_prev2 = gaps[t - 2]
    assert gap_now is not None and gap_prev1 is not None

    # 2. 下一根 K 线精确临界交叉价（Closed-Form Trigger Price）
    # 令 (P + sum_fast_prev) / S == (P + sum_slow_prev) / L
    sum_fast_prev = sum(closes[t - s_period + 2 : t + 1]) if s_period > 1 else 0.0
    sum_slow_prev = sum(closes[t - l_period + 2 : t + 1]) if l_period > 1 else 0.0
    trigger_price = (s_period * sum_slow_prev - l_period * sum_fast_prev) / (l_period - s_period)
    distance_pct = (trigger_price - current_price) / current_price if current_price > 0 else 0.0
    atr_now = max(_finite(atr_seq[t], 0.0), 1e-6)
    atr_distance = abs(trigger_price - current_price) / atr_now

    # 3. 收敛速率与预计交叉步数
    est_bars: float | None = None
    if abs(gap_now) < abs(gap_prev1):
        velocity = abs(gap_prev1) - abs(gap_now)
        if velocity > 1e-9:
            est_bars = abs(gap_now) / velocity

    # 4. 震荡绞肉机统计与状态分类
    lookback_start = max(1, t - cfg.lookback_chop + 1)
    cross_count = 0
    for i in range(lookback_start, t + 1):
        g_cur, g_pre = gaps[i], gaps[i - 1]
        if g_cur is None or g_pre is None:
            continue
        if (g_pre <= 0 < g_cur) or (g_pre >= 0 > g_cur):
            cross_count += 1

    slow_10 = ma_slow_seq[max(0, t - 10)]
    slow_change_pct = abs(ma_slow_now - slow_10) / max(slow_10, 1e-9) if slow_10 else 0.0

    signal_type: SignalType = 'NEUTRAL'
    if cross_count >= 3 and slow_change_pct < 0.015:
        signal_type = 'CHOP_INVALID'
    elif gap_prev1 <= 0.0 < gap_now:
        signal_type = 'GOLDEN_CONFIRMED'
    elif gap_prev1 >= 0.0 > gap_now:
        signal_type = 'DEATH_CONFIRMED'
    elif (est_bars is not None and est_bars <= cfg.max_est_bars) or atr_distance <= 1.5:
        if gap_now < 0.0:
            signal_type = 'PRE_GOLDEN_CROSS'
        elif gap_now > 0.0:
            signal_type = 'PRE_DEATH_CROSS'

    # 慢线扣抵价与斜率
    deduction_slow = closes[t - l_period + 1]
    slow_prev3 = ma_slow_seq[t - 3] or ma_slow_now
    slow_slope = (ma_slow_now - slow_prev3) / (3.0 * max(slow_prev3, 1e-9))

    vol_ma_now = _finite(vol_ma_seq[t], 0.0)
    vol_ratio = (volumes[t] / vol_ma_now) if vol_ma_now > 1e-9 else 0.0

    warnings: list[str] = []
    reasons: list[str] = []
    score = 0

    if signal_type == 'CHOP_INVALID':
        warnings.append('CHOP_MARKET')
        reasons.append(f'近 {cfg.lookback_chop} 根内均线反复交叉 {cross_count} 次且慢线波动仅 {slow_change_pct * 100:.2f}%，判定为震荡绞肉机')
        return CrossPredictionResult(
            symbol=symbol,
            interval=interval,
            signal_type=signal_type,
            quality='LOW_TRAP',
            confidence=15,
            current_price=round(current_price, 4),
            ma_fast=round(ma_fast_now, 4),
            ma_slow=round(ma_slow_now, 4),
            trigger_price=round(trigger_price, 4),
            distance_pct=round(distance_pct, 6),
            est_bars=round(est_bars, 2) if est_bars is not None else None,
            deduction_slow=round(deduction_slow, 4),
            vol_ratio=round(vol_ratio, 2),
            warnings=warnings,
            reasons=reasons,
        )

    if signal_type == 'NEUTRAL':
        reasons.append(
            f'当前 MA{s_period} 与 MA{l_period} 尚未进入临近交叉区间（距临界价 {trigger_price:.2f} 约 {distance_pct * 100:+.2f}%）'
        )
        return CrossPredictionResult(
            symbol=symbol,
            interval=interval,
            signal_type='NEUTRAL',
            quality='MEDIUM',
            confidence=50,
            current_price=round(current_price, 4),
            ma_fast=round(ma_fast_now, 4),
            ma_slow=round(ma_slow_now, 4),
            trigger_price=round(trigger_price, 4),
            distance_pct=round(distance_pct, 6),
            est_bars=round(est_bars, 2) if est_bars is not None else None,
            deduction_slow=round(deduction_slow, 4),
            vol_ratio=round(vol_ratio, 2),
            warnings=warnings,
            reasons=reasons,
        )

    # 5. 真假信号过滤与置信度评分（金叉 / 死叉对称）
    bullish = signal_type in ('PRE_GOLDEN_CROSS', 'GOLDEN_CONFIRMED')
    cross_name = '金叉' if bullish else '死叉'

    if signal_type in ('PRE_GOLDEN_CROSS', 'PRE_DEATH_CROSS'):
        cmp_word = '高于' if bullish else '低于'
        reasons.append(f'下一根 K 线收盘{cmp_word} {trigger_price:.2f} ({distance_pct * 100:+.2f}%) 将触发 MA{s_period}/MA{l_period} {cross_name}')
    else:
        reasons.append(f'MA{s_period} 已正式上穿 MA{l_period}，形成{cross_name}' if bullish else f'MA{s_period} 已正式下穿 MA{l_period}，形成{cross_name}')

    # 维度 1：慢线斜率与扣抵价（30 分）
    slope_ok = slow_slope >= -0.001 if bullish else slow_slope <= 0.001
    deduct_ok = current_price >= deduction_slow if bullish else current_price <= deduction_slow
    trap_risk = slow_slope < -0.003 if bullish else slow_slope > 0.003
    if trap_risk:
        warnings.append('TRAP_RISK')
        reasons.append(f'慢线 MA{l_period} 仍明显{"向下压制" if bullish else "向上支撑"}，存在假{cross_name}陷阱风险')
    elif slope_ok and deduct_ok:
        score += 30
        reasons.append(f'慢线 MA{l_period} 已走平拐头且现价{"高于" if bullish else "低于"}扣抵价 {deduction_slow:.2f} (+30分)')
    elif slope_ok or deduct_ok:
        score += 15
        reasons.append(f'慢线斜率或扣抵价满足其一（扣抵价 {deduction_slow:.2f}）(+15分)')

    # 维度 2：实时 K 线先行占位（20 分）
    price_lead = current_price > ma_slow_now if bullish else current_price < ma_slow_now
    if price_lead:
        score += 20
        reasons.append(f'实时 K 线已率先{"站上" if bullish else "跌破"} MA{l_period} ({ma_slow_now:.2f}) (+20分)')

    # 维度 3：收敛动量与距离（20 分）
    if gap_prev2 is not None and abs(gap_now) < abs(gap_prev1) < abs(gap_prev2):
        score += 10
        reasons.append('双均线连续 2 根加速收敛 (+10分)')
    if atr_distance <= 1.0:
        score += 10
        reasons.append(f'临界价位于 1.0x ATR 波动范围内 ({atr_distance:.2f}x ATR) (+10分)')
    elif atr_distance <= 2.0:
        score += 5
        reasons.append(f'临界价位于 2.0x ATR 波动范围内 ({atr_distance:.2f}x ATR) (+5分)')

    # 维度 4：成交量与副图共振（20 分）
    if vol_ratio >= 1.2:
        score += 10
        reasons.append(f'成交量放大至 {vol_ratio:.2f}x 均量 (+10分)')
    hist_now, hist_prev = hist_seq[t], hist_seq[t - 1]
    if hist_now is not None and hist_prev is not None:
        if (bullish and hist_now > hist_prev) or (not bullish and hist_now < hist_prev):
            score += 5
            reasons.append('MACD 柱状图动能同向转强 (+5分)')
    rsi_now = rsi_seq[t]
    if rsi_now is not None:
        if bullish:
            if rsi_now < 70.0:
                score += 5
            if rsi_now >= 72.0:
                warnings.append('OVERBOUGHT_WARNING')
                reasons.append(f'RSI(14) 达 {rsi_now:.1f}，短线存在超买追高风险')
        else:
            if rsi_now > 30.0:
                score += 5
            if rsi_now <= 28.0:
                warnings.append('OVERSOLD_WARNING')
                reasons.append(f'RSI(14) 低至 {rsi_now:.1f}，短线存在超卖反弹风险')

    # 维度 5：多周期共振（可选 +10 分，总分截断 0~100）
    if higher_tf_candles:
        htf_score, htf_warnings, htf_reasons = _evaluate_higher_tf(higher_tf_candles, s_period, l_period, bullish)
        score += htf_score
        warnings.extend(htf_warnings)
        reasons.extend(htf_reasons)

    confidence = max(0, min(100, score))
    quality: SignalQuality = (
        'LOW_TRAP' if ('TRAP_RISK' in warnings or confidence < 45)
        else 'HIGH' if confidence >= 75
        else 'MEDIUM'
    )

    return CrossPredictionResult(
        symbol=symbol,
        interval=interval,
        signal_type=signal_type,
        quality=quality,
        confidence=confidence,
        current_price=round(current_price, 4),
        ma_fast=round(ma_fast_now, 4),
        ma_slow=round(ma_slow_now, 4),
        trigger_price=round(trigger_price, 4),
        distance_pct=round(distance_pct, 6),
        est_bars=round(est_bars, 2) if est_bars is not None else None,
        deduction_slow=round(deduction_slow, 4),
        vol_ratio=round(vol_ratio, 2),
        warnings=warnings,
        reasons=reasons,
    )
