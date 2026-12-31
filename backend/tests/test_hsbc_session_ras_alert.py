"""汇丰北京时间 00:00~美股收盘掉线监控与 00:00 主动登录检查 Ras 通知测试。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from time import sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.config import SettingsStore
from app.hsbc_status import BEIJING, is_hsbc_midnight_check_window, is_hsbc_overnight_watch_window
from app.main import create_app
from app.ras_relay import RelayPublisher, RelayTargets, format_hsbc_session_event
from app.storage import Storage

EXT_ORIGIN = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}


def _bjt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=BEIJING)


def _setup_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RelayTargets:
    targets = RelayTargets(group_id=uuid4())
    (tmp_path / 'ras-relay.json').write_text(targets.model_dump_json(), encoding='utf-8')
    monkeypatch.setattr('app.main.credential', lambda: 'a' * 43)
    return targets


def test_watch_window_respects_dst_and_trading_days() -> None:
    # 冬令时（2026-12）：美东周一~周五对应北京周二~周六 00:00~04:59，05:00 收盘。
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 22, 0, 0)) is True   # 周二 00:00
    assert is_hsbc_midnight_check_window(_bjt(2026, 12, 22, 0, 5)) is True
    assert is_hsbc_midnight_check_window(_bjt(2026, 12, 22, 0, 10)) is False
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 22, 4, 59)) is True
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 22, 5, 0)) is False
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 26, 0, 0)) is True   # 周六凌晨（美东周五）
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 27, 0, 0)) is False  # 周日凌晨（美东周六）
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 28, 0, 0)) is False  # 周一凌晨（美东周日）
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 22, 12, 0)) is False
    assert is_hsbc_overnight_watch_window(_bjt(2026, 12, 22, 23, 59)) is False

    # 夏令时（2026-07）：美东 16:00 对应北京 04:00 收盘。
    assert is_hsbc_overnight_watch_window(_bjt(2026, 7, 14, 0, 0)) is True    # 周二 00:00
    assert is_hsbc_overnight_watch_window(_bjt(2026, 7, 14, 3, 59)) is True
    assert is_hsbc_overnight_watch_window(_bjt(2026, 7, 14, 4, 0)) is False


def test_connected_to_expired_queues_ras_alert_only_in_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_relay(tmp_path, monkeypatch)
    # 周二北京 01:00（冬令时盘中监控窗口内）
    now = [_bjt(2026, 12, 22, 1, 0).timestamp()]
    app = create_app(tmp_path, clock=lambda: now[0], hsbc_monitor_interval_sec=60.0)
    with TestClient(app) as client:
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'expired', 'page': 'login', 'diagnostic': 'session_expired'}).status_code == 200
        # 同次掉线重复上报 expired 不重复通知。
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'expired', 'page': 'login'}).status_code == 200
        history = client.get('/api/notifications/history').json()
        hsbc_rows = [r for r in history if r['kind'] == 'hsbc_session']
        assert len(hsbc_rows) == 1
        assert hsbc_rows[0]['symbol'] == 'HSBC'

        # 冷却期内重新登录再掉线不重复刷屏；过 180 秒后再次掉线可继续通知。
        now[0] += 181
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'expired', 'page': 'login'}).status_code == 200
        hsbc_rows = [r for r in client.get('/api/notifications/history').json() if r['kind'] == 'hsbc_session']
        assert len(hsbc_rows) == 2

        # 窗口外（北京 10:00）由已登录变为过期不发 Ras。
        now[0] = _bjt(2026, 12, 22, 10, 0).timestamp()
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
        assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'expired', 'page': 'login'}).status_code == 200
        hsbc_rows = [r for r in client.get('/api/notifications/history').json() if r['kind'] == 'hsbc_session']
        assert len(hsbc_rows) == 2


def test_midnight_check_notifies_once_when_not_logged_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_relay(tmp_path, monkeypatch)
    now = [_bjt(2026, 12, 22, 0, 0).timestamp()]
    app = create_app(tmp_path, clock=lambda: now[0], hsbc_monitor_interval_sec=0.05, hsbc_check_wait_sec=0.01)
    with TestClient(app) as client:
        sleep(0.15)
        hsbc_rows = [r for r in client.get('/api/notifications/history').json() if r['kind'] == 'hsbc_session']
        assert len(hsbc_rows) == 1
        assert hsbc_rows[0]['id'] == 'hsbc-midnight-2026-12-22'
        # 同一北京日期不会重复触发。
        sleep(0.12)
        hsbc_rows = [r for r in client.get('/api/notifications/history').json() if r['kind'] == 'hsbc_session']
        assert len(hsbc_rows) == 1


def test_midnight_check_skips_alert_when_already_logged_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_relay(tmp_path, monkeypatch)
    # 先在 23:59:59 完成扩展连接与已登录上报，再推进到 00:00 触发检查。
    now = [_bjt(2026, 12, 22, 23, 59).timestamp()]
    app = create_app(tmp_path, clock=lambda: now[0], hsbc_monitor_interval_sec=0.05, hsbc_check_wait_sec=0.05)
    with TestClient(app) as client:
        with client.websocket_connect('/ws/hsbc-work', headers={'origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}) as ws:
            assert ws.receive_text() == 'trade-preview'
            assert client.post('/api/hsbc/status', headers=EXT_ORIGIN, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
            now[0] = _bjt(2026, 12, 23, 0, 0).timestamp()
            sleep(0.25)
            assert ws.receive_text() == 'check-status'
            hsbc_rows = [r for r in client.get('/api/notifications/history').json() if r['kind'] == 'hsbc_session']
            assert hsbc_rows == []


def test_relay_formats_hsbc_session_payload(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 'screener.db')
    storage.initialize()
    route = {'groupId': str(uuid4())}
    expired_payload = format_hsbc_session_event(
        {'event_type': 'session_expired', 'checked_at_bjt': '2026-12-22 01:23:45', 'detail': 'session_expired'},
        'hsbc-expired-1',
        route,
    )
    assert expired_payload['title'] == '汇丰会话已过期，需要重新登录'
    assert '已登录 → 需要再次登录' in expired_payload['body']

    storage.record_hsbc_session_alert(
        event_id='hsbc-midnight-2026-12-22',
        event_type='midnight_not_logged_in',
        summary='00:00 登录检查未登录',
        payload_dict={'checked_at_bjt': '2026-12-22 00:00:02', 'detail': '浏览器扩展未连接'},
        relay_route=route,
        now_ts=1797868802,
    )
    row = storage.relay_due(1797868805)[0]
    relay = RelayPublisher(RelayTargets(group_id=uuid4()), 'a' * 43, storage, lambda *_: None, lambda: SettingsStore(tmp_path / 'settings.json').load())  # type: ignore[arg-type]
    built = asyncio.run(relay.payload(row))
    assert built['title'] == '汇丰 00:00 登录检查：当前未登录'
    assert '浏览器扩展未连接' in built['body']
