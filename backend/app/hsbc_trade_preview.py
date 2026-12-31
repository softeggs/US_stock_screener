from datetime import date
from decimal import Decimal
from threading import Lock
from time import monotonic
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class TradePreviewDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    symbol: str = Field(pattern=r'^[A-Z0-9.^=-]{1,15}$')
    side: Literal['BUY', 'SELL']
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    quantity: int = Field(gt=0, le=1_000_000)
    expiry: date | None = None
    auto_confirm: StrictBool = False


class TradePreviewQueue:
    """仅保存短时、单次领取的交易预览请求，不保存或执行交易。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._items: dict[str, dict] = {}

    def create(
        self,
        draft: TradePreviewDraft,
        *,
        entry: Literal['portfolio', 'watchlist'] = 'portfolio',
    ) -> dict:
        with self._lock:
            self._expire()
            if any(item['status'] in ('waiting', 'working') for item in self._items.values()):
                raise ValueError('已有交易预览正在处理')
            item = {'id': uuid4().hex, 'status': 'waiting', 'entry': entry, 'draft': draft.model_dump(mode='json'),
                    'created': monotonic(), 'ready_since': None, 'message': ''}
            self._items[item['id']] = item
            return self._public(item)

    def _expire(self) -> None:
        for request_id, item in list(self._items.items()):
            age = monotonic() - item['created']
            if item['status'] in ('waiting', 'working') and age > 120:
                item.update(status='expired', message='提交未完成，请先到汇丰交易状况核对，避免重复下单')
            if age > 7200:
                del self._items[request_id]

    def _public(self, item: dict) -> dict:
        return {key: value for key, value in item.items() if key not in ('created', 'ready_since')} | {
            'receipt_delayed': item['status'] == 'ready' and monotonic() - item['ready_since'] >= 120,
        }

    def submissions(self) -> list[dict]:
        with self._lock:
            self._expire()
            return [self._public(item) for item in reversed(self._items.values()) if item['status'] != 'submitted'][:20]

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
            if status == 'ready':
                # 超时提示不结束回执监听，银行迟到的确认仍可登记。
                item['ready_since'] = monotonic()
            return True

    def dismiss(self, request_id: str) -> bool:
        """手动移除未完成、出错或阻塞的提交记录，同时解除 waiting/working 占位阻塞。"""
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
            if not item or item['status'] == 'submitted':
                return False
            del self._items[request_id]
            return True
