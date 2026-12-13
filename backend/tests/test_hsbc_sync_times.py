from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_sync_times_track_successful_hsbc_syncs_independently(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/hsbc/sync-times').json() == {'positions': None, 'orders': None}
        position = {'symbol': 'AAPL', 'shares': 1, 'available_shares': 1, 'avg_cost': 100, 'source': 'manual'}
        assert client.put('/api/positions/AAPL', json=position).status_code == 200
        assert client.post('/api/positions/sync', json={'positions': [position], 'replace_all': False}).status_code == 200
        assert client.get('/api/hsbc/sync-times').json()['positions'] is None
        position['source'] = 'hsbc_sync'
        assert client.post('/api/positions/sync', json={'positions': [position], 'replace_all': False}).status_code == 200
        first = client.get('/api/hsbc/sync-times').json()
        assert first['positions'] and first['orders'] is None
        order = {'reference': 'P-1', 'symbol': 'AAPL', 'order_date': '2026-12-11', 'raw_status': '有待執行', 'side': 'BUY', 'order_type': 'LIMIT', 'price': 100, 'ordered_quantity': 1, 'executed_quantity': 0, 'remaining_quantity': 1, 'currency': 'USD'}
        assert client.post('/api/orders/sync', json={'orders': [order]}).status_code == 200
        previous = client.get('/api/hsbc/sync-times').json()
        assert previous['orders'] and previous['positions'] == first['positions']
        assert client.post('/api/orders/sync', json={'orders': [{**order, 'raw_status': '未知'}]}).status_code == 422
        assert client.get('/api/hsbc/sync-times').json() == previous
        assert client.post('/api/orders/sync', json={'orders': [order]}).json()['unchanged'] == 1
        assert client.get('/api/hsbc/sync-times').json()['orders'] >= previous['orders']
