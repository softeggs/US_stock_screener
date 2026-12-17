from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

EXTENSION_ORIGIN = 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'
GUI_ORIGIN = 'http://127.0.0.1:5173'


def test_session_logs_rejects_untrusted_origin_and_invalid_fields(tmp_path: Path) -> None:
    app = create_app(tmp_path, allowed_extension_origin=EXTENSION_ORIGIN)
    with TestClient(app) as client:
        rejected = client.post(
            '/api/hsbc/session-logs',
            headers={'origin': 'https://evil.example'},
            json={'event': 'session_expired'},
        )
        assert rejected.status_code == 403

        unknown_event = client.post(
            '/api/hsbc/session-logs',
            headers={'origin': EXTENSION_ORIGIN},
            json={'event': 'hacked_event'},
        )
        assert unknown_event.status_code == 422

        extra_field = client.post(
            '/api/hsbc/session-logs',
            headers={'origin': EXTENSION_ORIGIN},
            json={'event': 'session_expired', 'cookie': 'secret'},
        )
        assert extra_field.status_code == 422


def test_session_logs_persistence_summary_and_backend_hooks(tmp_path: Path) -> None:
    app = create_app(tmp_path, allowed_extension_origin=EXTENSION_ORIGIN)
    with TestClient(app) as client:
        for payload in (
            {
                'event': 'keepalive_clicked',
                'status': 'connected',
                'page': 'holdings',
                'host': 'investments4.personal-banking.hsbc.com.hk',
                'path': '/stb/zh-hk/portfolio',
                'promptKind': 'investment_warning',
                'userTabCount': 2,
                'ownedTabCount': 0,
            },
            {
                'event': 'idle_tab_closed',
                'status': 'connected',
                'page': 'dashboard',
                'host': 'www.hsbc.com.hk',
                'path': '/zh-hk/online/dashboard/',
                'userTabCount': 1,
                'ownedTabCount': 0,
                'diagnostic': 'keep:holdings',
                'reason': 'after_background_check',
            },
            {
                'event': 'session_redirect_detected',
                'status': 'expired',
                'page': 'login',
                'host': 'www.hsbc.com.hk',
                'path': '/zh-hk/auth/',
                'userTabCount': 2,
                'ownedTabCount': 0,
                'diagnostic': 'session_expired',
                'reason': 'tab_redirected_to_auth_or_logoff',
                'tabs': [
                    {
                        'kind': 'login',
                        'host': 'www.hsbc.com.hk',
                        'path': '/zh-hk/auth/',
                        'active': False,
                        'discarded': False,
                        'owned': False,
                    }
                ],
            },
        ):
            res = client.post('/api/hsbc/session-logs', headers={'origin': EXTENSION_ORIGIN}, json=payload)
            assert res.status_code == 200

        with client.websocket_connect('/ws/hsbc-work', headers={'origin': EXTENSION_ORIGIN}) as work:
            assert work.receive_text() == 'trade-preview'
            status_res = client.post(
                '/api/hsbc/status',
                headers={'origin': EXTENSION_ORIGIN},
                json={'status': 'connected', 'page': 'holdings', 'diagnostic': ''},
            )
            assert status_res.status_code == 200

        logs = client.get('/api/hsbc/session-logs?limit=20').json()
        events = [item['event'] for item in logs]
        assert 'session_redirect_detected' in events
        assert 'backend_extension_online' in events
        assert 'backend_status_changed' in events
        assert 'backend_extension_offline' in events

        filtered = client.get('/api/hsbc/session-logs?event=idle_tab_closed').json()
        assert len(filtered) == 1
        assert filtered[0]['diagnostic'] == 'keep:holdings'

        summary = client.get('/api/hsbc/session-logs/summary').json()
        assert summary['disconnect_events'] >= 2
        assert summary['disconnect_by_reason']['tab_redirected_to_auth_or_logoff'] == 1
        assert summary['disconnect_by_user_tab_count']['2'] == 1
        redirect_entry = next(item for item in summary['recent_disconnects'] if item['event'] == 'session_redirect_detected')
        assert len(redirect_entry['preceding_events']) >= 2
        assert any(p['event'] == 'keepalive_clicked' for p in redirect_entry['preceding_events'])
