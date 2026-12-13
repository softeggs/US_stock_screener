from threading import Lock
from time import monotonic
from typing import Literal
from uuid import uuid4


class HsbcRefreshQueue:
    """提供短时单次领取的手动检查请求。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._items: dict[str, dict] = {}

    def _expire(self) -> None:
        for key, item in list(self._items.items()):
            age = monotonic() - item['created']
            if age > 120 and item['status'] in ('waiting', 'working'):
                item.update(status='failed', message='检查超时，请确认 Chrome 扩展已启用')
            if age > 600:
                del self._items[key]

    @staticmethod
    def _public(item: dict) -> dict:
        return {key: value for key, value in item.items() if key != 'created'}

    def create(self, kind: Literal['positions', 'orders']) -> dict:
        with self._lock:
            self._expire()
            for item in self._items.values():
                if item['kind'] == kind and item['status'] in ('waiting', 'working'):
                    return self._public(item)
            item = {'id': uuid4().hex, 'kind': kind, 'status': 'waiting', 'message': '', 'created': monotonic()}
            self._items[item['id']] = item
            return self._public(item)

    def claim(self) -> dict | None:
        with self._lock:
            self._expire()
            for item in self._items.values():
                if item['status'] == 'waiting':
                    item['status'] = 'working'
                    return self._public(item)
            return None

    def get(self, request_id: str) -> dict | None:
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
            return self._public(item) if item else None

    def finish(self, request_id: str, ok: bool, message: str) -> bool:
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
            if not item or item['status'] != 'working':
                return False
            item.update(status='done' if ok else 'failed', message=message[:200])
            return True
