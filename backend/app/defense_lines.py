"""知行双线（方案 A：双层 EMA 白线 + 四均线黄线）计算与防线突破边界预测引擎。

纯函数实现，无网络与数据库依赖，确保 GUI 画线、临界边界预测与 Ras 通知触发口径完全一致。
"""

from __future__ import annotations

from datetime import UTC, datetime
import math
from typing import Sequence

from .cross_predictor import _ema, _finite, _sma
from .schemas import (
    Candle,
    DefenseLineEvaluation,
    DefenseStatus,
    Interval,
    Source,
)

WHITE_EMA_PERIOD = 10
YELLOW_SMA_PERIODS: tuple[int, int, int, int] = (14, 28, 57, 114)
MIN_BARS_REQUIRED = max(YELLOW_SMA_PERIODS)


def calc_double_ema(closes: Sequence[float], period: int = WHITE_EMA_PERIOD) -> tuple[list[float | None], list[float | None]]:
    """计算一阶 EMA 与二阶平滑 EMA（白线 = EMA(EMA(C, 10), 10)），与输入等长对齐。"""
    n = len(closes)
    ema1 = _ema(closes, period)
    ema2: list[float | None] = [None] * n
    valid_ema1 = [v for v in ema1 if v is not None]
    if len(valid_ema1) < period:
        return ema1, ema2
    nested = _ema(valid_ema1, period)
    offset = period - 1
    for i, val in enumerate(nested):
        if val is not None and offset + i < n:
            ema2[offset + i] = val
    return ema1, ema2


def calc_yellow_line(closes: Sequence[float], periods: Sequence[int] = YELLOW_SMA_PERIODS) -> list[float | None]:
    """计算四周期均线合成多空线（黄线 = (MA14 + MA28 + MA57 + MA114) / 4）。"""
    n = len(closes)
    result: list[float | None] = [None] * n
    if not periods or n < max(periods):
        return result
    smas = [_sma(closes, p) for p in periods]
    count = float(len(periods))
    for i in range(n):
        vals = [series[i] for series in smas]
        if all(v is not None for v in vals):
            result[i] = sum(v for v in vals if v is not None) / count
    return result


def solve_white_break_price(prev_ema1: float, prev_ema2: float, period: int = WHITE_EMA_PERIOD) -> float:
    """闭式求解下一根收盘价 x 刚好等于新白线 E2'(x) 的临界价格。

    E1'(x) = (1 - k) * E1 + k * x
    E2'(x) = (1 - k) * E2 + k * E1'(x) = (1 - k) * E2 + k * (1 - k) * E1 + k^2 * x
    令 x = E2'(x) => (1 - k^2) * x = (1 - k) * (E2 + k * E1)
    因 1 - k^2 = (1 - k)(1 + k)，约去 (1 - k) 得 x = (E2 + k * E1) / (1 + k)。
    """
    k = 2.0 / (period + 1.0)
    return (prev_ema2 + k * prev_ema1) / (1.0 + k)


def solve_yellow_break_price(prev_closes: Sequence[float], periods: Sequence[int] = YELLOW_SMA_PERIODS) -> float | None:
    """闭式求解下一根收盘价 x 刚好等于新黄线 Y'(x) 的临界价格。

    Y'(x) = (1/m) * sum((S_p + x) / p) = C0 + alpha * x
    其中 S_p 为周期 p 最近 p - 1 根历史收盘价之和，alpha = (1/m) * sum(1 / p)。
    令 x = Y'(x) => x = C0 / (1 - alpha)。
    """
    if not periods or len(prev_closes) < max(periods) - 1:
        return None
    m = float(len(periods))
    c0 = 0.0
    alpha = 0.0
    for p in periods:
        tail_sum = sum(prev_closes[-(p - 1):]) if p > 1 else 0.0
        c0 += (tail_sum / p) / m
        alpha += (1.0 / p) / m
    if alpha >= 1.0 - 1e-12:
        return None
    return c0 / (1.0 - alpha)


def _round4(value: float | None) -> float | None:
    return round(value, 4) if value is not None and math.isfinite(value) else None


