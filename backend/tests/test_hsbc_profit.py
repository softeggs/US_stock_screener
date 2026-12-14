from decimal import Decimal

from app.hsbc_profit import calculate_realized
from app.hsbc_profit import ExecutionDetail
from app.hsbc_orders import HsbcOrderInput
from app.storage import Storage
from app.main import create_app
from fastapi.testclient import TestClient


def order(side: str, day: str, quantity: int, price: str, fee: str | None = '0') -> dict:
    return {'symbol': 'ABC', 'side': side, 'executed_quantity': quantity, 'fee_total': fee,
            'executions': [{'date': day, 'quantity': quantity, 'price': price}]}


def test_moving_average_includes_both_sides_fees() -> None:
    orders = [order('BUY', '2026-01-01', 2, '10', '2'), order('BUY', '2026-01-02', 2, '20', '2'),
              order('SELL', '2026-01-03', 2, '30', '1')]
    result = calculate_realized(orders, {'ABC': Decimal(2)})
    assert result['realized'] == 27.0


def test_missing_evidence_never_reports_estimated_profit() -> None:
    buy = order('BUY', '2026-01-01', 2, '10')
    sell = order('SELL', '2026-01-01', 1, '20')
    same_day = calculate_realized([sell, buy], {'ABC': Decimal(1)})
    assert same_day['realized'] == 10
    assert same_day['items'][0]['estimated_order'] is True
    sell['executions'][0]['date'] = '2026-01-02'
    sell['executions'] = []
    assert calculate_realized([buy, sell], {'ABC': Decimal(1)})['realized'] is None
    sell = order('SELL', '2026-01-02', 1, '20')
    assert calculate_realized([buy, sell], {'ABC': Decimal(3)})['realized'] is None
    assert calculate_realized([sell], {'ABC': Decimal(0)})['realized'] is None


def test_limit_fallback_uses_filled_shares_and_prefers_execution_price() -> None:
    buy = {**order('BUY', '2026-01-01', 2, '10'), 'executions': None, 'order_date': '2026-01-01',
           'order_type': 'LIMIT', 'price': 11, 'ordered_quantity': 5}
    sell = {**order('SELL', '2026-01-02', 1, '20'), 'price': 18}
    result = calculate_realized([buy, sell], {'ABC': Decimal(1)})
    assert result['realized'] == 9
    assert result['items'][0]['estimated_price'] is True


def test_trade25_estimates_once_per_order_and_prefers_confirmed_zero() -> None:
    buy = order('BUY', '2026-01-01', 2, '10', None)
    sell = order('SELL', '2026-01-02', 2, '20', None)
    sell['executions'] = [
        {'date': '2026-01-02', 'quantity': 1, 'price': '20'},
        {'date': '2026-01-03', 'quantity': 1, 'price': '20'},
    ]
    result = calculate_realized([buy, sell], {})
    assert result['realized'] == 19.99
    assert result['estimated_fees'] is True
    buy['fee_total'] = '0'
    sell['fee_total'] = '0'
    result = calculate_realized([buy, sell], {})
    assert result['realized'] == 20
    assert result['estimated_fees'] is False


def test_stored_details_require_matching_order_and_complete_fees(tmp_path) -> None:
    storage = Storage(tmp_path / 'test.db')
    storage.initialize()
    storage.upsert_orders([HsbcOrderInput(reference='P-1', symbol='ABC', order_date='2026-01-01', raw_status='全部執行', side='BUY', order_type='LIMIT', price=11, ordered_quantity=2, executed_quantity=2, remaining_quantity=0)])
    detail = ExecutionDetail(reference='P-1', symbol='ABC', executions=[{'date': '2026-01-01', 'quantity': '2', 'price': '10'}], fee_total='1', fees_complete=False)
    storage.save_execution_detail(detail)
    assert storage.realized_profit()['realized'] is None
    detail.fees_complete = True
    storage.save_execution_detail(detail)
    assert storage.realized_profit()['items'][0]['reason'] == '成交记录与当前持仓数量不一致'


def test_profit_api_requires_extension_and_checks_order_identity(tmp_path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        payload = {'reference': 'missing', 'symbol': 'ABC', 'executions': [{'date': '2026-01-01', 'quantity': 1, 'price': 10}], 'fee_total': 0, 'fees_complete': True}
        assert client.post('/api/orders/execution-detail', json=payload).status_code == 403
        assert client.post('/api/orders/execution-detail', json=payload, headers={'origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}).status_code == 422
        assert client.get('/api/orders/profit').json()['realized'] is None
