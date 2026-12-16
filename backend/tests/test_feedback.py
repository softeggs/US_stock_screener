from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.ras_relay import RelayPublisher


def test_manual_confirmation_retries_and_polls_by_message_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = str(uuid4())
    device = str(uuid4())
    message = str(uuid4())
    (tmp_path / 'ras-relay.json').write_text(
        f'{{"group_id":"{group}","device_ids":["{device}"]}}', encoding='utf-8',
    )
    monkeypatch.setenv('RAS_NOTIFY_APP_TOKEN', 't' * 43)
    calls: list[tuple[str, dict[str, Any]]] = []
    should_timeout = True

    async def request(self: RelayPublisher, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal should_timeout
        calls.append((endpoint, payload))
        if endpoint == 'feedback-targets':
            return {'targets': [{'id': device, 'name': 'test iPhone', 'pushEnabled': False}]}
        if endpoint == 'feedback-messages':
            if should_timeout:
                should_timeout = False
                raise httpx.ReadTimeout('fixture timeout')
            return {'id': message, 'feedback': True}
        assert endpoint == 'feedback' and payload == {'id': message}
        return {'id': message, 'status': 'answered', 'replies': [{'deviceId': device, 'optionId': 'option-1'}]}

    monkeypatch.setattr(RelayPublisher, 'feedback_request', request)
    allowed = {'Origin': 'http://127.0.0.1:5173'}
    with TestClient(create_app(tmp_path)) as client:
        route = '/api/relay/confirmations'
        assert client.get('/api/relay/feedback-targets').json()['targets'][0]['id'] == device
        draft = {'id': str(uuid4()), 'question': '继续观察？', 'mode': 'choice',
                 'options': ['继续', '结束'], 'device_ids': [device]}
        assert client.post(route, json=draft).status_code == 403
        assert client.post(route, json={**draft, 'device_ids': [str(uuid4())]}, headers=allowed).status_code == 403
        assert client.post(route, json=draft, headers=allowed).status_code == 502
        assert client.get(route).json()[0]['relay_id'] is None
        assert client.post(route, json={**draft, 'question': '不同的问题'}, headers=allowed).status_code == 409
        retry = client.post(f'{route}/{draft["id"]}/retry', headers=allowed)
        assert retry.status_code == 200
        assert retry.json()['relay_id'] == message
        assert calls[1] == calls[2]
        assert client.get(f'{route}/{draft["id"]}').json()['replies'][0]['optionId'] == 'option-1'
        next_round = {'id': str(uuid4()), 'previous_id': draft['id'], 'question': '填写观察条件',
                      'mode': 'text', 'device_ids': [device]}
        assert client.post(route, json=next_round, headers=allowed).json()['round'] == 2
        assert calls[-1][1]['feedback']['taskId'] == draft['id']
