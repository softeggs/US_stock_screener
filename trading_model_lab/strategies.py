"""经典先验操盘策略池（S1~S5 五要素白盒状态机，支持纯规则独立运行与中文归因）。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Sequence

from .config import Interval
from .indicators import (
    NY_TZ,
    calc_atr,
    calc_boll,
    calc_double_ema,
    calc_intraday_vwap,
    calc_macd,
    calc_opening_range,
    calc_rsi,
    calc_sma,
    calc_yellow_line,
    evaluate_cross_snapshot,
    solve_yellow_break_price,
)
from .schemas import (
    BarRecord,
    CandidateSignal,
    DecisionExplanation,
    MarketRegimeSnapshot,
    RuleSubScores,
)

ALL_STRATEGY_IDS: tuple[str, ...] = (
    'S1_ZHIXING_PULLBACK',
    'S2_MULTI_TF_CROSS',
    'S3_VWAP_TREND_PULLBACK',
    'S4_ORB_BREAKOUT',
    'S5_DONCHIAN_MOMENTUM',
)
CORE_STRATEGY_IDS = tuple(ALL_STRATEGY_IDS[i] for i in (0, 3, 4))
LIGHTWEIGHT_STRATEGY_IDS: tuple[str, ...] = (
    'S6_BOLL_RSI_PLAN_B',
    'S7_PLATFORM_BREAKOUT',
)
REGISTERED_STRATEGY_IDS: tuple[str, ...] = (*ALL_STRATEGY_IDS, *LIGHTWEIGHT_STRATEGY_IDS)


@dataclass(frozen=True, slots=True)
class ExitProfile:
    """独立于入场规则的版本化退出参数；旧版不传配置。"""

    sl_atr_mult: float = 1.8
    tp_atr_mult: float = 2.5
    atr_1h_mult: float = 0.0
    max_hold_bars: int = 36
    max_stop_pct: float = 0.06
    exit_mode: Literal['atr_static', 'trailing_3p'] = 'atr_static'
    stop_pct: float = 0.03
    target_pct: float = 0.06
    retain_profit_pct: float = 0.70

    def to_manifest_dict(self) -> dict[str, Any]:
        """导出模型清单退出字典；atr_static 严格保持旧版 5 键向后兼容。"""
        if self.exit_mode == 'trailing_3p':
            return {
                'exit_mode': self.exit_mode,
                'stop_pct': self.stop_pct,
                'target_pct': self.target_pct,
                'retain_profit_pct': self.retain_profit_pct,
                'max_hold_bars': self.max_hold_bars,
                'max_stop_pct': self.max_stop_pct,
            }
        return {
            'sl_atr_mult': self.sl_atr_mult,
            'tp_atr_mult': self.tp_atr_mult,
            'atr_1h_mult': self.atr_1h_mult,
            'max_hold_bars': self.max_hold_bars,
            'max_stop_pct': self.max_stop_pct,
        }

    def apply(self, signal: CandidateSignal, ctx: StrategyContext) -> CandidateSignal:
        price = signal.entry_price_ref
        if self.exit_mode == 'trailing_3p':
            # 三参数追踪模式：固定百分比锚定初始止损与激活目标线
            stop = round(price * (1.0 - self.stop_pct), 4)
            take = round(price * (1.0 + self.target_pct), 4)
            explanation = signal.explanation.model_copy(update={
                'exit_plan': {
                    'hard_stop_price': stop,
                    'take_profit_price': take,
                    'exit_mode': 'trailing_3p',
                    'retain_profit_pct': self.retain_profit_pct,
                    'trailing_rule': '三参数追踪：突破激活目标后按最高浮盈 70% 动态上移离场线',
                    'max_hold_bars': self.max_hold_bars,
                },
                'summary_cn': (
                    f'{signal.strategy_name}触发，白盒分 {signal.explanation.sub_scores.total:.1f}；'
                    f'初始硬止损 {stop:.2f}（-{self.stop_pct*100:.1f}%）、'
                    f'激活目标 {take:.2f}（+{self.target_pct*100:.1f}%），'
                    f'激活后锁定最高浮盈 {self.retain_profit_pct*100:.0f}%，最多持有 {self.max_hold_bars} 根。'
                ),
            })
            return signal.model_copy(update={
                'stop_loss_price': stop,
                'take_profit_price': take,
                'max_hold_bars': self.max_hold_bars,
                'explanation': explanation,
            })

        atr_15m = calc_atr(ctx.bars_15m, 14)[-1] if ctx.bars_15m else None
        atr = atr_15m or signal.atr14
        atr_1h = calc_atr(ctx.bars_1h, 14)[-1] if self.atr_1h_mult > 0 and ctx.bars_1h else None
        distance = min(max(atr * self.sl_atr_mult, (atr_1h or 0.0) * self.atr_1h_mult), price * self.max_stop_pct)
        stop = round(price - distance, 4)
        take = round(price + atr * self.tp_atr_mult, 4)
        # 退出配置替换后同步中文归因，避免仍把旧 ORB 中轴展示成刚性止损。
        explanation = signal.explanation.model_copy(update={
            'exit_plan': {
                'hard_stop_price': stop,
                'take_profit_price': take,
                'trailing_rule': '1h 知行黄线失守或移动止损触发退出',
                'max_hold_bars': self.max_hold_bars,
            },
            'summary_cn': (
                f'{signal.strategy_name}触发，白盒分 {signal.explanation.sub_scores.total:.1f}；'
                f'硬止损 {stop:.2f}、止盈 {take:.2f}，最多持有 {self.max_hold_bars} 根。'
            ),
        })
        return signal.model_copy(update={
            'stop_loss_price': stop,
            'take_profit_price': take,
            'max_hold_bars': self.max_hold_bars,
            'explanation': explanation,
        })


EXIT_PROFILE_V2 = ExitProfile(sl_atr_mult=2.4, tp_atr_mult=3.6, atr_1h_mult=1.15, max_hold_bars=48, max_stop_pct=0.065)
EXIT_PROFILE_LIGHTWEIGHT_3P = ExitProfile(
    exit_mode='trailing_3p',
    stop_pct=0.03,
    target_pct=0.06,
    retain_profit_pct=0.70,
    max_hold_bars=90,
    max_stop_pct=0.06,
)


@dataclass(slots=True)
class StrategyContext:
    """单只标的在某一时间截面的多周期行情与大盘宏观上下文。"""

    symbol: str
    execution_interval: Interval
    exec_bars: Sequence[BarRecord]
    bars_15m: Sequence[BarRecord]
    bars_1h: Sequence[BarRecord]
    bars_1d: Sequence[BarRecord]
    regime: MarketRegimeSnapshot
    smh_5d_return_pct: float | None = None
    stock_5d_return_pct: float | None = None
    # 是否放宽长均线初始化窗口要求（用于超短样本兜底，不影响标准模式）
    params: dict[str, float] | None = None
    htf_state: tuple[bool, str, float | None] | None = None
    qqq_bull_ma50: bool | None = None

    def higher_tf_state(self) -> tuple[bool, str, float | None]:
        if self.htf_state is not None:
            return self.htf_state
        return _higher_tf_trend_state(self.bars_1d, self.bars_1h)


def _macro_score(ctx: StrategyContext) -> tuple[float, str]:
    """根据三层大盘矩阵与相对强弱计算 0-20 分宏观共振分及文本描述。"""
    score = 10.0
    notes: list[str] = []
    if not ctx.regime.allow_new_longs:
        return 0.0, f'大盘门控拦截（{ctx.regime.regime_label_cn}）'
    if ctx.regime.regime == 'BULL_TREND':
        score += 6.0
        notes.append('大盘多头结构')
    else:
        score += 2.0
        notes.append('大盘分化震荡')
    if ctx.stock_5d_return_pct is not None and ctx.smh_5d_return_pct is not None:
        rs = ctx.stock_5d_return_pct - ctx.smh_5d_return_pct
        if rs > 0:
            score += 4.0
            notes.append(f'5日跑赢SMH {rs:+.2f}%')
        elif rs < -3.0:
            score -= 2.0
            notes.append(f'5日弱于SMH {rs:+.2f}%')
    return max(0.0, min(20.0, score)), '，'.join(notes) or '宏观中性'


def is_daily_bull_trend(bars_1d: Sequence[BarRecord]) -> bool:
    """所有入场规则共享的日线必要条件，训练可按日提前排除。"""
    if len(bars_1d) < 30:
        return False
    closes = [b.close for b in bars_1d]
    white = calc_double_ema(closes)[1][-1]
    yellow = calc_yellow_line(closes)[-1]
    if white is not None and yellow is not None:
        return white > yellow and closes[-1] >= yellow
    ma20 = calc_sma(closes, 20)
    last, previous = ma20[-1], ma20[-4]
    return last is not None and previous is not None and closes[-1] > last >= previous


def _higher_tf_trend_state(bars_1d: Sequence[BarRecord], bars_1h: Sequence[BarRecord]) -> tuple[bool, str, float | None]:
    """评估 1d / 1h 大周期是否满足多头前置结构，并返回 1h 黄线破位止损参考。"""
    if len(bars_1d) < 30 or len(bars_1h) < 30:
        return False, '1d/1h 样本不足 30 根', None

    d_ok = is_daily_bull_trend(bars_1d)
    closes_1h = [b.close for b in bars_1h]
    _, w1h = calc_double_ema(closes_1h)
    y1h = calc_yellow_line(closes_1h)
    ma20_1h = calc_sma(closes_1h, 20)

    h_ok = False
    h_yellow_break: float | None = None
    if w1h[-1] is not None and y1h[-1] is not None:
        h_ok = w1h[-1] >= y1h[-1] * 0.997 and closes_1h[-1] >= y1h[-1]
        h_yellow_break = solve_yellow_break_price(closes_1h[:-1]) or y1h[-1]
    elif ma20_1h[-1] is not None:
        h_ok = closes_1h[-1] >= ma20_1h[-1]

    if d_ok and h_ok:
        return True, '1d 与 1h 同步保持多头支撑结构', h_yellow_break
    return False, f'大周期未共振（1d={d_ok}, 1h={h_ok}）', h_yellow_break


def _build_exit_plan(
    entry: float,
    atr: float,
    yellow_break: float | None,
    *,
    atr_mult: float = 1.8,
    tp_mult: float = 2.4,
    custom_stop: float | None = None,
    max_hold_bars: int = 36,
) -> tuple[float, float, dict[str, object]]:
    atr_stop = entry - atr_mult * max(atr, entry * 0.005)
    candidates = [atr_stop]
    if yellow_break is not None and 0 < yellow_break < entry:
        # 若黄线距离合理（不超过 4.5% 止损），优先锚定知行黄线防线
        if (entry - yellow_break) / entry <= 0.045:
            candidates.append(yellow_break * 0.998)
    if custom_stop is not None and 0 < custom_stop < entry:
        candidates.append(custom_stop)
    stop_price = round(max(candidates), 4)
    risk = max(entry - stop_price, entry * 0.004)
    tp_price = round(entry + max(tp_mult * max(atr, entry * 0.005), 1.8 * risk), 4)
    plan = {
        'hard_stop_price': stop_price,
        'take_profit_price': tp_price,
        'trailing_rule': '破 1h 知行黄线或 1.8*ATR14 动态跟踪退出',
        'max_hold_bars': max_hold_bars,
    }
    return stop_price, tp_price, plan


def evaluate_s1_zhixing_pullback(ctx: StrategyContext) -> CandidateSignal | None:
    """S1：知行双线多头缩量回踩企稳策略。"""
    if not ctx.regime.allow_new_longs:
        return None
    htf_ok, htf_msg, h_yellow_break = ctx.higher_tf_state()
    if not htf_ok:
        return None

    bars = ctx.bars_15m if len(ctx.bars_15m) >= 35 else ctx.exec_bars
    if len(bars) < 35 or len(ctx.exec_bars) < 25:
        return None

    exec_bars = ctx.exec_bars
    cur, prev = exec_bars[-1], exec_bars[-2]
    if not (cur.close > cur.open and cur.close > prev.close):
        return None
    closes = [b.close for b in bars]
    _, white_seq = calc_double_ema(closes)
    w_now = white_seq[-1]
    w_prev = white_seq[-2]
    if w_now is None or w_prev is None or w_now == 0:
        return None
    dist_prev_white = abs(prev.low - w_now) / w_now
    near_white = dist_prev_white <= 0.011 or (prev.low <= w_now * 1.006 and cur.close >= w_now * 0.996)
    if not near_white:
        return None
    y_now = calc_yellow_line(closes)[-1]
    if y_now is not None and w_now < y_now:
        return None

    exec_closes = [b.close for b in exec_bars]
    exec_vols = [float(b.volume) for b in exec_bars]
    atr_seq = calc_atr(exec_bars, 14)
    vol_ma = calc_sma(exec_vols, 20)
    rsi_seq = calc_rsi(exec_closes, 14)
    ema10_exec = calc_double_ema(exec_closes, 10)[0]

    atr_now = atr_seq[-1] or (cur.close * 0.012)
    vol_ratio = (exec_vols[-1] / vol_ma[-1]) if (vol_ma[-1] and vol_ma[-1] > 0) else 1.0
    rsi_now = rsi_seq[-1] or 50.0
    ema10_now = ema10_exec[-1] or cur.close
    if cur.close < ema10_now or not 38.0 <= rsi_now <= 68.0:
        return None

    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 27.0 if (y_now is not None and w_now > y_now and w_now >= w_prev) else 22.0
    pattern_sc = 26.0 if dist_prev_white <= 0.006 else 21.0
    vol_sc = 18.0 if vol_ratio >= 1.2 else (14.0 if vol_ratio >= 0.9 else 10.0)
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    stop_p, tp_p, exit_plan = _build_exit_plan(cur.close, atr_now, h_yellow_break, atr_mult=1.8, tp_mult=2.5)
    summary = (
        f'[S1 知行双线回踩] {htf_msg}；{ctx.execution_interval} 收复白线 {w_now:.2f}（回踩偏离 {dist_prev_white*100:.2f}%），'
        f'量比 {vol_ratio:.2f}x，RSI {rsi_now:.1f}，{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=cur.time,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S1_ZHIXING_PULLBACK',
        strategy_name='S1 知行双线多头回踩',
        entry_price_ref=round(cur.close, 4),
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=40,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S1_ZHIXING_PULLBACK',
            strategy_name='S1 知行双线多头回踩',
            regime_check=f'{ctx.regime.regime_label_cn} | {htf_msg}',
            entry_conditions=[
                f'回踩 15m 知行白线（{w_now:.2f}）偏离 {dist_prev_white*100:.2f}% <= 1.1%',
                f'当前 {ctx.execution_interval} 阳线收复 EMA10（{ema10_now:.2f}）且高于前收',
                f'RSI(14)={rsi_now:.1f} 处于健康多头回踩区间 [38, 68]，量比 {vol_ratio:.2f}x',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def evaluate_s2_multi_tf_cross(ctx: StrategyContext) -> CandidateSignal | None:
    """S2：多周期均线金叉共振策略（复用 cross_predictor 同源逻辑）。"""
    if not ctx.regime.allow_new_longs:
        return None
    htf_ok, htf_msg, h_yellow_break = ctx.higher_tf_state()
    if not htf_ok:
        return None
    if len(ctx.exec_bars) < 35:
        return None

    tail = [b.close for b in ctx.exec_bars[-21:]]
    gap_now = sum(tail[-5:]) / 5 - sum(tail[-20:]) / 20
    gap_prev = sum(tail[-6:-1]) / 5 - sum(tail[:-1]) / 20
    # 原判定仍用滚动累加；近零时交回原算法，避免舍入误差改变符号。
    eps = 1e-6 * max(1.0, abs(tail[-1]))
    if gap_now < -eps or gap_prev > eps:
        return None
    cross = evaluate_cross_snapshot(ctx.exec_bars, ctx.bars_1d)
    if cross['signal_type'] != 'GOLDEN_CONFIRMED':
        return None
    if cross['quality'] == 'LOW_TRAP' or 'COUNTER_TREND_WARNING' in cross['warnings']:
        return None

    exec_bars = ctx.exec_bars
    closes = [b.close for b in exec_bars]
    cur = exec_bars[-1]
    atr_now = calc_atr(exec_bars, 14)[-1] or (cur.close * 0.012)
    hist = calc_macd(closes)[2]
    hist_ok = hist[-1] is not None and hist[-2] is not None and hist[-1] > hist[-2]
    if not hist_ok:
        return None

    vol_ratio = float(cross.get('vol_ratio') or 1.0)
    conf = float(cross.get('confidence') or 60)
    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 25.0
    pattern_sc = round(min(30.0, conf * 0.30), 1)
    vol_sc = 17.0 if vol_ratio >= 1.25 else 12.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    stop_p, tp_p, exit_plan = _build_exit_plan(cur.close, atr_now, h_yellow_break, atr_mult=1.7, tp_mult=2.4)
    summary = (
        f'[S2 多周期金叉共振] {htf_msg}；{ctx.execution_interval} MA5/MA20 金叉确认（质量 {cross["quality"]}，置信 {conf:.0f}），'
        f'MACD 柱加速翻强，量比 {vol_ratio:.2f}x，{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=cur.time,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S2_MULTI_TF_CROSS',
        strategy_name='S2 多周期均线金叉共振',
        entry_price_ref=round(cur.close, 4),
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=32,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S2_MULTI_TF_CROSS',
            strategy_name='S2 多周期均线金叉共振',
            regime_check=f'{ctx.regime.regime_label_cn} | {htf_msg}',
            entry_conditions=[
                f'{ctx.execution_interval} 确认 MA5 上穿 MA20 金叉（质量 {cross["quality"]}，评分 {conf:.0f}）',
                '无慢线压制陷阱（LOW_TRAP）且 MACD 柱状图动能向上',
                f'量比 {vol_ratio:.2f}x 均量支持突破',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def _rough_volume_ratio(bars: Sequence[BarRecord], period: int) -> float:
    average = sum(b.volume for b in bars[-period:]) / period
    return bars[-1].volume / average if average > 0 else 1.0


def evaluate_s3_vwap_pullback(ctx: StrategyContext) -> CandidateSignal | None:
    """S3：VWAP 机构均价顺势回抽企稳策略。"""
    if not ctx.regime.allow_new_longs:
        return None
    htf_ok, htf_msg, h_yellow_break = ctx.higher_tf_state()
    if not htf_ok or len(ctx.exec_bars) < 30:
        return None

    bars = ctx.exec_bars
    cur, prev = bars[-1], bars[-2]
    if not (cur.close > prev.high and cur.close > cur.open) or _rough_volume_ratio(bars, 20) < 1.15 - 1e-6:
        return None
    vwap_seq = calc_intraday_vwap(bars)
    atr_seq = calc_atr(bars, 14)
    vols = [float(b.volume) for b in bars]
    vol_ma = calc_sma(vols, 20)

    vwap_now = vwap_seq[-1]
    vwap_prev = vwap_seq[-2]
    atr_now = atr_seq[-1] or (cur.close * 0.01)
    vol_ratio = (vols[-1] / vol_ma[-1]) if (vol_ma[-1] and vol_ma[-1] > 0) else 1.0
    if vwap_now is None or vwap_prev is None:
        return None

    # 前一根回踩接近或轻触 VWAP（误差 <= 0.45*ATR），本根放量阳线突破前高且收盘站上 VWAP
    touched_vwap = abs(prev.low - vwap_prev) <= 0.45 * atr_now or (prev.low <= vwap_prev <= prev.high * 1.003)
    reclaimed = cur.close > vwap_now and cur.close > prev.high and cur.close > cur.open
    if not (touched_vwap and reclaimed and vol_ratio >= 1.15):
        return None

    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 24.0
    pattern_sc = 24.0
    vol_sc = 18.0 if vol_ratio >= 1.4 else 14.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    vwap_stop = vwap_now - 0.8 * atr_now
    stop_p, tp_p, exit_plan = _build_exit_plan(cur.close, atr_now, h_yellow_break, custom_stop=vwap_stop, max_hold_bars=24)
    summary = (
        f'[S3 VWAP 机构均价顺势] {htf_msg}；回抽锚定 VWAP ({vwap_now:.2f}) 获支撑后放量（{vol_ratio:.2f}x）突破前高，'
        f'{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=cur.time,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S3_VWAP_TREND_PULLBACK',
        strategy_name='S3 VWAP 机构均价顺势',
        entry_price_ref=round(cur.close, 4),
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=24,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S3_VWAP_TREND_PULLBACK',
            strategy_name='S3 VWAP 机构均价顺势',
            regime_check=f'{ctx.regime.regime_label_cn} | {htf_msg}',
            entry_conditions=[
                f'前根 {ctx.execution_interval} 回踩日内 VWAP（{vwap_now:.2f}）偏离 <= 0.45*ATR',
                f'当前阳线收盘站稳 VWAP 上方并突破前高 {prev.high:.2f}',
                f'成交量放大 {vol_ratio:.2f}x >= 1.15x',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def evaluate_s4_orb_breakout(ctx: StrategyContext) -> CandidateSignal | None:
    """S4：ORB 美股开盘前 30 分钟区间放量突破策略（适配 SNDK/NVDA/AMD 等高弹性标的）。"""
    if not ctx.regime.allow_new_longs:
        return None
    htf_ok, htf_msg, h_yellow_break = ctx.higher_tf_state()
    if not htf_ok or len(ctx.exec_bars) < 30:
        return None

    bars = ctx.exec_bars
    cur, prev = bars[-1], bars[-2]
    if not cur.close > prev.close or _rough_volume_ratio(bars, 20) < 1.5 - 1e-6:
        return None
    orb_seq = calc_opening_range(bars, opening_minutes=30)
    atr_seq = calc_atr(bars, 14)
    vols = [float(b.volume) for b in bars]
    vol_ma = calc_sma(vols, 20)

    cur_orb = orb_seq[-1]
    prev_orb = orb_seq[-2]
    if not cur_orb or not cur_orb['ready']:
        return None

    or_high = float(cur_orb['high'])
    or_low = float(cur_orb['low'])
    or_mid = float(cur_orb['mid'])
    atr_now = atr_seq[-1] or (cur.close * 0.012)
    vol_ratio = (vols[-1] / vol_ma[-1]) if (vol_ma[-1] and vol_ma[-1] > 0) else 1.0

    # 箱体波幅需健康（不超过 2.8*ATR），且当前 K 线为首次收盘突破箱体上沿
    box_width = or_high - or_low
    if box_width <= 0 or box_width > 2.8 * atr_now:
        return None
    first_break = cur.close > or_high and prev.close <= or_high and prev_orb is not None
    if not (first_break and vol_ratio >= 1.5):
        return None

    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 23.0
    pattern_sc = 26.0
    vol_sc = 19.0 if vol_ratio >= 1.8 else 15.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    stop_p, tp_p, exit_plan = _build_exit_plan(cur.close, atr_now, h_yellow_break, custom_stop=or_mid, max_hold_bars=28)
    summary = (
        f'[S4 ORB 开盘区间突破] {htf_msg}；放量（{vol_ratio:.2f}x）首破开盘 30m 箱体上沿 {or_high:.2f}，'
        f'以箱体中轴 {or_mid:.2f} 作防假突破止损，{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=cur.time,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S4_ORB_BREAKOUT',
        strategy_name='S4 ORB 开盘区间突破',
        entry_price_ref=round(cur.close, 4),
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=28,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S4_ORB_BREAKOUT',
            strategy_name='S4 ORB 开盘区间突破',
            regime_check=f'{ctx.regime.regime_label_cn} | {htf_msg}',
            entry_conditions=[
                f'开盘 30m 箱体 [{or_low:.2f}, {or_high:.2f}] 波幅适中（{box_width / max(atr_now, 1e-6):.2f}x ATR <= 2.8x）',
                f'{ctx.execution_interval} 收盘首次向上突破上沿 {or_high:.2f}',
                f'量比 {vol_ratio:.2f}x >= 1.50x 确认资金动能',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def evaluate_s5_donchian_momentum(ctx: StrategyContext) -> CandidateSignal | None:
    """S5：唐奇安 20 周期通道动量突破策略（右侧捕捉单边主升趋势）。"""
    if not ctx.regime.allow_new_longs:
        return None
    htf_ok, htf_msg, h_yellow_break = ctx.higher_tf_state()
    if not htf_ok:
        return None

    bars = ctx.bars_15m if len(ctx.bars_15m) >= 35 else ctx.exec_bars
    if len(bars) < 35:
        return None
    cur, prev = bars[-1], bars[-2]
    up_now = max(b.high for b in bars[-21:-1])
    if not (cur.close > up_now >= prev.close) or _rough_volume_ratio(bars, 10) < 1.25 - 1e-6:
        return None
    low10_now = min(b.low for b in bars[-11:-1])
    closes = [b.close for b in bars]
    boll = calc_boll(closes, 20, 2.0)
    atr_seq = calc_atr(bars, 14)
    vols = [float(b.volume) for b in bars]
    vol_ma = calc_sma(vols, 10)

    boll_now = boll[-1]
    boll_prev = boll[-3]
    if boll_now is None or boll_prev is None:
        return None

    atr_now = atr_seq[-1] or (cur.close * 0.014)
    vol_ratio = (vols[-1] / vol_ma[-1]) if (vol_ma[-1] and vol_ma[-1] > 0) else 1.0
    bw_expanding = boll_now['bandwidth'] >= boll_prev['bandwidth'] * 0.98

    if not (cur.close > up_now and prev.close <= up_now and bw_expanding and vol_ratio >= 1.25):
        return None

    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 26.0
    pattern_sc = 24.0
    vol_sc = 18.0 if vol_ratio >= 1.5 else 14.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    stop_p, tp_p, exit_plan = _build_exit_plan(
        cur.close,
        atr_now,
        h_yellow_break,
        atr_mult=2.0,
        tp_mult=3.0,
        custom_stop=low10_now,
        max_hold_bars=48,
    )
    summary = (
        f'[S5 唐奇安动量突破] {htf_msg}；突破 20 周期通道上沿 {up_now:.2f} 且布林带开口扩张，'
        f'量比 {vol_ratio:.2f}x，{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=ctx.exec_bars[-1].time,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S5_DONCHIAN_MOMENTUM',
        strategy_name='S5 唐奇安通道动量突破',
        entry_price_ref=round(ctx.exec_bars[-1].close, 4),
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=48,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S5_DONCHIAN_MOMENTUM',
            strategy_name='S5 唐奇安通道动量突破',
            regime_check=f'{ctx.regime.regime_label_cn} | {htf_msg}',
            entry_conditions=[
                f'收盘 {cur.close:.2f} 突破过去 20 周期最高价 {up_now:.2f}',
                '布林带带宽维持扩张状态且未处过度挤压衰竭期',
                f'量比 {vol_ratio:.2f}x >= 1.25x 验证右侧动量启动',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def evaluate_s6_boll_rsi_plan_b(ctx: StrategyContext) -> CandidateSignal | None:
    """S6：方案 2+ 轻量级 BOLL(20,2)+RSI(14) 方案 B（1h 顺日线多头抄底）。"""
    if not ctx.regime.allow_new_longs:
        return None
    # 与主仓 watch_rules 保持一致：QQQ 基准缺失时严格 Fail-Closed，避免数据缺口误放行开多
    if ctx.qqq_bull_ma50 is not True:
        return None
    if not is_daily_bull_trend(ctx.bars_1d):
        return None

    bars = ctx.bars_1h if len(ctx.bars_1h) >= 25 else ctx.exec_bars
    if len(bars) < 25:
        return None

    closes = [b.close for b in bars]
    boll = calc_boll(closes, 20, 2.0)
    rsi = calc_rsi(closes, 14)
    b_cur, b_prev = boll[-1], boll[-2]
    r_cur, r_prev = rsi[-1], rsi[-2]
    if b_cur is None or b_prev is None or r_cur is None or r_prev is None:
        return None

    cur, prev = bars[-1], bars[-2]
    prev_lower = float(b_prev['lower'])
    cur_lower = float(b_cur['lower'])
    # 严格同柱判定：前柱收破下轨、当柱收复下轨，且 RSI 由 <40 上穿进入 [40, 60]
    boll_reclaim = prev.close < prev_lower and cur.close >= cur_lower
    rsi_turn = r_prev < 40.0 <= r_cur <= 60.0
    if not (boll_reclaim and rsi_turn):
        return None

    atr_now = calc_atr(bars, 14)[-1] or (cur.close * 0.015)
    vols = [float(b.volume) for b in bars]
    vol_ma = calc_sma(vols, 20)[-1]
    vol_ratio = (vols[-1] / vol_ma) if (vol_ma and vol_ma > 0) else 1.0

    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 24.0
    pattern_sc = 24.0 if r_cur <= 52.0 else 21.0
    vol_sc = 16.0 if vol_ratio >= 1.2 else 12.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    stop_p = round(cur.close * 0.97, 4)
    tp_p = round(cur.close * 1.06, 4)
    exit_plan = {
        'hard_stop_price': stop_p,
        'take_profit_price': tp_p,
        'trailing_rule': '三参数追踪：突破激活目标后按最高浮盈 70% 动态上移离场线',
        'max_hold_bars': 90,
    }
    exec_ts = ctx.exec_bars[-1].time if ctx.exec_bars else cur.time
    entry_ref = round(ctx.exec_bars[-1].close if ctx.exec_bars else cur.close, 4)
    summary = (
        f'[S6 BOLL+RSI 方案B抄底] 日线多头且 QQQ 未破 MA50；1h 前收 {prev.close:.2f}<下轨 {prev_lower:.2f}、'
        f'当收 {cur.close:.2f}>=下轨 {cur_lower:.2f}，RSI {r_prev:.1f}->{r_cur:.1f}，量比 {vol_ratio:.2f}x；'
        f'{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=exec_ts,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S6_BOLL_RSI_PLAN_B',
        strategy_name='S6 BOLL+RSI 方案B抄底',
        entry_price_ref=entry_ref,
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=90,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S6_BOLL_RSI_PLAN_B',
            strategy_name='S6 BOLL+RSI 方案B抄底',
            regime_check=f'{ctx.regime.regime_label_cn} | 日线多头 & QQQ MA50 门控通过',
            entry_conditions=[
                f'1h 收盘收复布林下轨（前收 {prev.close:.2f} < {prev_lower:.2f}，当收 {cur.close:.2f} >= {cur_lower:.2f}）',
                f'1h RSI(14) 由 {r_prev:.1f} (<40) 回升至 {r_cur:.1f} ∈ [40, 60]',
                f'量比 {vol_ratio:.2f}x',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


def evaluate_s7_platform_breakout(ctx: StrategyContext) -> CandidateSignal | None:
    """S7：方案 2+ 轻量级日线平台整理突破（非日线周期仅在当日首柱检验前一日收盘）。"""
    if not ctx.regime.allow_new_longs:
        return None
    # 与主仓 watch_rules 保持一致：QQQ 基准缺失时严格 Fail-Closed，避免数据缺口误放行开多
    if ctx.qqq_bull_ma50 is not True:
        return None

    # 非日线执行周期仅在当日第一根执行柱触发，防止盘中重复触发前一日突破信号
    if ctx.execution_interval != '1d':
        if len(ctx.exec_bars) < 2:
            return None
        cur_day = datetime.fromtimestamp(ctx.exec_bars[-1].time, UTC).astimezone(NY_TZ).date()
        prev_day = datetime.fromtimestamp(ctx.exec_bars[-2].time, UTC).astimezone(NY_TZ).date()
        if cur_day == prev_day:
            return None

    if len(ctx.bars_1d) < 12:
        return None

    day_bar = ctx.bars_1d[-1]
    prev_bar = ctx.bars_1d[-2]
    box = ctx.bars_1d[-11:-1]
    box_high = max(b.high for b in box)
    box_low = min(b.low for b in box)
    if box_low <= 0:
        return None
    box_amp = (box_high - box_low) / box_low
    if box_amp > 0.08:
        return None

    if day_bar.close <= box_high:
        return None

    vol_window = ctx.bars_1d[-6:-1]
    avg_vol5 = sum(float(b.volume) for b in vol_window) / len(vol_window)
    vol_ratio = (float(day_bar.volume) / avg_vol5) if avg_vol5 > 0 else 0.0
    if vol_ratio < 1.5:
        return None

    if prev_bar.close <= 0:
        return None
    gain_pct = (day_bar.close / prev_bar.close - 1.0) * 100.0
    if gain_pct < 1.0:
        return None

    atr_now = calc_atr(ctx.bars_1d, 14)[-1] or (day_bar.close * 0.02)
    macro_sc, macro_note = _macro_score(ctx)
    trend_sc = 22.0
    pattern_sc = 26.0 if box_amp <= 0.06 else 22.0
    vol_sc = 18.0 if vol_ratio >= 2.0 else 15.0
    total_sc = round(trend_sc + pattern_sc + vol_sc + macro_sc, 1)

    entry_ref = round(ctx.exec_bars[-1].close if ctx.exec_bars else day_bar.close, 4)
    exec_ts = ctx.exec_bars[-1].time if ctx.exec_bars else day_bar.time
    stop_p = round(entry_ref * 0.97, 4)
    tp_p = round(entry_ref * 1.06, 4)
    exit_plan = {
        'hard_stop_price': stop_p,
        'take_profit_price': tp_p,
        'trailing_rule': '三参数追踪：突破激活目标后按最高浮盈 70% 动态上移离场线',
        'max_hold_bars': 90,
    }
    summary = (
        f'[S7 日线平台突破] 前10日箱体振幅 {box_amp*100:.2f}% <= 8.0%；'
        f'收官柱 {day_bar.close:.2f} 放量（{vol_ratio:.2f}x）突破上沿 {box_high:.2f}，'
        f'日涨幅 {gain_pct:+.2f}%；{macro_note}；综合白盒分 {total_sc:.1f}/100。'
    )
    return CandidateSignal(
        symbol=ctx.symbol,
        timestamp=exec_ts,
        execution_interval=ctx.execution_interval,
        side='BUY',
        strategy_id='S7_PLATFORM_BREAKOUT',
        strategy_name='S7 日线平台整理突破',
        entry_price_ref=entry_ref,
        stop_loss_price=stop_p,
        take_profit_price=tp_p,
        max_hold_bars=90,
        atr14=round(atr_now, 4),
        explanation=DecisionExplanation(
            strategy_id='S7_PLATFORM_BREAKOUT',
            strategy_name='S7 日线平台整理突破',
            regime_check=f'{ctx.regime.regime_label_cn} | QQQ MA50 门控通过',
            entry_conditions=[
                f'前 10 日箱体 [{box_low:.2f}, {box_high:.2f}] 振幅 {box_amp*100:.2f}% <= 8.0%',
                f'已完成日线收盘 {day_bar.close:.2f} > 箱体上沿 {box_high:.2f} 且涨幅 {gain_pct:+.2f}% >= 1.0%',
                f'量比 {vol_ratio:.2f}x（较前 5 日均量）>= 1.50x',
            ],
            exit_plan=exit_plan,
            sub_scores=RuleSubScores(trend=trend_sc, pattern=pattern_sc, volume=vol_sc, macro=macro_sc, total=total_sc),
            summary_cn=summary,
        ),
    )


class StrategyPool:
    """可插拔五要素白盒经典先验策略池，负责多策略并发扫描与最高分冲突裁决。"""

    def __init__(self, enabled_ids: Sequence[str] | None = None, *, exit_profile: ExitProfile | None = None) -> None:
        self.enabled_ids = set(enabled_ids) if enabled_ids else set(ALL_STRATEGY_IDS)
        self.exit_profile = exit_profile
        self._evaluators = {
            'S1_ZHIXING_PULLBACK': evaluate_s1_zhixing_pullback,
            'S2_MULTI_TF_CROSS': evaluate_s2_multi_tf_cross,
            'S3_VWAP_TREND_PULLBACK': evaluate_s3_vwap_pullback,
            'S4_ORB_BREAKOUT': evaluate_s4_orb_breakout,
            'S5_DONCHIAN_MOMENTUM': evaluate_s5_donchian_momentum,
            'S6_BOLL_RSI_PLAN_B': evaluate_s6_boll_rsi_plan_b,
            'S7_PLATFORM_BREAKOUT': evaluate_s7_platform_breakout,
        }

    def scan(self, ctx: StrategyContext) -> list[CandidateSignal]:
        """扫描所有启用的白盒先验策略并按综合白盒评分降序排列。"""
        if not ctx.regime.allow_new_longs:
            return []
        only_lightweight = bool(self.enabled_ids) and self.enabled_ids <= set(LIGHTWEIGHT_STRATEGY_IDS)
        if not only_lightweight:
            # 启用 S1~S5 时保持原有 1d/1h 知行多头门控不变
            htf = ctx.higher_tf_state()
            if not htf[0]:
                return []
            if ctx.htf_state is None:
                ctx = replace(ctx, htf_state=htf)
        signals: list[CandidateSignal] = []
        for sid in REGISTERED_STRATEGY_IDS:
            if sid not in self.enabled_ids:
                continue
            fn = self._evaluators[sid]
            sig = fn(ctx)
            if sig is not None:
                signals.append(self.exit_profile.apply(sig, ctx) if self.exit_profile is not None else sig)
        signals.sort(key=lambda s: s.explanation.sub_scores.total, reverse=True)
        return signals

    def best_signal(self, ctx: StrategyContext) -> CandidateSignal | None:
        """返回评分最高的唯一裁决候选信号。"""
        signals = self.scan(ctx)
        return signals[0] if signals else None
