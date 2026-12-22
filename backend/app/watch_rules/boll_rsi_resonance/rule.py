"""布林带+RSI 震荡共振与三模式追踪出场规则（方案 B：前一日日线知行多头 + QQQ>MA50 + 1h BOLL+RSI + 三参数 3%/6%/70%）。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...cross_predictor import _rsi, _sma
from ...defense_lines import calc_double_ema, calc_yellow_line
from ...schemas import Candle, Interval, Source
from ..base import (
    DURATION,
    WatchRuleConfig,
    WatchRuleDefinition,
    WatchRuleFieldSpec,
    WatchRuleHit,
    closed_time,
    market_day,
    with_params,
)

Side = Literal['long', 'short']
ExitMode = Literal['fixed', 'trailing_1p', 'trailing_3p']

DISCLAIMER = '仅观察参考，不构成自动下单或投资建议；参考入场价、止损与追踪离场线均为收盘/极值模拟价，非实际成交价。'


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    interval: Literal['15m', '1h', '1d'] = '1h'
    direction: Literal['both', 'long_only', 'short_only'] = 'long_only'
    boll_period: int = Field(default=20, ge=10, le=60)
    boll_std: float = Field(default=2.0, ge=1.0, le=3.5)
    rsi_period: int = Field(default=14, ge=6, le=28)
    rsi_low: float = Field(default=40.0, ge=20.0, le=49.0)
    rsi_high: float = Field(default=60.0, ge=51.0, le=80.0)
    sync_window: int = Field(default=1, ge=1, le=3)
    require_daily_trend: bool = True
    require_qqq_bull: bool = True
    exit_mode: ExitMode = 'trailing_3p'
    stop_pct: float = Field(default=3.0, ge=0.3, le=15.0)
    target_pct: float = Field(default=6.0, ge=0.5, le=30.0)
    trail_pct: float = Field(default=1.5, ge=0.2, le=15.0)
    retain_profit_pct: float = Field(default=70.0, ge=30.0, le=95.0)
    emit_exit_signals: bool = True
    track_lookback_bars: int = Field(default=30, ge=5, le=80)
    max_bar_age_bars: int = Field(default=4, ge=1, le=12)
    # 以下 3 项正向吸收开关默认全部关闭，确保既有行为 100% 向后兼容
    exclude_new_low_bar: bool = False
    new_low_lookback: int = Field(default=20, ge=5, le=60)
    confirm_break_prev_high: bool = False
    macd_pos_bear_cross_cooldown_days: int = Field(default=0, ge=0, le=20)


@dataclass(slots=True)
class _TrackedPosition:
    side: Side
    entry_idx: int
    entry_time: int
    entry_price: float
    peak: float
    trough: float
    activated: bool
    hard_stop: float
    target_line: float
    active_exit_line: float


@dataclass(frozen=True, slots=True)
class _DailyTrendPoint:
    day: date
    close: float
    white: float
    yellow: float
    is_bull: bool


@dataclass(frozen=True, slots=True)
class _QqqTrendPoint:
    day: date
    close: float
    ma50: float
    is_bull: bool


def _is_finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


def _calc_boll(closes: list[float], period: int, mult: float) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """计算布林带（总体标准差口径，与 custom_condition/rule.py 保持一致）。"""
    n = len(closes)
    mid = _sma(closes, period)
    upper: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    for i in range(period - 1, n):
        m = mid[i]
        if m is None:
            continue
        window = closes[i - period + 1 : i + 1]
        variance = sum((x - m) ** 2 for x in window) / float(period)
        std = math.sqrt(variance)
        upper[i] = m + mult * std
        lower[i] = m - mult * std
    return mid, upper, lower


def _build_daily_trend_index(daily_bars: list[Candle]) -> list[_DailyTrendPoint]:
    """预计算个股日线知行多头索引（白线 >= 黄线 且 收盘 >= 黄线）。"""
    if not daily_bars:
        return []
    closes = [b.close for b in daily_bars]
    _, white_seq = calc_double_ema(closes)
    yellow_seq = calc_yellow_line(closes)
    points: list[_DailyTrendPoint] = []
    for bar, w, y in zip(daily_bars, white_seq, yellow_seq):
        if _is_finite(w) and _is_finite(y) and w is not None and y is not None:
            points.append(_DailyTrendPoint(
                day=market_day(bar.time, '1d'),
                close=bar.close,
                white=w,
                yellow=y,
                is_bull=(w >= y and bar.close >= y),
            ))
    points.sort(key=lambda pt: pt.day)
    return points


def _build_qqq_ma50_index(qqq_bars: list[Candle]) -> list[_QqqTrendPoint]:
    """预计算 QQQ 日线 MA50 趋势索引（收盘 > MA50）。"""
    if not qqq_bars:
        return []
    closes = [b.close for b in qqq_bars]
    ma50_seq = _sma(closes, 50)
    points: list[_QqqTrendPoint] = []
    for bar, ma in zip(qqq_bars, ma50_seq):
        if _is_finite(ma) and ma is not None:
            points.append(_QqqTrendPoint(
                day=market_day(bar.time, '1d'),
                close=bar.close,
                ma50=ma,
                is_bull=(bar.close > ma),
            ))
    points.sort(key=lambda pt: pt.day)
    return points


def _lookup_prior(points: list[_DailyTrendPoint] | list[_QqqTrendPoint], target_day: date, inclusive: bool):
    """按交易日严格因果查询最近已收盘日线（非日线周期 inclusive=False，杜绝盘中前视）。"""
    chosen = None
    for pt in points:
        if (pt.day <= target_day) if inclusive else (pt.day < target_day):
            chosen = pt
        else:
            break
    return chosen


def _calc_ema(values: list[float], period: int) -> list[float | None]:
    """计算标准 EMA（首值用前 period 根算术均值初始化）。"""
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = sum(values[:period]) / float(period)
    out[period - 1] = seed
    k = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(values)):
        cur = values[i] * k + prev * (1.0 - k)
        out[i] = cur
        prev = cur
    return out


def _build_macd_pos_bear_cross_days(daily_bars: list[Candle]) -> tuple[list[date], list[date], bool]:
    """预计算已闭合日线 MACD(12,26,9) 零轴上方死叉（DIF>0）交易日列表。

    返回：(可用日线交易日列表, 触发零轴上方死叉的交易日列表, 是否预热充足>=35根)。
    """
    if len(daily_bars) < 35:
        return [market_day(b.time, '1d') for b in daily_bars], [], False
    sorted_bars = sorted(daily_bars, key=lambda b: b.time)
    closes = [b.close for b in sorted_bars]
    ema12 = _calc_ema(closes, 12)
    ema26 = _calc_ema(closes, 26)
    dif: list[float | None] = [
        (f - s) if (f is not None and s is not None) else None
        for f, s in zip(ema12, ema26)
    ]
    valid_start = next((idx for idx, v in enumerate(dif) if v is not None), None)
    if valid_start is None:
        return [market_day(b.time, '1d') for b in sorted_bars], [], False
    dif_tail = [float(v) for v in dif[valid_start:]]
    dea_tail = _calc_ema(dif_tail, 9)
    dea: list[float | None] = [None] * valid_start + dea_tail

    all_days = [market_day(b.time, '1d') for b in sorted_bars]
    cross_days: list[date] = []
    for i in range(1, len(sorted_bars)):
        d_prev, d_now = dif[i - 1], dif[i]
        e_prev, e_now = dea[i - 1], dea[i]
        if None in (d_prev, d_now, e_prev, e_now):
            continue
        assert d_prev is not None and d_now is not None and e_prev is not None and e_now is not None
        # 仅取 DIF > 0 的零轴上方死叉（实证与 252 日高位分位效果一致且零额外阈值参数）
        if d_prev >= e_prev and d_now < e_now and d_now > 0.0:
            cross_days.append(all_days[i])
    return all_days, cross_days, True


def _is_in_macd_cooldown(
    target_day: date,
    all_days: list[date],
    cross_days: list[date],
    cooldown_days: int,
    inclusive: bool,
) -> bool:
    """严格因果检查 target_day 之前（或含当日，仅 1d）最近 cooldown_days 个交易日内是否有 DIF>0 死叉。"""
    if cooldown_days <= 0 or not cross_days:
        return False
    eligible = [d for d in all_days if ((d <= target_day) if inclusive else (d < target_day))]
    if not eligible:
        return False
    window_set = set(eligible[-cooldown_days:])
    return any(cd in window_set for cd in cross_days)


def _is_new_low_bar(bars: list[Candle], i: int, lookback: int) -> bool:
    """判定第 i 根已闭合柱 low 是否严格跌破此前 lookback 根柱最低价。"""
    if i < lookback or lookback <= 0:
        return False
    prev_min = min(b.low for b in bars[i - lookback : i])
    return bars[i].low < prev_min


def _detect_entry(
    bars: list[Candle],
    i: int,
    upper: list[float | None],
    lower: list[float | None],
    rsi: list[float | None],
    p: Parameters,
) -> Side | None:
    """判定第 i 根已闭合 K 线是否触发 BOLL+RSI 双指标共振入场。"""
    if i < 1:
        return None
    u_now, u_prev = upper[i], upper[i - 1]
    l_now, l_prev = lower[i], lower[i - 1]
    r_now, r_prev = rsi[i], rsi[i - 1]
    if not all(_is_finite(v) for v in (u_now, u_prev, l_now, l_prev, r_now, r_prev)):
        return None
    assert u_now is not None and u_prev is not None and l_now is not None and l_prev is not None
    assert r_now is not None and r_prev is not None

    cur = bars[i]
    prev = bars[i - 1]

    if p.sync_window <= 1:
        # 严格同柱共振：主图收复布林下/上轨与副图 RSI 上穿 40 / 下穿 60 回到盘整带同时发生。
        long_sig = prev.close < l_prev and cur.close >= l_now and r_prev < p.rsi_low <= r_now <= p.rsi_high
        short_sig = prev.close > u_prev and cur.close <= u_now and r_prev > p.rsi_high >= r_now >= p.rsi_low
    else:
        win_start = max(1, i - p.sync_window + 1)
        long_boll = (prev.close <= l_prev or cur.low <= l_now) and cur.close > l_now
        long_rsi = (p.rsi_low <= r_now <= p.rsi_high) and any(
            _is_finite(rsi[k - 1]) and _is_finite(rsi[k]) and (rsi[k - 1] < p.rsi_low <= rsi[k])  # type: ignore[operator]
            for k in range(win_start, i + 1)
        )
        short_boll = (prev.close >= u_prev or cur.high >= u_now) and cur.close < u_now
        short_rsi = (p.rsi_low <= r_now <= p.rsi_high) and any(
            _is_finite(rsi[k - 1]) and _is_finite(rsi[k]) and (rsi[k - 1] > p.rsi_high >= rsi[k])  # type: ignore[operator]
            for k in range(win_start, i + 1)
        )
        long_sig = long_boll and long_rsi
        short_sig = short_boll and short_rsi

    if long_sig and p.direction in ('both', 'long_only'):
        return 'long'
    if short_sig and p.direction in ('both', 'short_only'):
        return 'short'
    return None


def _open_position(side: Side, idx: int, bar: Candle, p: Parameters) -> _TrackedPosition:
    entry = bar.close
    if side == 'long':
        hard_stop = entry * (1.0 - p.stop_pct / 100.0)
        target_line = entry * (1.0 + p.target_pct / 100.0)
        if p.exit_mode == 'trailing_1p':
            active = entry * (1.0 - p.trail_pct / 100.0)
            activated = True
        else:
            active = hard_stop
            activated = False
    else:
        hard_stop = entry * (1.0 + p.stop_pct / 100.0)
        target_line = entry * (1.0 - p.target_pct / 100.0)
        if p.exit_mode == 'trailing_1p':
            active = entry * (1.0 + p.trail_pct / 100.0)
            activated = True
        else:
            active = hard_stop
            activated = False
    return _TrackedPosition(
        side=side,
        entry_idx=idx,
        entry_time=bar.time,
        entry_price=entry,
        peak=entry,
        trough=entry,
        activated=activated,
        hard_stop=hard_stop,
        target_line=target_line,
        active_exit_line=active,
    )


def _step_position(pos: _TrackedPosition, bar: Candle, p: Parameters) -> tuple[str, float] | None:
    """严格因果两步检验：先用前柱已知线检验本柱极值（保守先判止损），未离场再更新极值与离场线。"""
    if pos.side == 'long':
        # 第 1 步：用前柱已确定的价位检验盘中极值
        if p.exit_mode == 'fixed':
            if bar.low <= pos.hard_stop:
                return 'fixed_stop', min(bar.open, pos.hard_stop)
            if bar.high >= pos.target_line:
                return 'fixed_tp', max(bar.open, pos.target_line)
            return None
        if p.exit_mode == 'trailing_1p':
            if bar.low <= pos.active_exit_line:
                return 'trailing_1p_exit', min(bar.open, pos.active_exit_line)
            # 第 2 步：未离场则按新高上移止损线，并校验收盘是否击穿新线
            pos.peak = max(pos.peak, bar.high)
            pos.active_exit_line = max(pos.active_exit_line, pos.peak * (1.0 - p.trail_pct / 100.0))
            if bar.close <= pos.active_exit_line:
                return 'trailing_1p_exit', bar.close
            return None
        # trailing_3p
        if bar.low <= pos.active_exit_line:
            reason = 'trailing_3p_exit' if pos.activated else 'trailing_3p_stop'
            return reason, min(bar.open, pos.active_exit_line)
        pos.peak = max(pos.peak, bar.high)
        if pos.peak >= pos.target_line:
            pos.activated = True
        if pos.activated:
            candidate = pos.entry_price + (pos.peak - pos.entry_price) * (p.retain_profit_pct / 100.0)
            pos.active_exit_line = max(pos.hard_stop, pos.active_exit_line, candidate)
            if bar.close <= pos.active_exit_line:
                return 'trailing_3p_exit', bar.close
        return None

    # 空单操作严格反向计算
    if p.exit_mode == 'fixed':
        if bar.high >= pos.hard_stop:
            return 'fixed_stop', max(bar.open, pos.hard_stop)
        if bar.low <= pos.target_line:
            return 'fixed_tp', min(bar.open, pos.target_line)
        return None
    if p.exit_mode == 'trailing_1p':
        if bar.high >= pos.active_exit_line:
            return 'trailing_1p_exit', max(bar.open, pos.active_exit_line)
        pos.trough = min(pos.trough, bar.low)
        pos.active_exit_line = min(pos.active_exit_line, pos.trough * (1.0 + p.trail_pct / 100.0))
        if bar.close >= pos.active_exit_line:
            return 'trailing_1p_exit', bar.close
        return None
    # trailing_3p 空单
    if bar.high >= pos.active_exit_line:
        reason = 'trailing_3p_exit' if pos.activated else 'trailing_3p_stop'
        return reason, max(bar.open, pos.active_exit_line)
    pos.trough = min(pos.trough, bar.low)
    if pos.trough <= pos.target_line:
        pos.activated = True
    if pos.activated:
        candidate = pos.entry_price - (pos.entry_price - pos.trough) * (p.retain_profit_pct / 100.0)
        pos.active_exit_line = min(pos.hard_stop, pos.active_exit_line, candidate)
        if bar.close >= pos.active_exit_line:
            return 'trailing_3p_exit', bar.close
    return None


def _exit_reason_label(reason: str) -> str:
    return {
        'fixed_stop': '固定止损离场',
        'fixed_tp': '固定止盈离场',
        'trailing_1p_exit': '一参数追踪止损离场',
        'trailing_3p_stop': '三参数硬止损离场',
        'trailing_3p_exit': '三参数追踪止盈离场',
    }.get(reason, reason)


def _exit_mode_label(mode: ExitMode) -> str:
    return {
        'fixed': '固定止损止盈',
        'trailing_1p': '一参数追踪止损',
        'trailing_3p': '三参数追踪止损',
    }[mode]


class BollRsiResonanceRule:
    definition = WatchRuleDefinition(
        id='boll_rsi_resonance',
        version='1.1.0',
        name='布林+RSI震荡共振',
        badge='实验观察',
        default_enabled=False,
        default_notify_ras=True,
        description='默认方案 B：前一日日线知行多头 + 大盘 QQQ>MA50 双门控，在 1h BOLL 下轨与 RSI(14) 上穿 40 共振抄底，配三参数 3%/6%/70% 追踪出场；也支持双向/逃顶及三种出场模式切换，仅本地观察提示。',
        fields=[
            WatchRuleFieldSpec(key='interval', label='周期', kind='select', default='1h', options=['15m', '1h', '1d']),
            WatchRuleFieldSpec(key='direction', label='观察方向', kind='select', default='long_only', options=['both', 'long_only', 'short_only']),
            WatchRuleFieldSpec(key='boll_period', label='布林周期', kind='number', default=20, minimum=10, maximum=60),
            WatchRuleFieldSpec(key='boll_std', label='布林标准差', kind='number', default=2.0, minimum=1.0, maximum=3.5, step=0.1),
            WatchRuleFieldSpec(key='rsi_period', label='RSI 周期', kind='number', default=14, minimum=6, maximum=28),
            WatchRuleFieldSpec(key='rsi_low', label='RSI 下沿', kind='number', default=40.0, minimum=20.0, maximum=49.0, step=1.0),
            WatchRuleFieldSpec(key='rsi_high', label='RSI 上沿', kind='number', default=60.0, minimum=51.0, maximum=80.0, step=1.0),
            WatchRuleFieldSpec(key='sync_window', label='共振窗口（柱）', kind='select', default=1, options=[1, 2, 3]),
            WatchRuleFieldSpec(key='require_daily_trend', label='前一日日线知行多头', kind='boolean', default=True),
            WatchRuleFieldSpec(key='require_qqq_bull', label='大盘 QQQ>MA50', kind='boolean', default=True),
            WatchRuleFieldSpec(key='exit_mode', label='出场模式', kind='select', default='trailing_3p', options=['fixed', 'trailing_1p', 'trailing_3p']),
            WatchRuleFieldSpec(key='stop_pct', label='硬止损幅度（%）', kind='number', default=3.0, minimum=0.3, maximum=15.0, step=0.1),
            WatchRuleFieldSpec(key='target_pct', label='目标/激活幅度（%）', kind='number', default=6.0, minimum=0.5, maximum=30.0, step=0.1),
            WatchRuleFieldSpec(key='trail_pct', label='追踪回吐幅度（%）', kind='number', default=1.5, minimum=0.2, maximum=15.0, step=0.1),
            WatchRuleFieldSpec(key='retain_profit_pct', label='预留利润比例（%）', kind='number', default=70.0, minimum=30.0, maximum=95.0, step=1.0),
            WatchRuleFieldSpec(key='emit_exit_signals', label='同时提示追踪出场', kind='boolean', default=True),
            WatchRuleFieldSpec(key='track_lookback_bars', label='出场回溯柱数', kind='number', default=30, minimum=5, maximum=80),
            WatchRuleFieldSpec(key='max_bar_age_bars', label='提示有效柱数', kind='number', default=4, minimum=1, maximum=12),
            WatchRuleFieldSpec(key='exclude_new_low_bar', label='剔除信号柱创前N柱新低', kind='boolean', default=False),
            WatchRuleFieldSpec(key='new_low_lookback', label='新低回看柱数', kind='number', default=20, minimum=5, maximum=60),
            WatchRuleFieldSpec(key='confirm_break_prev_high', label='次柱收盘破信号柱高点确认', kind='boolean', default=False),
            WatchRuleFieldSpec(key='macd_pos_bear_cross_cooldown_days', label='日线DIF>0死叉禁多天数（0关闭）', kind='number', default=0, minimum=0, maximum=20),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        try:
            p = Parameters.model_validate(config.params)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        if p.rsi_low >= p.rsi_high:
            raise ValueError('rsi_low 必须小于 rsi_high')
        if p.target_pct < p.stop_pct:
            raise ValueError('target_pct 必须大于等于 stop_pct，避免倒挂盈亏比')
        return with_params(config, p)

    def intervals(self, config: WatchRuleConfig) -> tuple[Interval, ...]:
        p = Parameters.model_validate(config.params)
        need_daily = (
            (p.require_daily_trend or p.macd_pos_bear_cross_cooldown_days > 0)
            and p.direction != 'short_only'
            and p.interval != '1d'
        )
        if need_daily:
            return ('1d', p.interval)
        return (p.interval,)

    def benchmark_requests(self, config: WatchRuleConfig) -> tuple[tuple[str, Interval], ...]:
        p = Parameters.model_validate(config.params)
        if p.require_qqq_bull and p.direction != 'short_only':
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
        seq = candles[p.interval]
        min_len = max(p.boll_period, p.rsi_period) + 2
        if len(seq) < min_len:
            return None
        last_idx = len(seq) - 1
        last = seq[last_idx]
        max_age = p.max_bar_age_bars * (DURATION[p.interval] if p.interval != '1d' else 86400)
        if now - closed_time(last.time, p.interval) > max_age:
            return None

        # 预计算前一日日线知行多头、QQQ MA50 与日线 MACD(DIF>0) 死叉索引（严格因果）
        inclusive_day = p.interval == '1d'
        daily_bars = candles.get('1d') or []
        daily_idx = _build_daily_trend_index(daily_bars) if p.require_daily_trend else []
        qqq_source = (benchmarks or {}).get(('QQQ', '1d'))
        if qqq_source is None and symbol == 'QQQ':
            qqq_source = candles.get('1d')
        qqq_idx = _build_qqq_ma50_index(qqq_source or []) if p.require_qqq_bull else []
        macd_all_days: list[date] = []
        macd_cross_days: list[date] = []
        macd_ready = False
        if p.macd_pos_bear_cross_cooldown_days > 0:
            macd_all_days, macd_cross_days, macd_ready = _build_macd_pos_bear_cross_days(daily_bars)

        def check_long_gates(bar_time: int) -> tuple[bool, _DailyTrendPoint | None, _QqqTrendPoint | None]:
            b_day = market_day(bar_time, p.interval)
            dt: _DailyTrendPoint | None = None
            qt: _QqqTrendPoint | None = None
            if p.require_daily_trend:
                dt = _lookup_prior(daily_idx, b_day, inclusive=inclusive_day)
                if dt is None or not dt.is_bull:
                    return False, None, None
            if p.require_qqq_bull:
                qt = _lookup_prior(qqq_idx, b_day, inclusive=inclusive_day)
                if qt is None or not qt.is_bull:
                    return False, None, None
            if p.macd_pos_bear_cross_cooldown_days > 0 and macd_ready:
                if _is_in_macd_cooldown(b_day, macd_all_days, macd_cross_days, p.macd_pos_bear_cross_cooldown_days, inclusive=inclusive_day):
                    return False, None, None
            return True, dt, qt

        def eval_entry_at(i: int) -> tuple[Side | None, _DailyTrendPoint | None, _QqqTrendPoint | None]:
            """判定第 i 根已闭合柱是否构成最终入场信号（支持可选新低剔除与次柱破前高确认）。"""
            if p.confirm_break_prev_high:
                if i < 2:
                    return None, None, None
                prev_side = _detect_entry(seq, i - 1, upper, lower, rsi, p)
                if prev_side != 'long':
                    return None, None, None
                if p.exclude_new_low_bar and _is_new_low_bar(seq, i - 1, p.new_low_lookback):
                    return None, None, None
                # 严格因果：仅在下一根已闭合柱收盘突破信号柱高点时确认触发
                if seq[i].close <= seq[i - 1].high:
                    return None, None, None
                ok, dt, qt = check_long_gates(seq[i].time)
                return ('long', dt, qt) if ok else (None, None, None)

            side = _detect_entry(seq, i, upper, lower, rsi, p)
            if side is None:
                return None, None, None
            if side == 'long':
                if p.exclude_new_low_bar and _is_new_low_bar(seq, i, p.new_low_lookback):
                    return None, None, None
                ok, dt, qt = check_long_gates(seq[i].time)
                return ('long', dt, qt) if ok else (None, None, None)
            return side, None, None

        data_quality_note: str | None = None
        if p.macd_pos_bear_cross_cooldown_days > 0 and not macd_ready:
            data_quality_note = 'daily_macd_insufficient_warmup'

        closes = [b.close for b in seq]
        mid, upper, lower = _calc_boll(closes, p.boll_period, p.boll_std)
        rsi = _rsi(closes, p.rsi_period)

        # 未开启出场提醒时，仅判定最后一根闭合柱是否触发共振入场，减少不必要回溯。
        if not p.emit_exit_signals:
            side, dt, qt = eval_entry_at(last_idx)
            if side is None:
                return None
            return self._build_entry_hit(
                symbol, p, source, last, side, mid[last_idx], upper[last_idx], lower[last_idx],
                rsi[last_idx], rsi[last_idx - 1], dt, qt, data_quality=data_quality_note,
            )

        start_idx = max(max(p.boll_period, p.rsi_period) + 1, last_idx - p.track_lookback_bars)
        pos: _TrackedPosition | None = None
        for i in range(start_idx, len(seq)):
            bar = seq[i]
            if pos is None:
                side, dt, qt = eval_entry_at(i)
                if side is None:
                    continue
                if i == last_idx:
                    return self._build_entry_hit(
                        symbol, p, source, bar, side, mid[i], upper[i], lower[i],
                        rsi[i], rsi[i - 1], dt, qt, data_quality=data_quality_note,
                    )
                pos = _open_position(side, i, bar, p)
            else:
                exit_event = _step_position(pos, bar, p)
                if exit_event is not None:
                    reason, exit_price = exit_event
                    if i == last_idx:
                        return self._build_exit_hit(symbol, p, source, pos, i, bar, reason, exit_price)
                    pos = None
        return None

    def _build_entry_hit(
        self,
        symbol: str,
        p: Parameters,
        source: Source,
        bar: Candle,
        side: Side,
        mid_v: float | None,
        upper_v: float | None,
        lower_v: float | None,
        rsi_v: float | None,
        prev_rsi_v: float | None,
        daily_pt: _DailyTrendPoint | None,
        qqq_pt: _QqqTrendPoint | None,
        data_quality: str | None = None,
    ) -> WatchRuleHit:
        pos = _open_position(side, 0, bar, p)
        is_long = side == 'long'
        signal_type = 'entry_long' if is_long else 'entry_short'
        dir_label = '抄底多头共振' if is_long else '逃顶警示共振'
        mode_label = _exit_mode_label(p.exit_mode)
        title = f'BOLL+RSI {dir_label} · {mode_label}'

        price_lines: list[dict[str, object]] = []
        if _is_finite(upper_v) and upper_v is not None:
            price_lines.append({'price': round(upper_v, 4), 'color': '#fb7185', 'title': 'BOLL 上轨', 'style': 'dotted'})
        if _is_finite(lower_v) and lower_v is not None:
            price_lines.append({'price': round(lower_v, 4), 'color': '#38bdf8', 'title': 'BOLL 下轨', 'style': 'dotted'})

        details: dict[str, object] = {
            'signal_type': signal_type,
            'direction': side,
            'exit_mode': p.exit_mode,
            'sync_window': p.sync_window,
            'boll_upper': round(upper_v, 4) if upper_v is not None else None,
            'boll_mid': round(mid_v, 4) if mid_v is not None else None,
            'boll_lower': round(lower_v, 4) if lower_v is not None else None,
            'rsi': round(rsi_v, 2) if rsi_v is not None else None,
            'prev_rsi': round(prev_rsi_v, 2) if prev_rsi_v is not None else None,
            'reference_price': round(bar.close, 4),
            'stop': round(pos.active_exit_line, 4),
            'daily_trend_checked': bool(is_long and p.require_daily_trend and daily_pt is not None),
            'qqq_bull_checked': bool(is_long and p.require_qqq_bull and qqq_pt is not None),
            'disclaimer': DISCLAIMER,
        }
        if daily_pt is not None:
            details['daily_white'] = round(daily_pt.white, 4)
            details['daily_yellow'] = round(daily_pt.yellow, 4)
            details['daily_close'] = round(daily_pt.close, 4)
        if qqq_pt is not None:
            details['qqq_close'] = round(qqq_pt.close, 4)
            details['qqq_ma50'] = round(qqq_pt.ma50, 4)
        if data_quality is not None:
            details['data_quality'] = data_quality

        price_lines.append({'price': round(pos.active_exit_line, 4), 'color': '#ff453a', 'title': '初始止损' if p.exit_mode != 'trailing_1p' else '追踪止损', 'style': 'dashed'})

        if p.exit_mode == 'trailing_1p':
            details['trail_pct'] = p.trail_pct
            details['trail_stop'] = round(pos.active_exit_line, 4)
            risk_pct = p.trail_pct
        elif p.exit_mode == 'fixed':
            details['stop_pct'] = p.stop_pct
            details['target_pct'] = p.target_pct
            details['target_line'] = round(pos.target_line, 4)
            price_lines.append({'price': round(pos.target_line, 4), 'color': '#30d158', 'title': '固定止盈', 'style': 'dashed'})
            risk_pct = p.stop_pct
        else:
            details['stop_pct'] = p.stop_pct
            details['target_pct'] = p.target_pct
            details['target_line'] = round(pos.target_line, 4)
            details['retain_profit_pct'] = p.retain_profit_pct
            price_lines.append({'price': round(pos.target_line, 4), 'color': '#30d158', 'title': '激活目标线', 'style': 'dashed'})
            risk_pct = p.stop_pct

        details['overlay'] = {
            'label': f'BOLL+RSI {dir_label} · {symbol} ({p.interval})',
            'focus_time': bar.time,
            'markers': [{
                'time': bar.time,
                'position': 'belowBar' if is_long else 'aboveBar',
                'shape': 'arrowUp' if is_long else 'arrowDown',
                'color': '#30d158' if is_long else '#fb7185',
                'text': '抄底' if is_long else '逃顶',
            }],
            'price_lines': price_lines,
        }
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval=p.interval,
            source=source,
            closed_ts=closed_time(bar.time, p.interval),
            title=title,
            stage='confirmed',
            risk_valid=0.3 <= risk_pct <= 10.0,
            details=details,
        )

    def _build_exit_hit(
        self,
        symbol: str,
        p: Parameters,
        source: Source,
        pos: _TrackedPosition,
        bar_idx: int,
        bar: Candle,
        reason: str,
        exit_price: float,
    ) -> WatchRuleHit:
        is_long = pos.side == 'long'
        raw_pnl = (exit_price / pos.entry_price - 1.0) if is_long else (1.0 - exit_price / pos.entry_price)
        pnl_pct = round(raw_pnl * 100.0, 2)
        extreme = pos.peak if is_long else pos.trough
        reason_label = _exit_reason_label(reason)
        bars_held = max(1, bar_idx - pos.entry_idx)
        title = f'{reason_label}（{pnl_pct:+.2f}%）'

        price_lines: list[dict[str, object]] = [
            {'price': round(pos.entry_price, 4), 'color': '#38bdf8', 'title': '入场参考', 'style': 'dotted'},
            {'price': round(pos.active_exit_line, 4), 'color': '#f59e0b', 'title': '最终离场线', 'style': 'dashed'},
        ]
        if p.exit_mode in ('fixed', 'trailing_3p'):
            price_lines.append({'price': round(pos.target_line, 4), 'color': '#30d158', 'title': '目标线', 'style': 'dotted'})

        details: dict[str, object] = {
            'signal_type': 'exit_long' if is_long else 'exit_short',
            'direction': pos.side,
            'exit_mode': p.exit_mode,
            'exit_reason': reason,
            'exit_reason_label': reason_label,
            'entry_price': round(pos.entry_price, 4),
            'entry_time': pos.entry_time,
            'reference_price': round(exit_price, 4),
            'stop': round(pos.hard_stop, 4),
            'target_line': round(pos.target_line, 4) if p.exit_mode in ('fixed', 'trailing_3p') else None,
            'exit_line': round(pos.active_exit_line, 4),
            'extreme_price': round(extreme, 4),
            'activated': pos.activated,
            'bars_held': bars_held,
            'pnl_pct': pnl_pct,
            'overlay': {
                'label': f'BOLL+RSI {reason_label} · {symbol} ({p.interval})',
                'focus_time': bar.time,
                'markers': [
                    {
                        'time': pos.entry_time,
                        'position': 'belowBar' if is_long else 'aboveBar',
                        'shape': 'arrowUp' if is_long else 'arrowDown',
                        'color': '#38bdf8',
                        'text': '原入场',
                    },
                    {
                        'time': bar.time,
                        'position': 'aboveBar' if is_long else 'belowBar',
                        'shape': 'circle',
                        'color': '#30d158' if pnl_pct >= 0 else '#ff453a',
                        'text': '离场',
                    },
                ],
                'price_lines': price_lines,
            },
            'disclaimer': DISCLAIMER,
        }
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval=p.interval,
            source=source,
            closed_ts=closed_time(bar.time, p.interval),
            title=title,
            stage='confirmed',
            risk_valid=None,
            details=details,
        )
