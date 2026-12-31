from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest

from app.main import create_app
from app.hsbc_trade_preview import TradePreviewDraft, TradePreviewQueue


def test_preview_request_is_restricted_and_claimed_once(tmp_path) -> None:
    draft = {'symbol': 'AAPL', 'side': 'BUY', 'price': '100.125', 'quantity': 1}
    gui = {'Origin': 'http://127.0.0.1:5173'}
    extension = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    with TestClient(create_app(tmp_path)) as client:
        client.put('/api/positions/AAPL', json={'symbol': 'AAPL', 'shares': 1, 'avg_cost': 100})
        assert client.post('/api/hsbc/trade-preview', json=draft).status_code == 403
        assert client.post('/api/hsbc/trade-preview', json=draft, headers=gui).status_code == 409
        assert client.get('/api/hsbc/trade-submissions').json() == []
        assert client.post('/api/hsbc/status', headers=extension, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
        created = client.post('/api/hsbc/trade-preview', json=draft, headers=gui)
        assert created.status_code == 200
        assert client.get('/api/hsbc/trade-submissions').json()[0]['status'] == 'waiting'
        assert client.post('/api/hsbc/trade-preview', json=draft, headers=gui).status_code == 409
        assert client.post('/api/hsbc/trade-preview-claim', headers=gui).status_code == 403
        claimed = client.post('/api/hsbc/trade-preview-claim', headers=extension).json()
        assert claimed['id'] == created.json()['id']
        assert claimed['draft']['auto_confirm'] is False
        assert client.post('/api/hsbc/trade-preview-claim', headers=extension).json() is None
        result_url = f"/api/hsbc/trade-preview/{created.json()['id']}/result"
        assert client.post(result_url, json={'status': 'ready'}, headers=extension).status_code == 200
        assert client.post(result_url, json={'status': 'ready'}, headers=extension).status_code == 409
        assert client.get(f"/api/hsbc/trade-preview/{created.json()['id']}").json()['status'] == 'ready'
        assert client.post(result_url, json={'status': 'submitted'}, headers=gui).status_code == 403
        assert client.post(result_url, json={'status': 'submitted'}, headers=extension).status_code == 200
        assert client.get(f"/api/hsbc/trade-preview/{created.json()['id']}").json()['status'] == 'submitted'
        assert client.get('/api/hsbc/trade-submissions').json() == []
        assert client.post(result_url, json={'status': 'submitted'}, headers=extension).status_code == 409


def test_preview_rejects_invalid_drafts_and_expired_requests(tmp_path, monkeypatch) -> None:
    gui = {'Origin': 'http://127.0.0.1:5173'}
    with TestClient(create_app(tmp_path)) as client:
        client.put('/api/positions/AAPL', json={'symbol': 'AAPL', 'shares': 1, 'available_shares': 1, 'avg_cost': 100})
        base = {'symbol': 'AAPL', 'side': 'SELL', 'price': '10.000', 'quantity': 1}
        assert client.post('/api/hsbc/trade-preview', json={**base, 'quantity': 2}, headers=gui).status_code == 400
        assert client.post('/api/hsbc/trade-preview', json={**base, 'price': '-1'}, headers=gui).status_code == 422
        assert client.post('/api/hsbc/trade-preview', json={**base, 'symbol': 'MSFT'}, headers=gui).status_code == 400
        assert client.post('/api/hsbc/trade-preview', json={**base, 'auto_confirm': 'true'}, headers=gui).status_code == 422
    now = [100.0]
    monkeypatch.setattr('app.hsbc_trade_preview.monotonic', lambda: now[0])
    queue = TradePreviewQueue()
    item = queue.create(TradePreviewDraft(**base))
    now[0] += 121
    assert queue.claim() is None
    assert queue.status(item['id'])['status'] == 'expired'
    assert queue.submissions()[0]['status'] == 'expired'
    assert not queue.finish(item['id'], 'ready', '')


def test_ready_request_survives_a_later_preview() -> None:
    queue = TradePreviewQueue()
    draft = TradePreviewDraft(symbol='AAPL', side='BUY', price='10', quantity=1)
    first = queue.create(draft)
    assert queue.claim()['id'] == first['id']
    assert queue.finish(first['id'], 'ready', '')
    second = queue.create(draft)
    assert second['id'] != first['id']
    assert queue.finish(first['id'], 'submitted', '')
    assert queue.status(first['id'])['status'] == 'submitted'


def test_preview_request_wakes_only_authorized_extension(tmp_path) -> None:
    extension = {'origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    with TestClient(create_app(tmp_path)) as client:
        client.put('/api/positions/AAPL', json={'symbol': 'AAPL', 'shares': 1, 'avg_cost': 100})
        assert client.post('/api/hsbc/status', headers=extension, json={'status': 'connected', 'page': 'holdings'}).status_code == 200
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/ws/hsbc-work', headers={'origin': 'https://example.com'}):
                pass
        with client.websocket_connect('/ws/hsbc-work', headers=extension) as socket:
            assert socket.receive_text() == 'trade-preview'
            result = client.post('/api/hsbc/trade-preview', headers={'origin': 'http://127.0.0.1:5173'},
                                 json={'symbol': 'AAPL', 'side': 'BUY', 'price': '10', 'quantity': 1})
            assert result.status_code == 200
            assert socket.receive_text() == 'trade-preview'
            assert client.post('/api/hsbc/trade-preview-claim', headers=extension).json()['id'] == result.json()['id']
            assert client.post('/api/hsbc/trade-preview-claim', headers=extension).json() is None


def test_delayed_receipt_stays_visible_and_can_still_arrive(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr('app.hsbc_trade_preview.monotonic', lambda: now[0])
    queue = TradePreviewQueue()
    draft = TradePreviewDraft(symbol='AAPL', side='BUY', price='10', quantity=1)
    item = queue.create(draft)
    assert queue.claim()['id'] == item['id']
    assert queue.finish(item['id'], 'ready', '')
    now[0] += 121
    assert queue.submissions()[0]['receipt_delayed'] is True
    assert queue.finish(item['id'], 'submitted', '')
    assert queue.submissions() == []


def test_dismiss_failed_or_blocked_submission(tmp_path) -> None:
    draft = {'symbol': 'AAPL', 'side': 'BUY', 'price': '100.000', 'quantity': 1}
    gui = {'Origin': 'http://127.0.0.1:5173'}
    extension = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    with TestClient(create_app(tmp_path)) as client:
        client.put('/api/positions/AAPL', json={'symbol': 'AAPL', 'shares': 1, 'avg_cost': 100})
        assert client.post('/api/hsbc/status', headers=extension, json={'status': 'connected', 'page': 'holdings'}).status_code == 200

        # 阻塞中的 waiting 记录可手动移除，并解除新预览创建的 409 阻塞。
        blocked = client.post('/api/hsbc/trade-preview', json=draft, headers=gui)
        assert blocked.status_code == 200
        blocked_id = blocked.json()['id']
        assert client.delete(f'/api/hsbc/trade-submissions/{blocked_id}').status_code == 403
        deleted = client.delete(f'/api/hsbc/trade-submissions/{blocked_id}', headers=gui)
        assert deleted.status_code == 200 and deleted.json() == {'ok': True}
        assert client.get('/api/hsbc/trade-submissions').json() == []

        # 出错的 failed 记录可移除，重复移除返回 404。
        failed = client.post('/api/hsbc/trade-preview', json=draft, headers=gui)
        assert failed.status_code == 200
        failed_id = failed.json()['id']
        assert client.post('/api/hsbc/trade-preview-claim', headers=extension).json()['id'] == failed_id
        assert client.post(f'/api/hsbc/trade-preview/{failed_id}/result', json={'status': 'failed', 'message': 'err'}, headers=extension).status_code == 200
        assert client.delete(f'/api/hsbc/trade-submissions/{failed_id}', headers=gui).status_code == 200
        assert client.delete(f'/api/hsbc/trade-submissions/{failed_id}', headers=gui).status_code == 404

        # 已 submitted 的记录不允许通过删除接口移除。
        done = client.post('/api/hsbc/trade-preview', json=draft, headers=gui)
        assert done.status_code == 200
        done_id = done.json()['id']
        assert client.post('/api/hsbc/trade-preview-claim', headers=extension).json()['id'] == done_id
        assert client.post(f'/api/hsbc/trade-preview/{done_id}/result', json={'status': 'ready'}, headers=extension).status_code == 200
        assert client.post(f'/api/hsbc/trade-preview/{done_id}/result', json={'status': 'submitted'}, headers=extension).status_code == 200
        assert client.delete(f'/api/hsbc/trade-submissions/{done_id}', headers=gui).status_code == 404


def test_buy_preview_without_position_uses_watchlist_entry(tmp_path) -> None:
    gui = {'Origin': 'http://127.0.0.1:5173'}
    extension = {'Origin': 'chrome-extension://bdolcdlhpcpdleianjbchhoncgfoidgc'}
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/hsbc/status', headers=extension, json={'status': 'connected', 'page': 'holdings'}).status_code == 200

        # 空持仓卖出仍被拒绝。
        sell_no_pos = client.post('/api/hsbc/trade-preview', json={'symbol': 'NVDA', 'side': 'SELL', 'price': '120.000', 'quantity': 1}, headers=gui)
        assert sell_no_pos.status_code == 400

        # 空持仓买入允许创建，并标记走汇丰自选窗口（watchlist）。
        buy_no_pos = client.post('/api/hsbc/trade-preview', json={'symbol': 'NVDA', 'side': 'BUY', 'price': '120.000', 'quantity': 1}, headers=gui)
        assert buy_no_pos.status_code == 200
        assert buy_no_pos.json()['entry'] == 'watchlist'
        buy_id = buy_no_pos.json()['id']
        claimed = client.post('/api/hsbc/trade-preview-claim', headers=extension).json()
        assert claimed['entry'] == 'watchlist'
        assert client.delete(f'/api/hsbc/trade-submissions/{buy_id}', headers=gui).status_code == 200

        # 已清仓（shares == 0）同样禁止卖出，买入走 watchlist。
        client.put('/api/positions/AMD', json={'symbol': 'AMD', 'shares': 0, 'available_shares': 0, 'avg_cost': 100})
        assert client.post('/api/hsbc/trade-preview', json={'symbol': 'AMD', 'side': 'SELL', 'price': '100.000', 'quantity': 1}, headers=gui).status_code == 400
        buy_zero = client.post('/api/hsbc/trade-preview', json={'symbol': 'AMD', 'side': 'BUY', 'price': '100.000', 'quantity': 1}, headers=gui)
        assert buy_zero.status_code == 200 and buy_zero.json()['entry'] == 'watchlist'
        assert client.delete(f"/api/hsbc/trade-submissions/{buy_zero.json()['id']}", headers=gui).status_code == 200

        # 有正持仓时买入仍走 portfolio。
        client.put('/api/positions/AAPL', json={'symbol': 'AAPL', 'shares': 2, 'available_shares': 2, 'avg_cost': 150})
        buy_held = client.post('/api/hsbc/trade-preview', json={'symbol': 'AAPL', 'side': 'BUY', 'price': '150.000', 'quantity': 1}, headers=gui)
        assert buy_held.status_code == 200 and buy_held.json()['entry'] == 'portfolio'