def evaluate_defense_lines(
    symbol: str,
    interval: Interval,
    candles: Sequence[Candle],
    *,
    live_price: float | None = None,
    source: Source = 'mock',
    warn_threshold_pct: float = 1.5,
    now: datetime | None = None,
) -> DefenseLineEvaluation:
    """评估标的知行双线位置、临界跌破边界与防线状态。

    当传入 live_price 时，将其视作最新一根 K 线的实时收盘价进行评估（保留完整历史用于反推临界边界）。
    """
    stamp = now or datetime.now(UTC)
    closes = [
        _finite(bar.close, -1.0)
        for bar in candles
        if _finite(bar.close, -1.0) > 0
    ]
    if not closes:
        return DefenseLineEvaluation(
            symbol=symbol,
            interval=interval,
            source=source,
            status='INSUFFICIENT_DATA',
            current_price=_finite(live_price, 0.0),
            bar_count=0,
            reasons=['缺少有效 K 线数据，暂无法计算知行双线。'],
            updated_at=stamp,
        )

    effective_closes = list(closes)
    if live_price is not None and math.isfinite(live_price) and live_price > 0:
        effective_closes[-1] = float(live_price)
    current_price = effective_closes[-1]

    if len(effective_closes) < MIN_BARS_REQUIRED:
        ema1, ema2 = calc_double_ema(effective_closes)
        white_val = ema2[-1]
        return DefenseLineEvaluation(
            symbol=symbol,
            interval=interval,
            source=source,
            status='INSUFFICIENT_DATA',
            current_price=round(current_price, 4),
            white_line=_round4(white_val),
            yellow_line=None,
            bar_count=len(effective_closes),
            reasons=[f'历史 K 线仅 {len(effective_closes)} 根，黄线需要至少 {MIN_BARS_REQUIRED} 根才可完整评估。'],
            updated_at=stamp,
        )

    ema1, ema2 = calc_double_ema(effective_closes)
    yellow_series = calc_yellow_line(effective_closes)
    white_val = ema2[-1]
    yellow_val = yellow_series[-1]
    if white_val is None or yellow_val is None:
        return DefenseLineEvaluation(
            symbol=symbol,
            interval=interval,
            source=source,
            status='INSUFFICIENT_DATA',
            current_price=round(current_price, 4),
            white_line=_round4(white_val),
            yellow_line=_round4(yellow_val),
            bar_count=len(effective_closes),
            reasons=['双线尚未初始化完成。'],
            updated_at=stamp,
        )

    # 使用上一根已完成 K 线的状态闭式求解“当前 K 线收盘价跌到多少会刚好触及防线”。
    prev_closes = effective_closes[:-1]
    prev_ema1 = ema1[-2]
    prev_ema2 = ema2[-2]
    white_break = (
        solve_white_break_price(prev_ema1, prev_ema2)
        if prev_ema1 is not None and prev_ema2 is not None
        else white_val
    )
    yellow_break = solve_yellow_break_price(prev_closes)
    if yellow_break is None:
        yellow_break = yellow_val

    dist_white_pct = (current_price - white_break) / current_price * 100.0
    dist_yellow_pct = (current_price - yellow_break) / current_price * 100.0
    reasons: list[str] = []
    status: DefenseStatus

    if white_val < yellow_val:
        status = 'BEARISH_STRUCTURE'
        reasons.append(f'白线（{white_val:.2f}）位于黄线（{yellow_val:.2f}）下方，当前处于空头结构，双线不再作为上升支撑防线。')
    elif current_price < yellow_break:
        status = 'BROKEN_YELLOW'
        reasons.append(f'当前价 {current_price:.2f} 已跌破黄线临界边界 {yellow_break:.2f}（偏离 {dist_yellow_pct:+.2f}%），中期成本防线失守，趋势真正走弱。')
    elif current_price < white_break:
        if dist_yellow_pct <= warn_threshold_pct:
            status = 'PRE_BREAK_YELLOW'
            reasons.append(f'已跌破白线（{white_break:.2f}），且距最后一道黄线防线（{yellow_break:.2f}）仅余 {dist_yellow_pct:.2f}%（≤ 预警阈值 {warn_threshold_pct:g}%），需高度警惕。')
        else:
            status = 'BROKEN_WHITE'
            reasons.append(f'当前价 {current_price:.2f} 已跌破第一道白线防线（{white_break:.2f}），仍在黄线（{yellow_break:.2f}）上方，进入警戒区间。')
    elif dist_white_pct <= warn_threshold_pct:
        status = 'PRE_BREAK_WHITE'
        reasons.append(f'当前价 {current_price:.2f} 仍在白线上方，但距白线临界边界（{white_break:.2f}）仅余 {dist_white_pct:.2f}%（≤ 预警阈值 {warn_threshold_pct:g}%），即将触及第一道防线。')
    else:
        status = 'ABOVE_BOTH'
        reasons.append(f'当前价 {current_price:.2f} 稳居双线上方（距白线边界 +{dist_white_pct:.2f}%，距黄线边界 +{dist_yellow_pct:.2f}%），防线完好。')

    return DefenseLineEvaluation(
        symbol=symbol,
        interval=interval,
        source=source,
        status=status,
        current_price=round(current_price, 4),
        white_line=_round4(white_val),
        yellow_line=_round4(yellow_val),
        white_break_price=_round4(white_break),
        yellow_break_price=_round4(yellow_break),
        dist_to_white_pct=round(dist_white_pct, 2),
        dist_to_yellow_pct=round(dist_yellow_pct, 2),
        bar_count=len(effective_closes),
        reasons=reasons,
        updated_at=stamp,
    )
