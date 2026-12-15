import asyncio
import base64
from datetime import UTC, datetime
from io import BytesIO
import json
from pathlib import Path
from time import monotonic, sleep, time
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.config import SettingsStore
from app.main import create_app
from app.market_data import MarketData
from app.ras_relay import CHART_PERIODS, RelayPublisher, RelayTargets, render_chart
from app.schemas import AlertCreate, AlertEvent, AppSettings, Candle, CandleSeries, Interval, QuoteData
from app.storage import Storage


def sample_quote(source: str = 'yahoo') -> QuoteData:
    return QuoteData(symbol='NVDA', price=157, source=source, updated_at=datetime.now(UTC),
                     change_percent=2.5, low=150, high=158, volume=1234567)


def sample_candles(event: AlertEvent, interval: Interval) -> CandleSeries:
    end = int(event.quote.updated_at.timestamp())
    seconds = CHART_PERIODS[interval][0]
    return CandleSeries(symbol=event.quote.symbol, interval=interval, source='yahoo', candles=[
        Candle(time=end - seconds * offset, open=151, high=158, low=150, close=155 + offset % 3)
        for offset in range(110, 0, -1)
    ])


def test_gui_push_test_requires_configuration_and_uses_configured_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = {'origin': 'http://127.0.0.1:5173'}
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/relay/test', headers=headers).status_code == 409
    targets = RelayTargets(group_id=uuid4())
    (tmp_path / 'ras-relay.json').write_text(targets.model_dump_json(), encoding='utf-8')
    monkeypatch.setattr('app.main.credential', lambda: 'a' * 43)

    async def test_push(relay: RelayPublisher) -> tuple[int, int]:
        assert relay.route == targets.route()
        return 1, 2

    monkeypatch.setattr(RelayPublisher, 'test_push', test_push)
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/relay/test').status_code == 403
        assert client.post('/api/relay/test', headers=headers).json() == {'accepted': 1, 'total': 2}


def test_relay_queues_real_alerts_without_websocket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = RelayTargets(group_id=uuid4())
    (tmp_path / 'ras-relay.json').write_text(config.model_dump_json(), encoding='utf-8')
    SettingsStore(tmp_path / 'settings.json').save(AppSettings(refresh_interval_sec=1))
    monkeypatch.setenv('RAS_NOTIFY_APP_TOKEN', 'a' * 43)

    async def fake_quotes(self: MarketData, symbols: list[str], settings: AppSettings) -> list[QuoteData]:
        return [sample_quote()] if 'NVDA' in symbols else []

    async def idle_worker(self: RelayPublisher) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(MarketData, 'quotes', fake_quotes)
    monkeypatch.setattr(RelayPublisher, 'run', idle_worker)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/relay/status').json() == {'state': 'enabled', 'origin': 'https://42.194.144.122', 'outbox': {}}
        response = client.post('/api/alerts', json={'symbol': 'NVDA', 'condition': 'above', 'target_price': 150})
        assert response.status_code == 201
        deadline = monotonic() + 5
        while monotonic() < deadline and not client.get('/api/relay/status').json()['outbox']:
            sleep(.05)
        assert client.get('/api/relay/status').json()['outbox'] == {'queued': 1}
        assert client.get('/api/alerts').json()[0]['triggered'] is True
        assert 'a' * 43 not in client.get('/api/relay/status').text


def test_mock_never_enters_relay_and_real_reset_uses_new_event(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 'screener.db')
    storage.initialize()
    settings = RelayTargets(group_id=uuid4())
    alert = storage.add_alert(AlertCreate(symbol='NVDA', condition='above', target_price=150))
    assert len(storage.trigger({'NVDA': sample_quote('mock')}, True, settings.route())) == 1
    assert storage.relay_counts() == {}
    storage.reset_alert(alert.id)
    for _ in range(2):
        assert len(storage.trigger({'NVDA': sample_quote()}, False, settings.route())) == 1
        assert storage.trigger({'NVDA': sample_quote()}, False, settings.route()) == []
        storage.reset_alert(alert.id)
    queue = storage.relay_due(int(time()))
    assert len(queue) == 2
    assert len({row['id'] for row in queue}) == 2


