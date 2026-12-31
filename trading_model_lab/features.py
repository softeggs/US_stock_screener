"""多周期与大盘宏观特征工程（固定特征签名 + 100% 中文映射字典）。"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Final
from collections.abc import Sequence

from .config import symbol_to_sector
from .indicators import (
    calc_atr,
    calc_boll,
    calc_double_ema,
    calc_intraday_vwap,
    calc_macd,
    calc_rsi,
    calc_sma,
    calc_yellow_line,
)
from .schemas import BarRecord
from .strategies import REGISTERED_STRATEGY_IDS, StrategyContext
from .time_alignment import NY_TZ

_STRATEGY_CODES = {name: float(i) for i, name in enumerate(REGISTERED_STRATEGY_IDS, 1)}
_SECTOR_CODES = {'Storage': 1.0, 'Chips': 2.0, 'AI': 3.0, None: 0.0}

FEATURE_SPEC: Final[list[tuple[str, str]]] = [
    ('exec_dist_ma5_pct', '执行周期偏离MA5(%)'),
    ('exec_dist_ma20_pct', '执行周期偏离MA20(%)'),
    ('exec_ma5_slope_pct', '执行周期MA5斜率(%)'),
    ('exec_ma20_slope_pct', '执行周期MA20斜率(%)'),
    ('exec_rsi14', '执行周期RSI(14)'),
    ('exec_macd_hist_norm', '执行周期MACD柱/现价(‰)'),
    ('exec_macd_hist_delta', '执行周期MACD柱增量(‰)'),
    ('exec_boll_pct_b', '布林带%B分位'),
    ('exec_boll_bandwidth', '布林带带宽'),
    ('exec_atr_pct', '执行周期ATR波动率(%)'),
    ('exec_vol_ratio_20', '成交量/20均量比'),
    ('exec_dist_vwap_pct', '偏离日内VWAP(%)'),
    ('tf15_dist_white_pct', '15m偏离知行白线(%)'),
    ('tf15_white_slope_pct', '15m知行白线斜率(%)'),
    ('tf1h_dist_white_pct', '1h偏离知行白线(%)'),
    ('tf1h_white_above_yellow_pct', '1h白线高于黄线(%)'),
    ('tf1d_dist_white_pct', '日线偏离知行白线(%)'),
    ('tf1d_white_above_yellow_pct', '日线白线高于黄线(%)'),
    ('tf1d_rsi14', '日线RSI(14)'),
    ('rs_vs_smh_5d_pct', '5日相对SMH超额强弱(%)'),
    ('regime_is_bull', '大盘多头状态标记'),
    ('regime_vix_level', '恐慌指数^VIX水平'),
    ('regime_vix_chg_pct', '恐慌指数^VIX日变动(%)'),
    ('regime_tnx_level', '10Y美债利率水平(%)'),
    ('regime_smh_vs_qqq_5d', 'SMH相对QQQ5日强弱(%)'),
    ('regime_qqq_vs_spy_5d', 'QQQ相对SPY5日强弱(%)'),
    ('intraday_minute_norm', '盘中时间进度(0~1)'),
    ('rule_score_total', '先验白盒策略总评分'),
    ('strategy_code', '白盒策略编码'),
    ('rs_vs_qqq_20d_pct', '20日相对QQQ超额强弱(%)'),
    ('tf1h_atr_pct', '小时线ATR波动率(%)'),
    ('drawdown_from_20d_high_pct', '较20日最高价回撤(%)'),
    ('intraday_pos_in_range', '日内已走区间价格位置(0~1)'),
    ('sector_code', '科技子赛道编码'),
]

FEATURE_NAMES: Final[list[str]] = [name for name, _ in FEATURE_SPEC]
FEATURE_NAME_CN: Final[dict[str, str]] = dict(FEATURE_SPEC)


def _safe(val: float | None, default: float = 0.0) -> float:
    if val is None or not math.isfinite(val):
        return default
    return float(val)


def window_return_pct(bars: Sequence[BarRecord], lookback: int) -> float | None:
    if len(bars) <= lookback or bars[-lookback - 1].close <= 0:
        return None
    return (bars[-1].close / bars[-lookback - 1].close - 1.0) * 100.0


def extract_features(
    ctx: StrategyContext,
    *,
    rule_score_total: float = 0.0,
    strategy_id: str = '',
    qqq_20d_return_pct: float | None = None,
) -> dict[str, float]:
    """从当前截面的多周期 K 线与大盘宏观上下文中提取固定有序特征字典。"""
    bars = ctx.exec_bars
    closes = [b.close for b in bars]
    vols = [float(b.volume) for b in bars]
    price = closes[-1] if closes else 1.0

    ma5 = calc_sma(closes, 5)
    ma20 = calc_sma(closes, 20)
    rsi14 = calc_rsi(closes, 14)
    _, _, macd_hist = calc_macd(closes, 12, 26, 9)
    boll = calc_boll(closes, 20, 2.0)
    atr14 = calc_atr(bars, 14)
    vol_ma20 = calc_sma(vols, 20)
    vwap = calc_intraday_vwap(bars)

    ma5_now = ma5[-1]
    ma5_prev = ma5[-4] if len(ma5) >= 4 else None
    ma20_now = ma20[-1]
    ma20_prev = ma20[-4] if len(ma20) >= 4 else None
    hist_now = macd_hist[-1]
    hist_prev = macd_hist[-2] if len(macd_hist) >= 2 else None
    boll_now = boll[-1]
    atr_now = atr14[-1]
    vol_ma_now = vol_ma20[-1]
    vwap_now = vwap[-1]

    # 15m / 1h / 1d 知行双线结构特征
    def zhixing_metrics(seq: Sequence[BarRecord]) -> tuple[float, float, float]:
        if not seq:
            return 0.0, 0.0, 0.0
        c = [b.close for b in seq]
        p = c[-1]
        _, w = calc_double_ema(c)
        y = calc_yellow_line(c)
        w_now = w[-1]
        w_prev = w[-3] if len(w) >= 3 else None
        y_now = y[-1]
        dist_w = ((p - w_now) / p * 100.0) if (w_now and p > 0) else 0.0
        slope_w = ((w_now - w_prev) / w_prev * 100.0) if (w_now and w_prev and w_prev > 0) else 0.0
        w_above_y = ((w_now - y_now) / y_now * 100.0) if (w_now and y_now and y_now > 0) else 0.0
        return dist_w, slope_w, w_above_y

    tf15_dist_w, tf15_slope_w, _ = zhixing_metrics(ctx.bars_15m if ctx.bars_15m else bars)
    tf1h_dist_w, _, tf1h_w_above_y = zhixing_metrics(ctx.bars_1h)
    tf1d_dist_w, _, tf1d_w_above_y = zhixing_metrics(ctx.bars_1d)
    d_rsi = calc_rsi([b.close for b in ctx.bars_1d], 14)[-1] if len(ctx.bars_1d) > 15 else 50.0

    rs_smh = 0.0
    if ctx.stock_5d_return_pct is not None and ctx.smh_5d_return_pct is not None:
        rs_smh = ctx.stock_5d_return_pct - ctx.smh_5d_return_pct

    # 盘中时间进度（09:30 -> 0.0, 16:00 -> 1.0）
    last_ts = bars[-1].time if bars else 0
    dt = datetime.fromtimestamp(last_ts, UTC).astimezone(NY_TZ)
    minute_prog = max(0.0, min(1.0, ((dt.hour * 60 + dt.minute) - (9 * 60 + 30)) / 390.0))

    stock_20d = window_return_pct(ctx.bars_1d, 20)
    rs_qqq = stock_20d - qqq_20d_return_pct if stock_20d is not None and qqq_20d_return_pct is not None else 0.0
    hourly_atr = calc_atr(ctx.bars_1h, 14)[-1] if ctx.bars_1h else None
    hourly_price = ctx.bars_1h[-1].close if ctx.bars_1h else 0.0
    daily_high = max((b.high for b in ctx.bars_1d[-20:]), default=0.0) if len(ctx.bars_1d) >= 20 else 0.0
    # 只统计同一交易日已经结束的执行柱，不用当日完整日线推算盘中区间。
    intraday_high = intraday_low = price
    for bar in reversed(bars):
        if datetime.fromtimestamp(bar.time, NY_TZ).date() != dt.date():
            break
        intraday_high = max(intraday_high, bar.high)
        intraday_low = min(intraday_low, bar.low)
    intraday_range = intraday_high - intraday_low

    raw: dict[str, float] = {
        'exec_dist_ma5_pct': ((price - ma5_now) / ma5_now * 100.0) if (ma5_now and ma5_now > 0) else 0.0,
        'exec_dist_ma20_pct': ((price - ma20_now) / ma20_now * 100.0) if (ma20_now and ma20_now > 0) else 0.0,
        'exec_ma5_slope_pct': ((ma5_now - ma5_prev) / ma5_prev * 100.0) if (ma5_now and ma5_prev and ma5_prev > 0) else 0.0,
        'exec_ma20_slope_pct': ((ma20_now - ma20_prev) / ma20_prev * 100.0) if (ma20_now and ma20_prev and ma20_prev > 0) else 0.0,
        'exec_rsi14': _safe(rsi14[-1], 50.0),
        'exec_macd_hist_norm': (hist_now / price * 1000.0) if (hist_now is not None and price > 0) else 0.0,
        'exec_macd_hist_delta': ((hist_now - hist_prev) / price * 1000.0) if (hist_now is not None and hist_prev is not None and price > 0) else 0.0,
        'exec_boll_pct_b': float(boll_now['pct_b']) if boll_now else 0.5,
        'exec_boll_bandwidth': float(boll_now['bandwidth']) if boll_now else 0.0,
        'exec_atr_pct': (atr_now / price * 100.0) if (atr_now and price > 0) else 1.0,
        'exec_vol_ratio_20': (vols[-1] / vol_ma_now) if (vol_ma_now and vol_ma_now > 0) else 1.0,
        'exec_dist_vwap_pct': ((price - vwap_now) / vwap_now * 100.0) if (vwap_now and vwap_now > 0) else 0.0,
        'tf15_dist_white_pct': tf15_dist_w,
        'tf15_white_slope_pct': tf15_slope_w,
        'tf1h_dist_white_pct': tf1h_dist_w,
        'tf1h_white_above_yellow_pct': tf1h_w_above_y,
        'tf1d_dist_white_pct': tf1d_dist_w,
        'tf1d_white_above_yellow_pct': tf1d_w_above_y,
        'tf1d_rsi14': _safe(d_rsi, 50.0),
        'rs_vs_smh_5d_pct': rs_smh,
        'regime_is_bull': 1.0 if ctx.regime.regime == 'BULL_TREND' else (0.5 if ctx.regime.regime == 'CHOPPY' else 0.0),
        'regime_vix_level': _safe(ctx.regime.vix_level, 18.0),
        'regime_vix_chg_pct': _safe(ctx.regime.vix_change_pct, 0.0),
        'regime_tnx_level': _safe(ctx.regime.tnx_level, 4.2),
        'regime_smh_vs_qqq_5d': _safe(ctx.regime.smh_vs_qqq_5d_pct, 0.0),
        'regime_qqq_vs_spy_5d': _safe(ctx.regime.qqq_vs_spy_5d_pct, 0.0),
        'intraday_minute_norm': minute_prog,
        'rule_score_total': rule_score_total,
        'strategy_code': _STRATEGY_CODES.get(strategy_id, 0.0),
        'rs_vs_qqq_20d_pct': rs_qqq,
        'tf1h_atr_pct': hourly_atr / hourly_price * 100.0 if hourly_atr is not None and hourly_price > 0 else 0.0,
        'drawdown_from_20d_high_pct': min(0.0, (price / daily_high - 1.0) * 100.0) if daily_high > 0 else 0.0,
        'intraday_pos_in_range': (price - intraday_low) / intraday_range if intraday_range > 0 else 0.5,
        'sector_code': _SECTOR_CODES[symbol_to_sector(ctx.symbol)],
    }
    return {name: round(_safe(raw.get(name), 0.0), 6) for name in FEATURE_NAMES}
