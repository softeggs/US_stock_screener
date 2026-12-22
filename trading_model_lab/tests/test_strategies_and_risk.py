"""测试科技股池、宏观门控、五要素白盒策略与四重组合风控边界。"""

from __future__ import annotations

from datetime import UTC, datetime

from trading_model_lab.config import SECTOR_UNIVERSE, symbol_to_sector
from trading_model_lab.data_providers import is_us_regular_hours
from trading_model_lab.regime import evaluate_market_regime
from trading_model_lab.risk import OpenPositionState, PortfolioRiskManager
from trading_model_lab.schemas import BarRecord, PortfolioRiskConfig
from trading_model_lab.strategies import StrategyContext, StrategyPool


def _trending_bars(n: int = 140, start_px: float = 100.0, step_sec: int = 900, pull_last: bool = False) -> list[BarRecord]:
    bars: list[BarRecord] = []
    # 2026-10-01 13:30 UTC == 09:30 EDT
    base_ts = int(datetime(2026, 10, 1, 13, 30, tzinfo=UTC).timestamp())
    for i in range(n):
        px = start_px + i * 0.35
        o = px - 0.15
        h = px + 0.35
        lo = px - 0.35
        vol = 50000
        if pull_last and i == n - 2:
            lo = px - 1.2
            px = px - 0.5
        if pull_last and i == n - 1:
            o = px - 0.2
            px = px + 1.0
            h = px + 0.3
            vol = 120000
        bars.append(BarRecord(time=base_ts + i * step_sec, open=o, high=h, low=lo, close=px, volume=vol, is_rth=True))
    return bars


def test_universe_includes_sndk_and_rth_filter() -> None:
    assert 'SNDK' in SECTOR_UNIVERSE['Storage']
    assert SECTOR_UNIVERSE['Storage'][0] == 'SNDK'
    assert symbol_to_sector('SNDK') == 'Storage'
    assert symbol_to_sector('INTC') == 'Chips'
    # 2026-10-01 14:00 UTC -> 10:00 EDT (RTH)
    ts_rth = int(datetime(2026, 10, 1, 14, 0, tzinfo=UTC).timestamp())
    # 2026-10-01 11:00 UTC -> 07:00 EDT (Premarket)
    ts_pre = int(datetime(2026, 10, 1, 11, 0, tzinfo=UTC).timestamp())
    assert is_us_regular_hours(ts_rth) is True
    assert is_us_regular_hours(ts_pre) is False


def test_vix_spike_blocks_regime_and_strategy() -> None:
    bull_d = _trending_bars(130, 400.0, 86400)
    vix_spike = _trending_bars(10, 20.0, 86400)
    vix_spike[-1] = BarRecord(time=vix_spike[-1].time, open=22.0, high=31.0, low=22.0, close=30.5, volume=0, is_rth=True)

    regime = evaluate_market_regime({'SPY': bull_d, 'QQQ': bull_d, 'SMH': bull_d, '^VIX': vix_spike})
    assert regime.regime == 'RISK_OFF'
    assert regime.allow_new_longs is False

    bars_15m = _trending_bars(130, 50.0, 900, pull_last=True)
    ctx = StrategyContext(
        symbol='SNDK',
        execution_interval='15m',
        exec_bars=bars_15m,
        bars_15m=bars_15m,
        bars_1h=_trending_bars(130, 50.0, 3600),
        bars_1d=_trending_bars(130, 50.0, 86400),
        regime=regime,
    )
    assert StrategyPool().scan(ctx) == []


def test_whitebox_strategy_and_sector_risk_limits() -> None:
    bull_d = _trending_bars(130, 400.0, 86400)
    vix_calm = _trending_bars(10, 15.0, 86400)
    vix_calm[-1] = BarRecord(time=vix_calm[-1].time, open=15.0, high=15.5, low=14.8, close=15.0, volume=0, is_rth=True)
    regime = evaluate_market_regime({'SPY': bull_d, 'QQQ': bull_d, 'SMH': bull_d, '^VIX': vix_calm})
    assert regime.allow_new_longs is True

    bars_15m = _trending_bars(130, 60.0, 900, pull_last=True)
    ctx = StrategyContext(
        symbol='SNDK',
        execution_interval='5m',
        exec_bars=bars_15m,
        bars_15m=bars_15m,
        bars_1h=_trending_bars(130, 60.0, 3600),
        bars_1d=_trending_bars(130, 60.0, 86400),
        regime=regime,
        smh_5d_return_pct=1.2,
        stock_5d_return_pct=4.5,
    )
    signals = StrategyPool().scan(ctx)
    assert len(signals) >= 1
    top = signals[0]
    assert top.explanation.strategy_id == top.strategy_id
    assert len(top.explanation.entry_conditions) >= 2
    assert 'hard_stop_price' in top.explanation.exit_plan
    assert 0.0 < top.explanation.sub_scores.total <= 100.0
    assert 'SNDK' in top.explanation.summary_cn or top.explanation.summary_cn != ''

    # 校验子赛道集中度上限（Storage 已占 48% 时禁止继续大仓位超配）
    risk = PortfolioRiskManager(PortfolioRiskConfig(max_single_weight=0.25, max_sector_weight=0.50))
    existing = {
        'MU': OpenPositionState(
            symbol='MU', shares=240, avg_cost=100.0, current_price=100.0,
            stop_loss_price=95.0, take_profit_price=110.0, opened_at=100, bars_held=1,
            max_hold_bars=20, strategy_id='S1', entry_atr=2.0,
        )
    }
    decision = risk.size_buy_order(
        symbol='SNDK', entry_price=50.0, stop_loss_price=48.0,
        cash=26000.0, total_equity=50000.0, peak_equity=50000.0,
        positions=existing, regime=regime, universe_size=5,
    )
    assert decision.allowed is True
    # 总净值 50000 * 0.50 = 25000, 已占 24000, 剩余额度 1000 / 50 = 20 股
    assert decision.target_shares <= 20


def test_v2_exit_profile_reanchors_signal_without_changing_rules() -> None:
    from trading_model_lab.indicators import calc_atr
    from trading_model_lab import strategies

    daily = _trending_bars(n=130, step_sec=86400)
    hourly = _trending_bars(n=130, step_sec=3600)
    hourly = [bar.model_copy(update={'high': bar.high + 4, 'low': bar.low - 4}) for bar in hourly]
    execution = _trending_bars(n=130, start_px=60.0, pull_last=True)
    regime = evaluate_market_regime({'SPY': daily, 'QQQ': daily, 'SMH': daily})
    ctx = StrategyContext('SNDK', '15m', execution, execution, hourly, daily, regime)
    old = StrategyPool().best_signal(ctx)
    new = StrategyPool(exit_profile=strategies.EXIT_PROFILE_V2).best_signal(ctx)
    assert old is not None and new is not None
    assert new.strategy_id == old.strategy_id
    assert new.explanation.sub_scores == old.explanation.sub_scores
    price = new.entry_price_ref
    atr15 = calc_atr(execution, 14)[-1]
    atr1h = calc_atr(hourly, 14)[-1]
    assert atr15 is not None and atr1h is not None
    assert new.stop_loss_price == round(price - min(max(2.4 * atr15, 1.15 * atr1h), 0.065 * price), 4)
    assert new.take_profit_price == round(price + 3.6 * atr15, 4)
    assert new.max_hold_bars == 48
    assert new.explanation.exit_plan['hard_stop_price'] == new.stop_loss_price
