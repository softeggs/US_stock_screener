from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

EXTENSION_ORIGIN = 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'


def test_status_defaults_unknown_and_expires_after_three_minutes(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    app = create_app(tmp_path, clock=lambda: now[0].timestamp(), allowed_extension_origin=EXTENSION_ORIGIN)
    with TestClient(app) as client:
        initial = client.get('/api/hsbc/status').json()
        assert initial['status'] == 'unknown'
        assert initial['stale'] is True
        assert initial['checked_at'] is None

        response = client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'connected', 'page': 'holdings', 'diagnostic': ''},
        )
        assert response.status_code == 200
        assert client.get('/api/hsbc/status').json()['status'] == 'connected'

        now[0] = now[0].replace(minute=3, second=1)
        stale = client.get('/api/hsbc/status').json()
        assert stale['status'] == 'unknown'
        assert stale['stale'] is True
        assert stale['checked_at'] == '2026-01-01T00:00:00Z'


def test_status_report_accepts_expired_but_rejects_invalid_or_untrusted_origin(tmp_path: Path) -> None:
    app = create_app(tmp_path, allowed_extension_origin=EXTENSION_ORIGIN)
    with TestClient(app) as client:
        rejected = client.post(
            '/api/hsbc/status',
            headers={'origin': 'https://evil.example'},
            json={'status': 'expired', 'page': 'login', 'diagnostic': 'session_expired'},
        )
        assert rejected.status_code == 403

        invalid = client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'online', 'page': 'login', 'diagnostic': ''},
        )
        assert invalid.status_code == 422

        expired = client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'expired', 'page': 'login', 'diagnostic': 'session_expired'},
        )
        assert expired.status_code == 200
        assert expired.json()['status'] == 'expired'


def test_status_change_is_pushed_immediately_without_polling(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, allowed_extension_origin=EXTENSION_ORIGIN)) as client:
        with client.websocket_connect('/ws/hsbc-status', headers={'origin': 'http://127.0.0.1:5173'}) as socket:
            assert socket.receive_json()['status'] == 'unknown'
            response = client.post('/api/hsbc/status', headers={'origin': EXTENSION_ORIGIN},
                                   json={'status': 'connected', 'page': 'other', 'diagnostic': 'dashboard_authenticated'})
            assert response.status_code == 200
            update = socket.receive_json()
            assert update['status'] == 'connected'
            assert update['page'] == 'other'


def test_extension_reconnect_and_refresh_wakeup_are_independent_of_bank_login(tmp_path: Path) -> None:
    gui = {'origin': 'http://127.0.0.1:5173'}
    with TestClient(create_app(tmp_path)) as client:
        with client.websocket_connect('/ws/hsbc-status', headers=gui) as status:
            assert status.receive_json()['extension_online'] is False
            for _ in range(2):
                with client.websocket_connect('/ws/hsbc-work', headers={'origin': EXTENSION_ORIGIN}) as work:
                    assert work.receive_text() == 'trade-preview'
                    connected = status.receive_json()
                    assert connected['extension_online'] is True
                    assert connected['status'] == 'unknown'
                    work.send_text('ping')
                    assert work.receive_text() == 'pong'
                    assert client.post('/api/hsbc/refresh/positions', headers=gui).status_code == 200
                    assert work.receive_text() == 'trade-preview'
                    report = client.post('/api/hsbc/status', headers={'origin': EXTENSION_ORIGIN},
                                         json={'status': 'connected', 'page': 'holdings'})
                    assert report.status_code == 200
                    assert status.receive_json()['status'] == 'connected'
                disconnected = status.receive_json()
                assert disconnected['extension_online'] is False
                assert disconnected['status'] == 'unknown'


def test_status_report_rejects_disallowed_origin_when_configured(tmp_path: Path) -> None:
    app = create_app(tmp_path, allowed_extension_origin='chrome-extension://approvedextensionid000000000000')
    with TestClient(app) as client:
        response = client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'connected', 'page': 'holdings', 'diagnostic': ''},
        )
        assert response.status_code == 403
    app = create_app(tmp_path, allowed_extension_origin=EXTENSION_ORIGIN)
    with TestClient(app) as client:
        too_long = client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'unknown', 'page': 'other', 'diagnostic': 'x' * 161},
        )
        assert too_long.status_code == 422

        client.post(
            '/api/hsbc/status',
            headers={'origin': EXTENSION_ORIGIN},
            json={'status': 'connected', 'page': 'holdings', 'diagnostic': 'holdings_detected'},
        )
        response = client.get('/api/hsbc/status').json()
        assert set(response) == {'status', 'page', 'checked_at', 'stale', 'diagnostic', 'extension_online'}
        assert 'raw_text' not in response
