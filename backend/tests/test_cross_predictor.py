"""金叉 / 死叉预测引擎单元测试：覆盖 6+ 合成场景与边界容错。"""

from __future__ import annotations

import math

from app.cross_predictor import predict_cross
from app.schemas import Candle, CrossPredictorConfig


def _make_candles(closes: list[float], volumes: list[int] | None = None, spread: float = 0.6) -> list[Candle]:
    vols = volumes if volumes is not None else [1_000_000] * len(closes)
    result: list[Candle] = []
    for i, close in enumerate(closes):
        prev = closes[i - 1] if i > 0 else close
        hi = max(prev, close) + spread
        lo = min(prev, close) - spread
        result.append(Candle(time=1_733_200_000 + i * 3600, open=prev, high=hi, low=lo, close=close, volume=vols[i]))
    return result


def test_pre_golden_cross_high_quality_and_exact_trigger() -> None:
    """场景 1：放量 + 慢线走平拐头的 PRE_GOLDEN_CROSS，且代入 trigger_price 后 MA5 == MA20。"""
    # 前段走平筑底，回踩后放量拉升：MA5 仍略低于 MA20，但现价已站上 MA20 且加速收敛
    closes = [
        100.0, 99.5, 99.0, 98.8, 98.5,
        98.3, 98.2, 98.1, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 97.8, 95.8, 95.6,
        96.6, 97.5, 99.1,
    ]
    volumes = [1_000_000] * (len(closes) - 2) + [1_600_000, 1_900_000]
    candles = _make_candles(closes, volumes, spread=0.5)

    res = predict_cross('SNDK', '1h', candles, CrossPredictorConfig())
    assert res.signal_type == 'PRE_GOLDEN_CROSS'
    assert res.quality == 'HIGH'
    assert res.confidence >= 75
    assert 'TRAP_RISK' not in res.warnings
    assert res.trigger_price is not None

    # 数学闭式校验：将 trigger_price 作为下一根收盘价代入，MA5 必须精确等于 MA20
    next_closes = closes + [res.trigger_price]
    ma5_next = sum(next_closes[-5:]) / 5.0
    ma20_next = sum(next_closes[-20:]) / 20.0
    assert math.isclose(ma5_next, ma20_next, abs_tol=1e-3)


def test_trap_risk_when_slow_ma_steeply_falling() -> None:
    """场景 2：慢线陡峭向下 + 缩量反抽，验证触发 TRAP_RISK 与 LOW_TRAP。"""
    closes = [140.0 - i * 1.4 for i in range(30)] + [99.8, 100.6, 101.5]
    volumes = [1_500_000] * 30 + [600_000, 550_000, 500_000]
    candles = _make_candles(closes, volumes, spread=0.8)

    res = predict_cross('TSLA', '1h', candles, CrossPredictorConfig())
    assert res.signal_type in ('PRE_GOLDEN_CROSS', 'GOLDEN_CONFIRMED', 'NEUTRAL')
    if res.signal_type != 'NEUTRAL':
        assert 'TRAP_RISK' in res.warnings
        assert res.quality == 'LOW_TRAP'


def test_pre_death_cross_from_high() -> None:
    """场景 3：高位跌破 MA20 的 PRE_DEATH_CROSS。"""
    closes = [
        98.0, 98.5, 99.0, 99.5, 100.0,
        100.5, 101.0, 101.5, 102.0, 102.0,
        102.0, 102.0, 102.0, 102.0, 102.0,
        102.0, 102.0, 102.0, 102.0, 102.0,
        102.0, 102.0, 102.0, 102.0, 102.0,
        102.0, 102.0, 102.2, 104.2, 104.4,
        103.4, 102.5, 100.9,
    ]
    volumes = [1_000_000] * (len(closes) - 1) + [1_600_000]
    candles = _make_candles(closes, volumes, spread=0.5)

    res = predict_cross('NVDA', '1h', candles, CrossPredictorConfig())
    assert res.signal_type == 'PRE_DEATH_CROSS'
    assert res.trigger_price is not None
    assert res.distance_pct is not None and res.distance_pct < 0


def test_chop_invalid_circuit_breaker() -> None:
    """场景 4：箱体震荡反复交叉触发 CHOP_INVALID 熔断。"""
    # 在 100 上下高频小幅来回摆动，慢线几乎走平但快慢线交叉 >= 3 次
    pattern = [100.0, 100.8, 101.2, 100.4, 99.5, 99.0, 99.8, 100.9, 101.3, 100.1, 99.2, 99.4]
    closes = [100.0] * 16 + pattern * 2
    candles = _make_candles(closes, spread=0.3)

    res = predict_cross('SPY', '15m', candles, CrossPredictorConfig())
    assert res.signal_type == 'CHOP_INVALID'
    assert 'CHOP_MARKET' in res.warnings
    assert res.quality == 'LOW_TRAP'


def test_confirmed_golden_and_death_cross() -> None:
    """场景 5：已确认金叉 GOLDEN_CONFIRMED 与已确认死叉 DEATH_CONFIRMED。"""
    golden_closes = [100.0] * 28 + [99.0, 99.2, 99.6, 100.2, 102.5]
    golden_res = predict_cross('AAPL', '1d', _make_candles(golden_closes), CrossPredictorConfig())
    assert golden_res.signal_type == 'GOLDEN_CONFIRMED'

    death_closes = [100.0] * 28 + [101.0, 100.8, 100.4, 99.8, 97.5]
    death_res = predict_cross('AAPL', '1d', _make_candles(death_closes), CrossPredictorConfig())
    assert death_res.signal_type == 'DEATH_CONFIRMED'


def test_insufficient_data_and_zero_volume_safety() -> None:
    """场景 6：数据不足与成交量为 0 的边界容错，永不崩溃。"""
    short_res = predict_cross('MSFT', '1h', _make_candles([100.0] * 10), CrossPredictorConfig())
    assert short_res.signal_type == 'NEUTRAL'
    assert short_res.confidence == 0

    flat_zero_vol = _make_candles([100.0] * 35, volumes=[0] * 35, spread=0.0)
    flat_res = predict_cross('MSFT', '1h', flat_zero_vol, CrossPredictorConfig())
    assert flat_res.vol_ratio == 0.0
    assert flat_res.signal_type in ('NEUTRAL', 'CHOP_INVALID')


def test_higher_timeframe_resonance_and_counter_trend() -> None:
    """场景 7：高周期共振加分与逆大趋势警告。"""
    closes = [
        100.0, 99.5, 99.0, 98.8, 98.5,
        98.3, 98.2, 98.1, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 98.0, 98.0, 98.0,
        98.0, 98.0, 97.8, 95.8, 95.6,
        96.6, 97.5, 99.1,
    ]
    main_candles = _make_candles(closes, [1_000_000] * 31 + [1_600_000, 1_900_000])
    htf_bear = _make_candles([150.0 - i * 1.2 for i in range(30)])
    htf_bull = _make_candles([80.0 + i * 0.8 for i in range(30)])

    res_bear = predict_cross('SNDK', '1h', main_candles, CrossPredictorConfig(), higher_tf_candles=htf_bear)
    assert 'COUNTER_TREND_WARNING' in res_bear.warnings

    res_bull = predict_cross('SNDK', '1h', main_candles, CrossPredictorConfig(), higher_tf_candles=htf_bull)
    assert 'COUNTER_TREND_WARNING' not in res_bull.warnings
    assert res_bull.confidence >= res_bear.confidence
