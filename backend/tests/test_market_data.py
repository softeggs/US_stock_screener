import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import market_data
from app.main import create_app
from app.schemas import AppSettings, Interval

NOW = 1_735_689_600


class Upstream:
    def __init__(self) -> None:
        self.price = 200
        self.unavailable = False
        self.calls = 0
        self.clients: dict[str, list[httpx.AsyncClient]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.unavailable:
            if request.url.params.get('interval') == '5m':
                return httpx.Response(503)
            raise httpx.ReadTimeout('upstream timed out', request=request)
        if request.url.path.endswith('/finance/quote'):
            return httpx.Response(401)
        return httpx.Response(200, json={'chart': {'result': [{
            'meta': {'regularMarketPrice': self.price, 'regularMarketTime': NOW},
            'timestamp': [NOW],
            'indicators': {'quote': [{'open': [198], 'high': [210], 'low': [195],
                                      'close': [self.price], 'volume': [10]}]},
        }]}})

    def create(self, proxy_url: str) -> httpx.AsyncClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self))
        self.clients.setdefault(proxy_url, []).append(http)
        return http


def test_outage_prefers_last_real_and_retries_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = Upstream()
    monotonic = 0.0
    monkeypatch.setattr(market_data, 'client', upstream.create)
    monkeypatch.setattr(market_data, 'time', SimpleNamespace(monotonic=lambda: monotonic))

    async def scenario() -> None:
        nonlocal monotonic
        market = market_data.MarketData(clock=lambda: NOW)
        live = AppSettings(proxy_url='', data_source='yahoo')
        changed = live.model_copy(update={'proxy_url': 'http://127.0.0.1:8080'})
        explicit_mock = live.model_copy(update={'data_source': 'mock'})
        try:
            quote = await market.quote('AAPL', live)
            bars = await market.candles('AAPL', '5m', live)
            assert quote.source == bars.source == 'yahoo'
            assert quote.price == bars.candles[-1].close == 200

            monotonic = 5.0  # Both fresh-cache entries have expired.
            upstream.unavailable = True
            calls = upstream.calls
            assert await market.quote('AAPL', live) == quote
            assert await market.candles('AAPL', '5m', live) == bars
            assert upstream.calls > calls

            assert (await market.quote('AAPL', explicit_mock)).source == 'mock'
            assert (await market.candles('AAPL', '5m', explicit_mock)).source == 'mock'
            assert await market.quote('AAPL', changed) == quote
            assert await market.candles('AAPL', '5m', changed) == bars

            # A different symbol or interval cannot borrow an unrelated last-real entry.
            assert (await market.quote('MSFT', live)).source == 'mock'
            assert (await market.candles('AAPL', '1m', live)).source == 'mock'

            # Without advancing the cache clock, both kinds of fallback recover on the next call.
            upstream.unavailable = False
            upstream.price = 205
            assert (await market.quote('AAPL', live)).price == 205
            assert (await market.candles('AAPL', '5m', live)).candles[-1].close == 205
            assert (await market.quote('MSFT', live)).price == 205
            assert (await market.candles('AAPL', '1m', live)).source == 'yahoo'
        finally:
            await market.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize(('interval', 'ttl'), [('1m', 4), ('5m', 4), ('15m', 15), ('1h', 15), ('1d', 15)])
def test_cache_ttls(monkeypatch: pytest.MonkeyPatch, interval: Interval, ttl: float) -> None:
    upstream = Upstream()
    monotonic = 0.0
    monkeypatch.setattr(market_data, 'client', upstream.create)
    monkeypatch.setattr(market_data, 'time', SimpleNamespace(monotonic=lambda: monotonic))

    async def scenario() -> None:
        nonlocal monotonic
        market = market_data.MarketData(clock=lambda: NOW)
        live = AppSettings(proxy_url='', data_source='yahoo')
        try:
            assert (await market.quote('AAPL', live)).price == 200
            assert (await market.candles('AAPL', interval, live)).candles[-1].close == 200
            upstream.price = 205
            monotonic = 2.4
            assert (await market.quote('AAPL', live)).price == 200
            monotonic = 2.5
            assert (await market.quote('AAPL', live)).price == 205
            monotonic = ttl - 0.1
            assert (await market.candles('AAPL', interval, live)).candles[-1].close == 200
            monotonic = ttl
            assert (await market.candles('AAPL', interval, live)).candles[-1].close == 205
        finally:
            await market.aclose()

    asyncio.run(scenario())


def test_market_clients_are_reused_per_proxy_and_closed_on_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = Upstream()
    monkeypatch.setattr(market_data, 'client', upstream.create)
    with TestClient(create_app(tmp_path)) as api:
        config = api.get('/api/settings').json()
        for proxy_url in ('', config['proxy_url'], ''):
            assert api.put('/api/settings', json={**config, 'proxy_url': proxy_url}).status_code == 200
            assert api.get('/api/quote/AAPL').json()['source'] == 'yahoo'
            assert api.get('/api/candles/AAPL').json()['source'] == 'yahoo'
        assert {proxy: len(clients) for proxy, clients in upstream.clients.items()} == {'': 1, config['proxy_url']: 1}
        clients = [clients[0] for clients in upstream.clients.values()]
        assert all(not http.is_closed for http in clients)
    assert all(http.is_closed for http in clients)
