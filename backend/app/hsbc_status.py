from datetime import UTC, datetime
from threading import RLock
from time import time
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field


HsbcConnectionState = Literal['connected', 'expired', 'unknown']
HsbcPageState = Literal['holdings', 'login', 'other', 'unknown']
STATUS_TTL_SECONDS = 180


class HsbcStatusReport(BaseModel):
    model_config = ConfigDict(extra='forbid')

    status: HsbcConnectionState
    page: HsbcPageState = 'unknown'
    diagnostic: str = Field(default='', max_length=160)


class HsbcStatusResponse(BaseModel):
    status: HsbcConnectionState
    page: HsbcPageState
    checked_at: datetime | None
    stale: bool
    diagnostic: str


class HsbcStatusStore:
    """保存在进程内的最近汇丰检查状态；过期一律降级为 unknown。"""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time
        self._lock = RLock()
        self._report: HsbcStatusReport | None = None
        self._received_at: float | None = None

    def report(self, value: HsbcStatusReport) -> HsbcStatusResponse:
        with self._lock:
            received_at = self._clock()
            self._report = value
            self._received_at = received_at
            return self._response(received_at)

    def get_status(self) -> HsbcStatusResponse:
        with self._lock:
            return self._response(self._clock())

    def invalidate(self) -> None:
        with self._lock:
            self._report = None
            self._received_at = None

    def _response(self, now: float) -> HsbcStatusResponse:
        report = self._report
        received_at = self._received_at
        if report is None or received_at is None:
            return HsbcStatusResponse(
                status='unknown', page='unknown', checked_at=None, stale=True, diagnostic='no_recent_report'
            )

        stale = now - received_at > STATUS_TTL_SECONDS
        return HsbcStatusResponse(
            status='unknown' if stale else report.status,
            page=report.page,
            checked_at=datetime.fromtimestamp(received_at, UTC),
            stale=stale,
            diagnostic='report_expired' if stale else report.diagnostic,
        )