def test_retry_reuses_exact_png_payload_after_restart(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 'screener.db')
    storage.initialize()
    targets = RelayTargets(group_id=uuid4(), device_ids=(uuid4(),))
    storage.add_alert(AlertCreate(symbol='NVDA', condition='above', target_price=150, note='private note'))
    storage.trigger({'NVDA': sample_quote()}, False, targets.route())
    requests: list[dict] = []

    async def candles(event: AlertEvent, interval: Interval) -> CandleSeries:
        return sample_candles(event, interval)

    def receive(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == 'https://42.194.144.122/api/apps/messages'
        assert request.headers['Authorization'] == 'Bearer ' + 'b' * 43
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            raise httpx.ConnectError('fixture', request=request)
        return httpx.Response(200, json={'id': str(uuid4()), 'duplicate': True})

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            relay = RelayPublisher(targets, 'b' * 43, storage, candles)
            await relay.deliver(client, storage.relay_due(int(time()))[0])
            second = Storage(storage.path)
            second.initialize()
            after_restart = RelayPublisher(targets, 'b' * 43, second, candles)
            await after_restart.deliver(client, second.relay_due(int(time()) + 60)[0])

    asyncio.run(scenario())
    assert len(requests) == 2 and requests[0] == requests[1]
    draft = requests[0]
    assert draft['groupId'] == str(targets.group_id)
    assert draft['deviceIds'] == [str(targets.device_ids[0])]
    assert 'private note' not in draft['body']
    assert '达到或高于 150 USD' in draft['body']
    assert '日涨跌：+2.50%' in draft['body']
    assert '日成交量：1,234,567 股' in draft['body']
    assert '5 分钟 K 线：YAHOO' in draft['body']
    assert '15 分钟 K 线：YAHOO' in draft['body']
    assert '1 小时 K 线：YAHOO' in draft['body']
    with Image.open(BytesIO(base64.b64decode(draft['image']['base64']))) as image:
        assert image.format == 'PNG' and image.size == (1100, 1864)
        for top in (536, 1208):
            boll = image.crop((30, top + 104, 990, top + 479))
            rsi = image.crop((120, top + 510, 990, top + 605))
            assert (129, 140, 248) in {color for _, color in boll.getcolors(boll.width * boll.height) or []}
            assert (192, 132, 252) in {color for _, color in rsi.getcolors(rsi.width * rsi.height) or []}
    assert storage.relay_counts() == {'accepted': 1}


def test_notification_chart_warms_up_both_averages_before_visible_window() -> None:
    quote = sample_quote()
    cutoff = int(quote.updated_at.timestamp())
    alert = AlertCreate(symbol='NVDA', condition='above', target_price=150)
    event = AlertEvent.model_validate({
        'quote': quote, 'alert': {**alert.model_dump(), 'id': 1, 'triggered': True, 'created_at': quote.updated_at},
    })
    bars = [
        Candle(time=cutoff - 300 * offset, open=100, low=95, high=180, close=180 - offset)
        for offset in range(120, 0, -1)
    ]
    series = CandleSeries(symbol='NVDA', interval='5m', source='yahoo', candles=bars)
    png = render_chart(series, event, AppSettings(time_zone='cn'))
    assert png is not None
    with Image.open(BytesIO(png)) as image:
        # 图例在绘图区外，这里核对靠近第一根柱的位置已经有两根均线。
        crop = image.crop((30, 104, 50, 479))
        first_bars = {color for _, color in crop.getcolors(crop.width * crop.height) or []}
        assert {(251, 191, 36), (56, 189, 248)} <= first_bars
    future = Candle(time=cutoff, open=999, low=999, high=999, close=999)
    assert render_chart(series.model_copy(update={'candles': [*bars, future]}), event,
                        AppSettings(time_zone='cn')) == png


def test_missing_interval_still_sends_other_charts(tmp_path: Path) -> None:
    storage = Storage(tmp_path / 'screener.db')
    storage.initialize()
    targets = RelayTargets(group_id=uuid4())
    storage.add_alert(AlertCreate(symbol='NVDA', condition='above', target_price=150))
    storage.trigger({'NVDA': sample_quote()}, False, targets.route())

    async def candles(event: AlertEvent, interval: Interval) -> CandleSeries:
        if interval == '15m':
            raise httpx.ConnectError('15m unavailable')
        return sample_candles(event, interval)

    relay = RelayPublisher(targets, 'b' * 43, storage, candles)
    payload = asyncio.run(relay.payload(storage.relay_due(int(time()))[0]))
    assert '15 分钟 K 线：暂不可用' in payload['body']
    assert '1 小时 K 线：YAHOO' in payload['body']
    with Image.open(BytesIO(base64.b64decode(payload['image']['base64']))) as image:
        assert image.size == (1100, 1192)
