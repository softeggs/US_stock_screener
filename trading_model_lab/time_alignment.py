"""将开柱时间与 OHLCV 完整可见的时间分开，统一训练、回测及模拟口径。"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from .config import Interval
from .schemas import BarRecord

NY_TZ = ZoneInfo('America/New_York')
CONTINUOUS_DAILY_START_TS = int(datetime(2020, 7, 27, tzinfo=UTC).timestamp())
_INTRADAY_SECONDS = {'1m': 60, '5m': 300, '15m': 900, '1h': 3600}


def bar_available_ts(open_ts: int, interval: Interval) -> int:
    if interval != '1d':
        return open_ts + _INTRADAY_SECONDS[interval]
    stamp = datetime.fromtimestamp(open_ts, UTC)
    # UTC 午夜有时是日期标签，直接转美东会错误地提前一个交易日。
    day = stamp.date() if stamp.time() == time(0) else stamp.astimezone(NY_TZ).date()
    # 提前收市日仍保守地等待 16:00；这里不是交易所实际收市日历。
    return int(datetime.combine(day, time(16), tzinfo=NY_TZ).timestamp())


def slice_available_bars(
    bars: Sequence[BarRecord],
    avail_ts_list: Sequence[int],
    decision_ts: int,
    max_len: int = 180,
) -> Sequence[BarRecord]:
    """在按可见时间排序的对应序列中截取最近的已完成柱。"""
    end = bisect_right(avail_ts_list, decision_ts)
    return bars[max(0, end - max_len):end]
