"""交叉对齐单元测试：确保模型侧纯函数指标口径与主线后端误差 < 1e-6。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

MAIN_BACKEND = Path('/Users/shuangjiaolasi/Code/US_stock_screener/backend')
if str(MAIN_BACKEND) not in sys.path:
    sys.path.insert(0, str(MAIN_BACKEND))

from app.cross_predictor import _atr as main_atr, _macd_hist as main_macd_hist, _rsi as main_rsi, predict_cross
from app.defense_lines import calc_double_ema as main_white, calc_yellow_line as main_yellow, solve_white_break_price as main_w_break, solve_yellow_break_price as main_y_break
from app.schemas import Candle, CrossPredictorConfig

from trading_model_lab.indicators import (
    calc_atr,
    calc_double_ema,
    calc_macd,
    calc_rsi,
    calc_yellow_line,
    evaluate_cross_snapshot,
    solve_white_break_price,
    solve_yellow_break_price,
)
from trading_model_lab.schemas import BarRecord


def _sample_bars(n: int = 160) -> list[BarRecord]:
    bars: list[BarRecord] = []
    base_ts = 1760000000
    for i in range(n):
        c = 100.0 + 6.0 * math.sin(i / 8.0) + i * 0.15
        o = c - 0.4 * math.cos(i / 5.0)
        h = max(o, c) + 0.8
        lo = min(o, c) - 0.7
        bars.append(BarRecord(time=base_ts + i * 900, open=o, high=h, low=lo, close=c, volume=10000 + i * 120, is_rth=True))
    return bars


def test_zhixing_and_indicators_exact_parity() -> None:
    bars = _sample_bars(160)
    candles = [Candle(time=b.time, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume) for b in bars]
    closes = [b.close for b in bars]

    w1_m, w2_m = main_white(closes)
    w1_l, w2_l = calc_double_ema(closes)
    y_m = main_yellow(closes)
    y_l = calc_yellow_line(closes)

    for a, b in zip(w2_m, w2_l):
        assert (a is None and b is None) or (a is not None and b is not None and abs(a - b) < 1e-6)
    for a, b in zip(y_m, y_l):
        assert (a is None and b is None) or (a is not None and b is not None and abs(a - b) < 1e-6)

    assert abs(main_w_break(w1_m[-2], w2_m[-2]) - solve_white_break_price(w1_l[-2], w2_l[-2])) < 1e-6  # type: ignore[arg-type]
    assert abs((main_y_break(closes[:-1]) or 0.0) - (solve_yellow_break_price(closes[:-1]) or 0.0)) < 1e-6

    atr_m = main_atr(candles, 14)
    atr_l = calc_atr(bars, 14)
    assert abs((atr_m[-1] or 0.0) - (atr_l[-1] or 0.0)) < 1e-6

    rsi_m = main_rsi(closes, 14)
    rsi_l = calc_rsi(closes, 14)
    assert abs((rsi_m[-1] or 0.0) - (rsi_l[-1] or 0.0)) < 1e-6

    hist_m = main_macd_hist(closes)
    hist_l = calc_macd(closes)[2]
    assert abs((hist_m[-1] or 0.0) - (hist_l[-1] or 0.0)) < 1e-6

    pred_m = predict_cross('SNDK', '15m', candles, CrossPredictorConfig())
    pred_l = evaluate_cross_snapshot(bars)
    assert pred_m.signal_type == pred_l['signal_type']
    assert pred_m.confidence == pred_l['confidence']
