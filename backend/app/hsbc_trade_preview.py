from datetime import date
from decimal import Decimal
from threading import Lock
from time import monotonic
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class TradePreviewDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    symbol: str = Field(pattern=r'^[A-Z0-9.^=-]{1,15}$')
    side: Literal['BUY', 'SELL']
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    quantity: int = Field(gt=0, le=1_000_000)
    expiry: date | None = None


class TradePreviewQueue:
    """仅保存短时、单次领取的交易预览请求，不保存或执行交易。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._items: dict[str, dict] = {}

    def create(self, draft: TradePreviewDraft) -> dict:
        with self._lock:
            self._expire()
            if any(item['status'] in ('waiting', 'working') for item in self._items.values()):
                raise ValueError('已有交易预览正在处理')
            item = {'id': uuid4().hex, 'status': 'waiting', 'draft': draft.model_dump(mode='json'),
                    'created': monotonic(), 'message': ''}
            self._items[item['id']] = item
            return self._public(item)

    def _expire(self) -> None:
        for request_id, item in list(self._items.items()):
            age = monotonic() - item['created']
            if item['status'] in ('waiting', 'working') and age > 120:
                item.update(status='expired', message='预览请求已过期，请重新发起')
            if age > 7200:
                del self._items[request_id]

    def _public(self, item: dict) -> dict:
        return {key: value for key, value in item.items() if key != 'created'}

    def status(self, request_id: str) -> dict | None:
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
            return self._public(item) if item else None

    def claim(self) -> dict | None:
        with self._lock:
            self._expire()
            for item in self._items.values():
                if item['status'] == 'waiting':
                    item['status'] = 'working'
                    return self._public(item)
            return None

    def finish(self, request_id: str, status: Literal['ready', 'failed', 'submitted'], message: str) -> bool:
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
            if not item or item['status'] != ('ready' if status == 'submitted' else 'working'):
                return False
            item.update(status=status, message=message[:200])
            return True
