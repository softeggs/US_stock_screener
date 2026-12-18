"""量化模型 REST 接口、零费率回测、实时模拟盘控制与 [模型模拟盘] Ras 通知格式测试。"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.ras_relay import RelayPublisher, RelayTargets
from app.schemas import Candle, CandleSeries
from app.storage import Storage
from trading_model_lab.schemas import BarRecord
from trading_model_lab.warehouse import MarketWarehouse


def _seed_bars(wh: MarketWarehouse) -> tuple[str, str]:
    origin_1d = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    origin_1h = datetime(2026, 4, 1, 13, 30, tzinfo=UTC)
    origin_15m = datetime(2026, 6, 1, 13, 30, tzinfo=UTC)

    def make_seq(days: int, mins: int, base: float, origin: datetime) -> list[BarRecord]:
        out: list[BarRecord] = []
        idx = 0
        for d in range(days):
            day_dt = origin + timedelta(days=d)
            if day_dt.weekday() >= 5:
                continue
            per_day = 1 if mins == 1440 else (390 // mins)
            for m in range(per_day):
                ts = int((day_dt + timedelta(minutes=m * mins)).timestamp())
                c = base + idx * (0.04 if mins < 1440 else 0.45) + 3.0 * math.sin(idx / 7.0)
                out.append(BarRecord(time=ts, open=c - 0.2, high=c + 0.5, low=c - 0.5, close=c, volume=60000, is_rth=True))
                idx += 1
        return out

    for sym, base in [('SNDK', 55.0), ('NVDA', 120.0), ('SPY', 540.0), ('QQQ', 470.0), ('SMH', 240.0)]:
        wh.upsert_bars(sym, '1d', make_seq(180, 1440, base, origin_1d), source='test')
        wh.upsert_bars(sym, '1h', make_seq(90, 60, base, origin_1h), source='test')
        wh.upsert_bars(sym, '15m', make_seq(25, 15, base, origin_15m), source='test')
    b15 = wh.query_bars('SNDK', '15m', rth_only=True)
    return (
        datetime.fromtimestamp(b15[len(b15) // 3].time, UTC).strftime('%Y-%m-%d'),
        datetime.fromtimestamp(b15[-1].time, UTC).strftime('%Y-%m-%d'),
    )


def test_quant_rest_api_and_live_sandbox_lifecycle(tmp_path: Path, monkeypatch) -> None:
    reg_dir = tmp_path / 'registry'
    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(reg_dir))
    wh = MarketWarehouse(db_path=reg_dir / 'market_warehouse.duckdb', parquet_dir=reg_dir / 'market_cache')
    start_d, end_d = _seed_bars(wh)

    app = create_app(tmp_path)
    with TestClient(app) as client:
        cfg = client.get('/api/settings').json()
        cfg['data_source'] = 'mock'
        client.put('/api/settings', json=cfg)

        univ = client.get('/api/quant/universe').json()
        assert 'SNDK' in univ['sectors'][0]['symbols']

        models = client.get('/api/quant/models').json()
        assert any(m['version'] == 'v0.0.0-rule-baseline' for m in models)

        # 运行零费率纯净历史回测
        bt_resp = client.post(
            '/api/quant/backtest',
            json={
                'model_versions': ['v0.0.0-rule-baseline'],
                'symbols': ['SNDK'],
                'initial_capital': 50000,
                'start_date': start_d,
                'end_date': end_d,
                'execution_interval': '15m',
                'allow_single_full_weight': True,
            },
        )
        assert bt_resp.status_code == 200
        runs = bt_resp.json()
        assert len(runs) == 1
        assert runs[0]['pure_zero_fee'] is True
        assert runs[0]['metrics']['commission_total'] == 0.0
        run_id = runs[0]['run_id']

        detail = client.get(f'/api/quant/backtests/{run_id}').json()
        assert detail['run_id'] == run_id

        # 验证实时模拟盘配置、单步扫描、暂停与重置，且汇丰真实持仓保持为空（物理隔离）
        cfg_resp = client.put(
            '/api/quant/live/session',
            json={
                'session_id': 'default-live',
                'model_version': 'v0.0.0-rule-baseline',
                'initial_capital': 60000,
                'symbols': ['SNDK', 'NVDA'],
                'execution_interval': '15m',
                'notify_ras': False,
                'reset': True,
            },
        )
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()['initial_capital'] == 60000.0
        assert cfg_resp.json()['hsbc_isolated'] is True

        step_resp = client.post('/api/quant/live/session/step?session_id=default-live')
        assert step_resp.status_code == 200
        assert len(step_resp.json()['recent_signals']) >= 1

        reset_resp = client.post('/api/quant/live/session/reset?session_id=default-live')
        assert reset_resp.status_code == 200
        assert reset_resp.json()['cash'] == 60000.0
        assert client.get('/api/positions').json() == []


def test_ras_sim_signal_notification_format(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 's.db')
    storage.initialize()
    targets = RelayTargets(group_id=uuid4(), device_ids=(uuid4(),))
    ok = storage.record_sim_signal_event(
        symbol='SNDK',
        side='BUY',
        summary='[模型模拟盘] SNDK 模拟买入 100股 @ $75.00',
        payload_dict={
            'symbol': 'SNDK',
            'side': 'BUY',
            'shares': 100,
            'price': 75.0,
            'model_version': 'v0.1.0-lgbm-tech-v1',
            'summary_cn': '触发 S1 知行双线多头回踩，预测胜率 66.2%',
            'source': 'alpaca',
        },
        relay_route=targets.route(),
    )
    assert ok is True
    row = storage.relay_due(int(datetime.now(UTC).timestamp()) + 10)[0]

    async def dummy_candles(*_: object) -> CandleSeries:
        return CandleSeries(symbol='SNDK', interval='15m', source='alpaca', candles=[Candle(time=1, open=1, high=1, low=1, close=1)])

    worker = RelayPublisher(targets, 'x' * 43, storage, dummy_candles)
    payload = asyncio.run(worker.payload(row))
    assert payload['title'].startswith('[模型模拟盘] SNDK')
    assert '不涉及汇丰真实下单' in payload['body']
    assert 'v0.1.0-lgbm-tech-v1' in payload['body']


@pytest.mark.parametrize('cached_before_close', [False, True], ids=['quote', 'preclose-cache'])
def test_live_v2_uses_closed_bars_and_quote_only_for_fill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cached_before_close: bool,
) -> None:
    from app import quant_service
    from app.market_data import MarketData
    from app.schemas import Interval, QuoteData
    from trading_model_lab.features import FEATURE_NAMES, window_return_pct
    from trading_model_lab.models import RuleOnlyBaselineModel
    from trading_model_lab.schemas import CandidateSignal, DecisionExplanation, ModelScoreResult, RuleSubScores
    from trading_model_lab.strategies import EXIT_PROFILE_V2, StrategyContext, StrategyPool
    from trading_model_lab.time_alignment import bar_available_ts

    monkeypatch.setenv('QUANT_REGISTRY_DIR', str(tmp_path / 'registry'))
    wh = MarketWarehouse()
    _seed_bars(wh)
    now = datetime(2026, 6, 15, 13, 45, 2, tzinfo=UTC) if cached_before_close else datetime(2026, 6, 15, 14, 3, tzinfo=UTC)
    now_ts = int(now.timestamp())
    decision = now_ts - (2 if cached_before_close else 180)
    expected_close = next(b.close for b in wh.query_bars('SNDK', '15m') if bar_available_ts(b.time, '15m') == decision)
    captured: dict[str, float] = {}
    quote_px = 120.0

    async def candles(self: MarketData, symbol: str, interval: Interval, *_: object) -> CandleSeries:
        if cached_before_close and symbol == 'SNDK' and interval == '15m':
            return CandleSeries(
                symbol=symbol, interval=interval, source='alpaca', observed_at_ts=decision - 5,
                candles=[Candle(time=decision - 900, open=23, high=26, low=23, close=25)],
            )
        return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=[])

    async def quotes(self: MarketData, symbols: list[str], *_: object) -> list[QuoteData]:
        return [QuoteData(symbol=s, price=quote_px, source='alpaca', updated_at=now) for s in symbols]

    def candidate(self: StrategyPool, ctx: StrategyContext) -> CandidateSignal:
        assert self.exit_profile == EXIT_PROFILE_V2
        final_bar = ctx.exec_bars[-1]
        assert bar_available_ts(final_bar.time, '15m') == decision
        assert final_bar.close == expected_close
        assert final_bar.close != quote_px
        assert bar_available_ts(ctx.bars_1h[-1].time, '1h') <= decision
        assert bar_available_ts(ctx.bars_1d[-1].time, '1d') < decision
        result = CandidateSignal(
            symbol=ctx.symbol, timestamp=final_bar.time, execution_interval='15m', side='BUY',
            strategy_id='S4_ORB_BREAKOUT', strategy_name='ORB', entry_price_ref=final_bar.close,
            stop_loss_price=final_bar.close * 0.98, take_profit_price=final_bar.close * 1.03, atr14=0.5,
            explanation=DecisionExplanation(
                strategy_id='S4_ORB_BREAKOUT', strategy_name='ORB', regime_check='test', summary_cn='test',
                sub_scores=RuleSubScores(trend=25, pattern=28, volume=18, macro=17, total=88),
            ),
        )
        return self.exit_profile.apply(result, ctx)

    original = RuleOnlyBaselineModel.score_candidate

    def score(self: RuleOnlyBaselineModel, features: dict[str, float], sig: CandidateSignal) -> ModelScoreResult:
        captured.update(features)
        return original(self, features, sig)

    monkeypatch.setattr(quant_service.time, 'time', lambda: now_ts)
    monkeypatch.setattr(MarketData, 'candles', candles)
    monkeypatch.setattr(MarketData, 'quotes', quotes)
    monkeypatch.setattr(StrategyPool, 'best_signal', candidate)
    monkeypatch.setattr(RuleOnlyBaselineModel, 'score_candidate', score)
    with TestClient(create_app(tmp_path)) as client:
        config = client.put('/api/quant/live/session', json={
            'session_id': 'pit-v2-test', 'model_version': 'v0.0.2-rule-v2',
            'initial_capital': 50000, 'symbols': ['SNDK'], 'execution_interval': '15m',
            'notify_ras': False, 'reset': True,
        })
        assert config.status_code == 200, config.text
        response = client.post('/api/quant/live/session/step?session_id=pit-v2-test')
        assert response.status_code == 200, response.text
        snapshot = response.json()
        assert snapshot['positions'][0]['avg_cost'] == quote_px
        assert snapshot['positions'][0]['stop_loss_price'] < quote_px
        assert snapshot['positions'][0]['take_profit_price'] > quote_px
        assert client.get('/api/positions').json() == []

    def prior_return(symbol: str) -> float:
        rows = [b for b in wh.query_bars(symbol, '1d') if bar_available_ts(b.time, '1d') < decision]
        ret = window_return_pct(rows, 20)
        assert ret is not None
        return ret

    assert list(captured) == FEATURE_NAMES
    assert captured['strategy_code'] == 4
    assert captured['rs_vs_qqq_20d_pct'] == pytest.approx(prior_return('SNDK') - prior_return('QQQ'), abs=1e-6)
