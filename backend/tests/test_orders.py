import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

from app.main import create_app
from app.hsbc_orders import classify_status, parse_hsbc_orders


def sample(status: str = '部分執行') -> dict:
    return {
        'reference': 'P-10001', 'symbol': 'AAPL', 'order_date': '2026-12-10',
        'raw_status': status, 'side': 'BUY', 'order_type': 'LIMIT', 'price': '195.50',
        'ordered_quantity': '10', 'executed_quantity': '4', 'remaining_quantity': '6', 'currency': 'USD',
    }


@pytest.mark.parametrize(('raw', 'expected'), [
    ('全部執行', 'filled'), ('有待處理', 'pending'), ('有待執行', 'pending'),
    ('有待取消', 'pending'), ('部份執行', 'pending'), ('全部取消', 'invalid'),
    ('部份取消', 'invalid'), ('未能執行', 'invalid'),
])
def test_status_mapping(raw: str, expected: str) -> None:
    assert classify_status(raw) == expected


def test_parser_rejects_unknown_and_missing_ids() -> None:
    with pytest.raises(ValueError, match='未知交易狀態'):
        parse_hsbc_orders([sample('新狀態')])
    item = sample()
    item.pop('reference')
    with pytest.raises(ValidationError):
        parse_hsbc_orders([item])


def test_database_upsert_is_idempotent_and_summary_uses_quantities(tmp_path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        row = sample()
        result = client.post('/api/orders/sync', json={'orders': [row]}).json()
        assert result == {'inserted': 1, 'updated': 0, 'unchanged': 0, 'total': 1}
        assert client.post('/api/orders/sync', json={'orders': [row]}).json()['unchanged'] == 1
        updated = {**row, 'raw_status': '全部執行', 'executed_quantity': '10', 'remaining_quantity': '0'}
        result = client.post('/api/orders/sync', json={'orders': [updated]}).json()
        assert result['updated'] == 1
        orders = client.get('/api/orders?category=filled').json()
        assert len(orders) == 1 and orders[0]['executed_quantity'] == 10
        summary = client.get('/api/orders/summary').json()
        assert summary == [{'symbol': 'AAPL', 'side': 'BUY', 'order_count': 1, 'ordered_amount': 1955.0, 'executed_amount': 1955.0, 'remaining_quantity': 0.0}]


def test_invalid_batch_is_rejected_without_partial_write(tmp_path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        good = sample()
        bad = {**sample(), 'reference': 'P-10002', 'raw_status': 'unmapped'}
        response = client.post('/api/orders/sync', json={'orders': [good, bad]})
        assert response.status_code == 422
        assert client.get('/api/orders').json() == []


def test_order_filters_and_category_summary(tmp_path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        rows = [
            {**sample('全部執行'), 'executed_quantity': '10', 'remaining_quantity': '0'},
            {**sample('全部取消'), 'reference': 'P-10002', 'side': 'SELL', 'symbol': 'NVDA',
             'executed_quantity': '0', 'remaining_quantity': '0'},
        ]
        assert client.post('/api/orders/sync', json={'orders': rows}).status_code == 200
        assert len(client.get('/api/orders?symbol=aapl&side=BUY&date_from=2026-12-10').json()) == 1
        assert len(client.get('/api/orders?category=invalid').json()) == 1
        summaries = client.get('/api/orders/summary?category=invalid').json()
        assert [(item['symbol'], item['side'], item['order_count']) for item in summaries] == [('NVDA', 'SELL', 1)]
        assert client.get('/api/orders?category=bad').status_code == 422
