"""知行双线（方案 A）计算精度、临界边界反推、防线报警冷却与通知中心接口测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.defense_lines import (
    calc_double_ema,
    calc_yellow_line,
    evaluate_defense_lines,
    solve_white_break_price,
    solve_yellow_break_price,
)
from app.main import create_app
from app.ras_relay import format_defense_event, render_defense_chart
from app.schemas import Candle, CandleSeries, DefenseLineEvent, NotificationSettings
from app.storage import Storage


def _make_candles(closes: list[float], start_ts: int = 1_700_000_000, step: int = 86400) -> list[Candle]:
    return [
        Candle(
            time=start_ts + i * step,
            open=c,
            high=c * 1.01,
            low=c * 0.99,
            close=c,
            volume=100_000,
        )
        for i, c in enumerate(closes)
    ]


def test_break_price_closed_form_is_exact() -> None:
    """将闭式求解的临界价代入最后一根收盘价，新白线/新黄线应严格等于该临界价。"""
    hist_closes = [100.0 + i * 0.5 for i in range(130)]
    ema1, ema2 = calc_double_ema(hist_closes)
    assert ema1[-1] is not None and ema2[-1] is not None

    p_white = solve_white_break_price(ema1[-1], ema2[-1])
    _, ema2_after = calc_double_ema([*hist_closes, p_white])
    assert ema2_after[-1] is not None
    assert abs(ema2_after[-1] - p_white) < 1e-9

    p_yellow = solve_yellow_break_price(hist_closes)
    assert p_yellow is not None
    yellow_after = calc_yellow_line([*hist_closes, p_yellow])
    assert yellow_after[-1] is not None
    assert abs(yellow_after[-1] - p_yellow) < 1e-9


def test_defense_status_classification_and_bearish_guard() -> None:
    """验证多头结构下的五种防线状态及空头结构屏蔽。"""
    # 稳定上涨趋势保证白线 > 黄线（多头结构）
    up_closes = [80.0 + i * 0.6 for i in range(130)]
    candles = _make_candles(up_closes)

    base = evaluate_defense_lines('NVDA', '1d', candles, source='yahoo', warn_threshold_pct=1.5)
    assert base.status == 'ABOVE_BOTH'
    assert base.white_line is not None and base.yellow_line is not None
    assert base.white_line > base.yellow_line
    assert base.white_break_price is not None and base.yellow_break_price is not None

    # 临近白线（距白线边界 +0.8% <= 1.5%）
    near_white = base.white_break_price / (1.0 - 0.008)
    ev_pre_w = evaluate_defense_lines('NVDA', '1d', candles, live_price=near_white, source='yahoo', warn_threshold_pct=1.5)
    assert ev_pre_w.status == 'PRE_BREAK_WHITE'

    # 跌破白线但仍在黄线上方较远处
    mid_between = (base.white_break_price + base.yellow_break_price) / 2.0
    ev_brk_w = evaluate_defense_lines('NVDA', '1d', candles, live_price=mid_between, source='yahoo', warn_threshold_pct=1.5)
    assert ev_brk_w.status == 'BROKEN_WHITE'

    # 跌破白线且临近黄线（距黄线边界 +0.8% <= 1.5%）
    near_yellow = base.yellow_break_price / (1.0 - 0.008)
    ev_pre_y = evaluate_defense_lines('NVDA', '1d', candles, live_price=near_yellow, source='yahoo', warn_threshold_pct=1.5)
    assert ev_pre_y.status == 'PRE_BREAK_YELLOW'

    # 跌破黄线
    below_yellow = base.yellow_break_price * 0.96
    ev_brk_y = evaluate_defense_lines('NVDA', '1d', candles, live_price=below_yellow, source='yahoo', warn_threshold_pct=1.5)
    assert ev_brk_y.status == 'BROKEN_YELLOW'

    # 空头结构（持续下跌导致白线 < 黄线）
    down_closes = [200.0 - i * 0.6 for i in range(130)]
    ev_bear = evaluate_defense_lines('NVDA', '1d', _make_candles(down_closes), source='yahoo')
    assert ev_bear.status == 'BEARISH_STRUCTURE'

    # 样本不足（< 114 根）
    ev_short = evaluate_defense_lines('NVDA', '1d', _make_candles([100.0] * 30), source='yahoo')
    assert ev_short.status == 'INSUFFICIENT_DATA'


def test_storage_cooldown_and_mock_suppression(tmp_path: Path) -> None:
    """验证冷却去重、真实行情入队 relay_outbox 以及 mock 行情不入队。"""
    storage = Storage(tmp_path / 'screener.db')
    storage.initialize()

    candles = _make_candles([80.0 + i * 0.6 for i in range(130)])
    base = evaluate_defense_lines('AAPL', '1d', candles, source='yahoo')
    assert base.yellow_break_price is not None
    broken_real = evaluate_defense_lines('AAPL', '1d', candles, live_price=base.yellow_break_price * 0.95, source='yahoo')
    ev_real = DefenseLineEvent(event_type='BROKEN_YELLOW', evaluation=broken_real, triggered_at=datetime.now(UTC))

    route = {'groupId': '00000000-0000-0000-0000-000000000001'}
    assert storage.record_defense_event(ev_real, cooldown_minutes=60, relay_route=route, now_ts=1_000_000) is True
    # 冷却期内重复触发被抑制
    assert storage.record_defense_event(ev_real, cooldown_minutes=60, relay_route=route, now_ts=1_001_000) is False
    # 超过冷却期后允许再次触发
    assert storage.record_defense_event(ev_real, cooldown_minutes=60, relay_route=route, now_ts=1_004_000) is True

    history = storage.relay_history(limit=10)
    assert len(history) == 2
    assert all(row.kind == 'defense_line' and row.symbol == 'AAPL' for row in history)

    # mock 行情不写入 relay_outbox
    broken_mock = evaluate_defense_lines('MSFT', '1d', candles, live_price=base.yellow_break_price * 0.95, source='mock')
    ev_mock = DefenseLineEvent(event_type='BROKEN_YELLOW', evaluation=broken_mock, triggered_at=datetime.now(UTC))
    assert storage.record_defense_event(ev_mock, cooldown_minutes=60, relay_route=route, now_ts=1_000_000) is True
    assert all(row.symbol != 'MSFT' for row in storage.relay_history(limit=10))


def test_defense_relay_format_and_chart() -> None:
    """验证防线事件格式化与日 K 双线截图渲染。"""
    candles = _make_candles([80.0 + i * 0.6 for i in range(130)])
    base = evaluate_defense_lines('AAPL', '1d', candles, source='yahoo')
    assert base.white_break_price is not None
    ev_eval = evaluate_defense_lines('AAPL', '1d', candles, live_price=base.white_break_price * 0.99, source='yahoo')
    event = DefenseLineEvent(event_type='BROKEN_WHITE', evaluation=ev_eval, triggered_at=datetime.now(UTC))

    msg = format_defense_event(event, 'defense-test-1', {'groupId': 'g1'})
    assert 'AAPL' in msg['title']
    assert '白线(短)' in msg['body'] and '黄线(中)' in msg['body']

    series = CandleSeries(symbol='AAPL', interval='1d', source='yahoo', candles=candles)
    png = render_defense_chart(series, event)
    assert png is not None and png.startswith(b'\x89PNG')


def test_notifications_and_defense_endpoints(tmp_path: Path) -> None:
    """验证通知中心配置读写、防线单股/批量扫描与历史记录 REST 接口。"""
    app = create_app(tmp_path)
    with TestClient(app) as client:
        # 切换为 mock 演示数据源以确保离线测试稳定
        settings = client.get('/api/settings').json()
        settings['data_source'] = 'mock'
        assert client.put('/api/settings', json=settings).status_code == 200

        cfg = client.get('/api/notifications/settings').json()
        assert cfg['defense_lines']['interval'] == '1d'
        cfg['defense_lines']['warn_threshold_pct'] = 2.0
        cfg['defense_lines']['cooldown_minutes'] = 30
        cfg['defense_lines']['scope'] = 'custom'
        cfg['defense_lines']['custom_symbols'] = ['AAPL', 'NVDA']
        saved = client.put('/api/notifications/settings', json=cfg)
        assert saved.status_code == 200
        assert NotificationSettings.model_validate(saved.json()).defense_lines.warn_threshold_pct == 2.0

        single = client.get('/api/defense-lines/AAPL?interval=1d')
        assert single.status_code == 200
        body = single.json()
        assert body['symbol'] == 'AAPL'
        assert body['white_line'] is not None and body['yellow_line'] is not None

        scanned = client.get('/api/defense-lines/scan')
        assert scanned.status_code == 200
        symbols = {item['symbol'] for item in scanned.json()}
        assert symbols == {'AAPL', 'NVDA'}

        history = client.get('/api/notifications/history')
        assert history.status_code == 200
        assert isinstance(history.json(), list)
