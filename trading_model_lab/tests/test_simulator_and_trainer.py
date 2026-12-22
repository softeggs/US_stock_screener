"""端到端单元测试：DuckDB数仓 + 零费率无未来函数回测 + 1m止损 + LightGBM Walk-Forward训练与TreeSHAP。"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from trading_model_lab.ledger import SimulationLedger
from trading_model_lab.registry import ModelRegistry
from trading_model_lab.schemas import BacktestRequest, BarRecord
from trading_model_lab.simulator import PureBacktestSimulator
from trading_model_lab.trainer import train_lightgbm_meta_model
from trading_model_lab.warehouse import MarketWarehouse


def _synth_rth_bars(
    days: int,
    interval_minutes: int,
    base_price: float,
    phase: float = 0.0,
    include_prepost: bool = False,
    start_day: datetime | None = None,
) -> list[BarRecord]:
    bars: list[BarRecord] = []
    origin = start_day or datetime(2026, 4, 1, 13, 30, tzinfo=UTC)  # 09:30 EDT
    idx = 0
    for d in range(days):
        day_dt = origin + timedelta(days=d)
        if day_dt.weekday() >= 5:
            continue
        if include_prepost and interval_minutes < 1440:
            pre_ts = int((day_dt - timedelta(minutes=60)).timestamp())
            bars.append(BarRecord(time=pre_ts, open=base_price, high=base_price + 1, low=base_price - 1, close=base_price, volume=10, is_rth=False))
        bars_per_day = 1 if interval_minutes == 1440 else (390 // interval_minutes)
        for m in range(bars_per_day):
            ts = int((day_dt + timedelta(minutes=m * interval_minutes)).timestamp())
            # 构造带有周期回踩与突破的上涨曲线，确保策略产生可观测买卖信号
            wave = 3.2 * math.sin(idx / 7.0 + phase) + 1.4 * math.sin(idx / 2.5 + phase)
            trend = base_price + idx * (0.04 if interval_minutes < 1440 else 0.45)
            close = max(10.0, trend + wave)
            open_p = max(10.0, close - 0.35 * math.cos(idx / 3.0))
            high = max(open_p, close) + 0.65
            low = min(open_p, close) - 0.65
            vol = 40000 + (90000 if (idx % 9 == 0) else 0)
            bars.append(BarRecord(time=ts, open=round(open_p, 3), high=round(high, 3), low=round(low, 3), close=round(close, 3), volume=vol, is_rth=True))
            idx += 1
    return bars


def _populate_synthetic_warehouse(wh: MarketWarehouse) -> tuple[str, str]:
    origin_1d = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    origin_1h = datetime(2026, 4, 1, 13, 30, tzinfo=UTC)
    origin_15m = datetime(2026, 6, 1, 13, 30, tzinfo=UTC)
    origin_5m = datetime(2026, 6, 15, 13, 30, tzinfo=UTC)
    days_1d = 210
    for sym, px, ph in [
        ('SNDK', 55.0, 0.0),
        ('NVDA', 120.0, 0.8),
        ('MSFT', 410.0, 1.5),
        ('SPY', 550.0, 0.2),
        ('QQQ', 480.0, 0.3),
        ('SMH', 240.0, 0.4),
    ]:
        wh.upsert_bars(sym, '1d', _synth_rth_bars(days_1d, 1440, px, ph, start_day=origin_1d), source='test')
        wh.upsert_bars(sym, '1h', _synth_rth_bars(110, 60, px, ph, start_day=origin_1h), source='test')
        wh.upsert_bars(sym, '15m', _synth_rth_bars(35, 15, px, ph, include_prepost=True, start_day=origin_15m), source='test')
        wh.upsert_bars(sym, '5m', _synth_rth_bars(15, 5, px, ph, start_day=origin_5m), source='test')

    vix_bars = [BarRecord(time=b.time, open=16.0, high=17.0, low=15.0, close=16.0, volume=0, is_rth=True) for b in _synth_rth_bars(days_1d, 1440, 16.0, start_day=origin_1d)]
    tnx_bars = [BarRecord(time=b.time, open=42.0, high=42.5, low=41.5, close=42.0, volume=0, is_rth=True) for b in _synth_rth_bars(days_1d, 1440, 42.0, start_day=origin_1d)]
    wh.upsert_bars('^VIX', '1d', vix_bars, source='test')
    wh.upsert_bars('^TNX', '1d', tnx_bars, source='test')

    # 计算最近 20 天起止日期用于回测
    b15 = wh.query_bars('SNDK', '15m', rth_only=True)
    start_d = datetime.fromtimestamp(b15[len(b15) // 3].time, UTC).strftime('%Y-%m-%d')
    end_d = datetime.fromtimestamp(b15[-1].time, UTC).strftime('%Y-%m-%d')
    return start_d, end_d


def test_end_to_end_warehouse_pure_backtest_and_lightgbm(tmp_path: Path) -> None:
    wh = MarketWarehouse(db_path=tmp_path / 'wh.duckdb', parquet_dir=tmp_path / 'pq')
    start_d, end_d = _populate_synthetic_warehouse(wh)

    # 校验 RTH 过滤有效排除盘前记录
    all_15m = wh.query_bars('SNDK', '15m', rth_only=False)
    rth_15m = wh.query_bars('SNDK', '15m', rth_only=True)
    assert len(all_15m) > len(rth_15m)
    assert (tmp_path / 'pq' / 'SNDK_15m.parquet').is_file()

    reg = ModelRegistry(
        repo_manifests_dir=tmp_path / 'repo_m',
        shared_manifests_dir=tmp_path / 'shared_m',
        weights_dir=tmp_path / 'weights',
    )
    manifest = train_lightgbm_meta_model(
        wh,
        version='v0.1.0-test',
        symbols=['SNDK', 'NVDA', 'MSFT'],
        execution_interval='15m',
        prob_threshold=0.35,
        split_mode='ratio',
        pure_signals_only=False,
        registry=reg,
        weights_dir=tmp_path / 'weights',
    )
    assert manifest.weight_filename == 'model.txt'
    assert (tmp_path / 'weights' / 'v0.1.0-test' / 'model.txt').is_file()

    # 运行纯白盒基线 vs LightGBM 零费率历史回测对比
    sim = PureBacktestSimulator(wh)
    ledger = SimulationLedger(tmp_path / 'ledger.sqlite')

    for ver in ('v0.0.0-rule-baseline', 'v0.1.0-test'):
        model = reg.load_model(ver)
        req = BacktestRequest(
            model_versions=[ver],
            symbols=['SNDK', 'NVDA'],
            initial_capital=50000.0,
            start_date=start_d,
            end_date=end_d,
            execution_interval='15m',
            allow_single_full_weight=False,
        )
        res = sim.run(req, model)
        assert res.pure_zero_fee is True
        assert res.metrics.commission_total == 0.0
        assert len(res.equity_curve) > 5
        assert len(res.benchmarks) >= 2
        for ord_rec in res.orders:
            assert ord_rec.fee == 0.0
            assert ord_rec.fill_time >= ord_rec.signal_time
            if ver == 'v0.1.0-test' and ord_rec.side == 'BUY':
                assert len(ord_rec.explanation.shap_top5) == 5

        ledger.save_backtest_run(res)
        loaded = ledger.get_backtest_detail(res.run_id)
        assert loaded is not None
        assert loaded.run_id == res.run_id


def test_simulator_uses_completed_context_and_same_fill_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_simulator_pit_and_stop(tmp_path, monkeypatch, sparse_minutes=False)


def test_simulator_falls_back_when_only_prior_session_has_1m(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_simulator_pit_and_stop(tmp_path, monkeypatch, sparse_minutes=True)


def _assert_simulator_pit_and_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, sparse_minutes: bool,
) -> None:
    from trading_model_lab.risk import PortfolioRiskManager, RiskSizingDecision
    from trading_model_lab.schemas import CandidateSignal, DecisionExplanation, RuleSubScores
    from trading_model_lab.strategies import StrategyContext, StrategyPool
    from trading_model_lab.time_alignment import bar_available_ts

    wh = MarketWarehouse(db_path=tmp_path / 'wh.duckdb', parquet_dir=tmp_path / 'pq')
    origin = datetime(2026, 6, 15, 13, 30, tzinfo=UTC)
    exec_bars = _synth_rth_bars(4, 15, 80.0, start_day=origin)
    daily = _synth_rth_bars(180, 1440, 40.0, start_day=origin - timedelta(days=100))
    hourly = _synth_rth_bars(40, 60, 50.0, start_day=origin - timedelta(days=30))
    wh.upsert_bars('NVDA', '15m', exec_bars, source='test')
    wh.upsert_bars('NVDA', '1h', hourly, source='test')
    for symbol in ('NVDA', 'QQQ', 'SPY', 'SMH'):
        wh.upsert_bars(symbol, '1d', daily, source='test')
    # 6 月 17 日 09:45 柱在 10:00 决策，10:00 柱才允许成交。
    signal_open = int(datetime(2026, 6, 17, 13, 45, tzinfo=UTC).timestamp())
    if sparse_minutes:
        first_session = next(b for b in exec_bars if b.time >= signal_open - 86400)
        wh.upsert_bars('NVDA', '1m', [first_session], source='test')
        later = next(b for b in exec_bars if b.time == signal_open + 1800)
        later.low = 1.0
        wh.upsert_bars('NVDA', '15m', [later], source='test')
    sizing_stops: list[float] = []
    contexts: list[StrategyContext] = []

    def scan(self: StrategyPool, ctx: StrategyContext) -> CandidateSignal | None:
        if ctx.exec_bars[-1].time != signal_open:
            return None
        contexts.append(ctx)
        return CandidateSignal(
            symbol='NVDA', timestamp=signal_open, execution_interval='15m', side='BUY',
            strategy_id='S1', strategy_name='S1', entry_price_ref=100, stop_loss_price=89,
            take_profit_price=125, atr14=2, explanation=DecisionExplanation(
                strategy_id='S1', strategy_name='S1', regime_check='test', summary_cn='test',
                sub_scores=RuleSubScores(trend=28, pattern=27, volume=18, macro=17, total=90),
                exit_plan={'hard_stop_price': 89},
            ),
        )

    def size(self: PortfolioRiskManager, **kwargs: object) -> RiskSizingDecision:
        stop = kwargs['stop_loss_price']
        assert isinstance(stop, float)
        sizing_stops.append(stop)
        return RiskSizingDecision(True, 1, 'test')

    monkeypatch.setattr(StrategyPool, 'best_signal', scan)
    monkeypatch.setattr(PortfolioRiskManager, 'size_buy_order', size)
    registry = ModelRegistry(repo_manifests_dir=tmp_path, shared_manifests_dir=tmp_path, weights_dir=tmp_path)
    model = registry.load_model('v0.0.0-rule-baseline')
    req = BacktestRequest(model_versions=[model.version], symbols=['NVDA'], start_date='2026-06-16', end_date='2026-06-18')
    result = PureBacktestSimulator(wh).run(req, model)
    ctx, = contexts
    decision_time = signal_open + 900
    assert ctx.bars_1d and bar_available_ts(ctx.bars_1d[-1].time, '1d') <= decision_time
    assert ctx.bars_1h and bar_available_ts(ctx.bars_1h[-1].time, '1h') <= decision_time
    buy = next(order for order in result.orders if order.side == 'BUY')
    assert buy.fill_time == decision_time
    assert sizing_stops == [round(buy.fill_price * 0.94, 4)]
    assert buy.explanation.exit_plan['hard_stop_price'] == sizing_stops[0]
    if sparse_minutes:
        sells = [order for order in result.orders if order.side == 'SELL']
        assert sells and sells[0].exit_reason == 'STOP_LOSS_ATR'
        assert sells[0].fill_time == signal_open + 1800
