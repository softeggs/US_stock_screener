from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import market_data
from app.main import create_app

NOW = 1_735_689_600


@pytest.fixture
def api(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path, clock=lambda: NOW)) as client:
        settings = client.get('/api/settings').json()
        response = client.put('/api/settings', json={**settings, 'data_source': 'mock', 'refresh_interval_sec': 1})
        assert response.status_code == 200
        yield client


def test_health_and_settings(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/health').json() == {'status': 'ok'}
        defaults = client.get('/api/settings').json()
        assert defaults == {'proxy_url': 'http://127.0.0.1:7890', 'finnhub_api_key': '', 'data_source': 'auto',
                            'refresh_interval_sec': 3, 'color_scheme': 'us', 'hsbc_commission_min': 18.0,
                            'hsbc_trade25_enabled': False, 'hsbc_trade25_remaining_usd': 32000.0}
        saved = {**defaults, 'proxy_url': '', 'finnhub_api_key': 'local-key', 'color_scheme': 'cn',
                 'hsbc_trade25_enabled': True, 'hsbc_trade25_remaining_usd': 12300.0}
        assert client.put('/api/settings', json=saved).json() == saved
        assert client.put('/api/settings', json={**saved, 'refresh_interval_sec': 0}).status_code == 422
        assert client.put('/api/settings', json={**saved, 'hsbc_trade25_remaining_usd': -1}).status_code == 422
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/settings').json() == saved


def test_watchlist(api: TestClient) -> None:
    assert [item['symbol'] for item in api.get('/api/watchlist').json()] == ['AAPL', 'NVDA', 'MSFT', 'TSLA', 'QQQ', 'SPY']
    assert api.post('/api/watchlist', json={'symbol': ' amzn '}).json() == {'symbol': 'AMZN'}
    assert api.post('/api/watchlist', json={'symbol': 'AMZN'}).status_code == 201
    assert [i['symbol'] for i in api.get('/api/watchlist').json()].count('AMZN') == 1
    assert api.post('/api/watchlist', json={'symbol': 'a/b'}).status_code == 422
    assert api.delete('/api/watchlist/amzn').status_code == 204
    assert api.delete('/api/watchlist/AMZN').status_code == 404


def test_quotes(api: TestClient) -> None:
    first = api.get('/api/quote/aapl').json()
    assert first['source'] == 'mock' and first['symbol'] == 'AAPL'
    assert first['price'] == market_data.mock_quote('AAPL', NOW).price
    assert first['bid'] < first['price'] < first['ask']
    assert first['updated_at'] == '2025-01-01T00:00:00Z'
    batch = api.get('/api/quotes', params={'symbols': 'AAPL,nvda,AAPL'}).json()
    assert [quote['symbol'] for quote in batch] == ['AAPL', 'NVDA']
    assert batch[0] == first
    assert api.get('/api/quotes').json() == []
    assert api.get('/api/quotes', params={'symbols': 'AAPL,?'}).status_code == 422


@pytest.mark.parametrize(('interval', 'step'), [('1m', 60), ('5m', 300), ('15m', 900), ('1h', 3600), ('1d', 86400)])
def test_candles(api: TestClient, interval: str, step: int) -> None:
    response = api.get(f'/api/candles/AAPL?interval={interval}')
    assert response.status_code == 200
    data = response.json()
    assert data['source'] == 'mock' and data['interval'] == interval
    bars = data['candles']
    assert len(bars) >= 120 and bars[-1]['close'] == api.get('/api/quote/AAPL').json()['price']
    assert all(b['time'] - a['time'] == step for a, b in zip(bars, bars[1:]))
    assert all(b['low'] <= min(b['open'], b['close']) <= max(b['open'], b['close']) <= b['high'] for b in bars)
    assert api.get('/api/candles/AAPL?interval=3m').status_code == 422


def test_alerts_and_socket(api: TestClient) -> None:
    assert api.get('/api/alerts').json() == []
    alert = api.post('/api/alerts', json={'symbol': 'AMD', 'condition': 'above', 'target_price': 1, 'note': '非自选标的'}).json()
    assert not alert['triggered']
    with api.websocket_connect('/ws/quotes', headers={'origin': 'http://localhost:5173'}) as socket:
        message = socket.receive_json()
        assert len(message['quotes']) == 6
        assert message['alerts'][0]['alert']['triggered']
        assert message['alerts'][0]['quote']['symbol'] == 'AMD'
        assert socket.receive_json()['alerts'] == []
    assert api.get('/api/alerts').json()[0]['triggered']
    assert not api.post(f"/api/alerts/{alert['id']}/reset").json()['triggered']
    assert api.delete(f"/api/alerts/{alert['id']}").status_code == 204
    assert api.post(f"/api/alerts/{alert['id']}/reset").status_code == 404
    assert api.get('/api/alerts').json() == []


def test_trade_plans(api: TestClient) -> None:
    payload = {'symbol': 'AAPL', 'side': 'BUY', 'order_type': 'LIMIT', 'price': 215, 'shares': 4,
               'stop_loss': 210, 'take_profit': 230, 'note': '开盘复核'}
    response = api.post('/api/trade-plans', json=payload)
    assert response.status_code == 201
    plan = response.json()
    assert all(plan[key] == value for key, value in payload.items())
    assert api.get('/api/trade-plans').json() == [plan]
    assert api.post('/api/trade-plans', json={**payload, 'shares': 0}).status_code == 422
    assert api.delete(f"/api/trade-plans/{plan['id']}").status_code == 204
    assert api.get('/api/trade-plans').json() == []


def test_upstream_priority_and_fallback(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    unavailable = False

    def upstream(request: httpx.Request) -> httpx.Response:
        if unavailable:
            return httpx.Response(503)
        if request.url.host == 'finnhub.io':
            assert request.headers['X-Finnhub-Token'] == 'test'
            return httpx.Response(200, json={'c': 202, 'pc': 198, 't': NOW})
        if '/finance/quote' in request.url.path:
            return httpx.Response(401)
        return httpx.Response(200, json={'chart': {'result': [{'meta': {'regularMarketPrice': 200},
            'timestamp': [NOW - 300, NOW], 'indicators': {'quote': [{'open': [198, 199], 'high': [200, 201],
            'low': [196, 197], 'close': [198, 200], 'volume': [10, 20]}]}}]}})

    monkeypatch.setattr(market_data, 'client', lambda _: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    assert api.post('/api/settings/test-proxy', json={'proxy_url': ''}).json()['ok']
    assert not api.post('/api/settings/test-proxy', json={'proxy_url': 'invalid'}).json()['ok']
    config = api.get('/api/settings').json()
    api.put('/api/settings', json={**config, 'data_source': 'auto', 'finnhub_api_key': 'test'})
    quote = api.get('/api/quote/AAPL').json()
    assert (quote['price'], quote['source'], quote['bid']) == (202, 'finnhub', None)
    assert api.get('/api/candles/AAPL').json()['source'] == 'yahoo'
    api.put('/api/settings', json={**config, 'data_source': 'yahoo'})
    yahoo = api.get('/api/quote/AAPL').json()
    assert (yahoo['prev_close'], yahoo['open'], yahoo['volume']) == (198, 199, 20)
    unavailable = True
    assert api.get('/api/quote/MSFT').json()['source'] == 'mock'
    assert api.get('/api/candles/MSFT').json()['source'] == 'mock'
    assert not api.post('/api/settings/test-proxy', json={'proxy_url': ''}).json()['ok']
