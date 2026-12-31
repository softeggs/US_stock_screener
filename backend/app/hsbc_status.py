from datetime import UTC, datetime, time as dt_time, timedelta, timezone
from threading import RLock
from time import time
from typing import Callable, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator


HsbcConnectionState = Literal['connected', 'expired', 'unknown']
HsbcPageState = Literal['holdings', 'login', 'other', 'unknown']
HsbcLogPageState = Literal['holdings', 'orders', 'dashboard', 'login', 'other', 'unknown']
HsbcTabKind = Literal['holdings', 'orders', 'trading', 'dashboard', 'online', 'login', 'other']
STATUS_TTL_SECONDS = 180
BEIJING = timezone(timedelta(hours=8), 'BJT')
NY = ZoneInfo('America/New_York')


def is_hsbc_overnight_watch_window(dt: datetime) -> bool:
    """判定是否处于美股交易日北京时间 00:00 至美东 16:00 收盘的汇丰掉线监控窗口。"""
    bjt = dt.astimezone(BEIJING)
    ny = dt.astimezone(NY)
    # 美股交易日（美东周一~周五）的盘中后半夜：北京 00:00 ~ 夏令 04:00 / 冬令 05:00 收盘。
    return ny.weekday() < 5 and bjt.hour < 6 and ny.time() < dt_time(16, 0)


def is_hsbc_midnight_check_window(dt: datetime) -> bool:
    """判定是否处于美股交易日北京时间 00:00~00:09 每日一次主动登录检查窗口。"""
    bjt = dt.astimezone(BEIJING)
    return is_hsbc_overnight_watch_window(dt) and bjt.hour == 0 and bjt.minute < 10

HSBC_SESSION_LOG_EVENTS: frozenset[str] = frozenset({
    'monitor_started', 'keepalive_detected', 'keepalive_clicked', 'keepalive_closed',
    'keepalive_cancelled', 'keepalive_changed', 'keepalive_click_failed',
    'keepalive_started', 'keepalive_stopped', 'keepalive_expired',
    'background_started', 'background_stopped', 'background_check_ok', 'background_check_failed',
    'execution_detail_failed',
    'auto_holdings_start', 'auto_holdings_ok', 'auto_holdings_incomplete', 'auto_holdings_failed',
    'auto_orders_start', 'auto_orders_ok', 'auto_orders_incomplete', 'auto_orders_failed',
    'manual_holdings_start', 'manual_holdings_ok', 'manual_holdings_incomplete', 'manual_holdings_failed',
    'manual_orders_start', 'manual_orders_ok', 'manual_orders_incomplete', 'manual_orders_failed',
    'status_changed', 'session_redirect_detected', 'session_expired', 'idle_tab_closed',
    'query_tab_opened', 'query_tab_closed', 'tab_snapshot', 'ws_connected', 'ws_disconnected',
    'primary_portfolio_opened', 'bootstrap_failed',
    'backend_status_changed', 'backend_extension_offline', 'backend_extension_online',
    'backend_midnight_check_ok', 'backend_midnight_check_not_logged_in', 'backend_hsbc_alert_queued',
})


class HsbcTabSummary(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: HsbcTabKind
    host: str = Field(max_length=120)
    path: str = Field(max_length=200)
    active: bool = False
    discarded: bool = False
    owned: bool = False


class HsbcSessionLogCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    time: int | None = Field(default=None, ge=0)
    event: str
    dashboard: bool | None = None
    delayMs: int | None = Field(default=None, ge=0, le=20000)
    status: HsbcConnectionState | None = None
    page: HsbcLogPageState | None = None
    host: str | None = Field(default=None, max_length=120)
    path: str | None = Field(default=None, max_length=200)
    promptKind: Literal['bank_countdown', 'investment_warning'] | None = None
    countdownSec: int | None = Field(default=None, ge=0, le=3600)
    userTabCount: int | None = Field(default=None, ge=0, le=100)
    ownedTabCount: int | None = Field(default=None, ge=0, le=20)
    tabs: list[HsbcTabSummary] = Field(default_factory=list, max_length=10)
    diagnostic: str = Field(default='', max_length=160)
    reason: str = Field(default='', max_length=160)
    durationMs: int | None = Field(default=None, ge=0, le=3600000)

    @field_validator('event')
    @classmethod
    def validate_event(cls, value: str) -> str:
        if value not in HSBC_SESSION_LOG_EVENTS:
            raise ValueError('未知的会话日志事件')
        return value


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
