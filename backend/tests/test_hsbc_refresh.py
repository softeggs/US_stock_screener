from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_refresh_request_requires_trusted_origins_and_is_claimed_once(tmp_path: Path) -> None:
    gui = {'Origin': 'http://127.0.0.1:5173'}
    extension = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/hsbc/refresh/orders').status_code == 403
        request = client.post('/api/hsbc/refresh/orders', headers=gui).json()
        assert client.post('/api/hsbc/refresh/orders', headers=gui).json()['id'] == request['id']
        assert client.post('/api/hsbc/refresh-claim', headers=gui).status_code == 403
        assert client.post('/api/hsbc/refresh-claim', headers=extension).json()['id'] == request['id']
        assert client.post('/api/hsbc/refresh-claim', headers=extension).json() is None
        result_url = f"/api/hsbc/refresh/{request['id']}/result"
        assert client.post(result_url, headers=extension, json={'ok': True, 'message': '完成'}).status_code == 200
        assert client.get(f"/api/hsbc/refresh/{request['id']}").json()['status'] == 'done'
        assert client.post(result_url, headers=extension, json={'ok': True}).status_code == 409
