import asyncio
import base64
from datetime import UTC, date, datetime
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from app.hsbc_orders import HsbcOrderInput
from app.ras_relay import RelayPublisher, RelayTargets
from app.relay_alert_snapshot import render_alert_snapshot
from app.schemas import AlertCreate, PositionUpsert, QuoteData
from app.storage import Storage


def test_existing_alerts_keep_default_behavior(tmp_path: Path) -> None:
    path = tmp_path / 'legacy.sqlite'
    with sqlite3.connect(path) as db:
        db.executescript("""
          CREATE TABLE alerts(id INTEGER PRIMARY KEY, symbol TEXT, condition TEXT,
            target_price REAL, note TEXT, triggered INTEGER, created_at TEXT);
          INSERT INTO alerts VALUES(1,'NVDA','above',100,'legacy',0,'2026-12-16T00:00:00Z');
        """)
    storage = Storage(path)
    storage.initialize()
    storage.initialize()
    (alert,) = storage.alerts()
    assert alert.note == 'legacy' and not alert.ask_feedback


@pytest.mark.parametrize('choice', ['positions', 'orders', 'unknown-device', 'expired'])
def test_alert_feedback_only_sends_requested_snapshot_to_answering_device(tmp_path: Path, choice: str) -> None:
    storage = Storage(tmp_path / 'fixture.sqlite')
    storage.initialize()
    now = datetime.now(UTC)
    storage.upsert_position(PositionUpsert(symbol='NVDA', shares=12345, available_shares=10, avg_cost=140))
    storage.upsert_orders([HsbcOrderInput(symbol='NVDA', reference='private-fixture-reference', order_date=date.today(),
        raw_status='有待執行', side='BUY', order_type='LIMIT', price=150, ordered_quantity=3, executed_quantity=0,
        remaining_quantity=3)])
    devices = [str(uuid4()), str(uuid4())]
    targets = RelayTargets(group_id=uuid4(), device_ids=tuple(devices))
    storage.add_alert(AlertCreate(symbol='NVDA', condition='above', target_price=150, ask_feedback=True))
    quote = QuoteData(symbol='NVDA', price=157, source='yahoo', updated_at=now)
    storage.trigger({'NVDA': quote}, False, targets.route())
    original = storage.relay_due(int(time()))[0]
    message, outgoing = str(uuid4()), str(uuid4())
    returned: list[dict] = []
    reads = 0

    async def no_chart(*_: object) -> None:
        raise ValueError('测试只验证消息协议')

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal reads
        assert request.headers['Authorization'] == 'Bearer ' + 'x' * 43
        data = json.loads(request.content)
        if request.url.path == '/api/apps/feedback-messages':
            assert data['feedback']['mode'] == 'choice' and data['feedback']['policy'] == 'first'
            assert data['feedback']['taskId'] == original['id']
            assert [option['id'] for option in data['feedback']['options']] == ['positions', 'orders']
            assert set(data['deviceIds']) == set(devices)
            return httpx.Response(202, json={'id': message, 'feedback': True})
        if request.url.path == '/api/apps/feedback':
            assert data == {'id': message}
            reads += 1
            envelope = {'id': message, 'taskId': original['id'], 'round': 1, 'groupId': str(targets.group_id)}
            if reads == 1:
                return httpx.Response(200, json={**envelope, 'status': 'pending', 'replies': []})
            if choice == 'expired':
                return httpx.Response(200, json={**envelope, 'status': 'expired', 'replies': []})
            device = str(uuid4()) if choice == 'unknown-device' else devices[1]
            option = 'positions' if choice == 'unknown-device' else choice
            return httpx.Response(200, json={**envelope, 'status': 'answered',
                'replies': [{'deviceId': device, 'optionId': option}]})
        assert request.url.path == '/api/apps/messages'
        returned.append(data)
        if len(returned) == 1:
            raise httpx.ReadTimeout('服务器可能已经接收，此处模拟断线', request=request)
        return httpx.Response(200, json={'id': outgoing, 'duplicate': True})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            worker = RelayPublisher(targets, 'x' * 43, storage, no_chart)
            await worker.deliver(client, original)
            assert storage.relay_counts() == {'accepted': 1}
            await worker.follow_alert_reply(client, storage.relay_alert_replies_due(int(time()))[0])
            assert not returned
            restarted = Storage(storage.path)
            restarted.initialize()
            worker = RelayPublisher(targets, 'x' * 43, restarted, no_chart)
            await worker.follow_alert_reply(client, restarted.relay_alert_replies_due(int(time()) + 60)[0])
            if choice in ('positions', 'orders'):
                assert restarted.relay_alert_reply_counts() == {'waiting': 1}
                restarted.upsert_position(PositionUpsert(symbol='NVDA', shares=987, avg_cost=99))
                await worker.follow_alert_reply(client, restarted.relay_alert_replies_due(int(time()) + 60)[0])
                assert restarted.relay_alert_reply_counts() == {'sent': 1}
            else:
                assert restarted.relay_alert_reply_counts() == {'closed' if choice == 'expired' else 'failed': 1}
            assert not restarted.relay_alert_replies_due(int(time()) + 120)

    asyncio.run(run())
    if choice in ('positions', 'orders'):
        assert len(returned) == 2 and returned[0] == returned[1]
        result = returned[0]
        assert result['deviceIds'] == [devices[1]]
        assert result['requestId'] == original['id'] + '-result'
        assert result['title'] == f'NVDA {"持仓信息" if choice == "positions" else "挂单信息"}'
        assert '12345' not in result['body'] and 'private-fixture-reference' not in result['body']
        with Image.open(BytesIO(base64.b64decode(result['image']['base64']))) as image:
            assert image.format == 'PNG' and image.height > 146
    else:
        assert not returned


@pytest.mark.parametrize('kind', ['positions', 'orders'])
def test_empty_local_snapshot_is_still_rendered(tmp_path: Path, kind: str) -> None:
    storage = Storage(tmp_path / 'empty.sqlite')
    storage.initialize()
    with Image.open(BytesIO(render_alert_snapshot(storage, 'NVDA', kind, datetime.now(UTC)))) as image:
        assert image.format == 'PNG' and image.size == (820, 188)
