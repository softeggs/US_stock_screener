"""验证策略决策只可见已结束的 K 线。"""

from datetime import UTC, datetime

import pytest

from trading_model_lab import time_alignment
from trading_model_lab.config import Interval
from trading_model_lab.schemas import BarRecord


def _ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).replace(tzinfo=UTC).timestamp())


def _bar(iso: str) -> BarRecord:
    return BarRecord(time=_ts(iso), open=1, high=1, low=1, close=1)


def test_morning_decision_has_no_same_day_daily_or_current_hour_close() -> None:
    daily = [_bar('2025-09-29T04:00'), _bar('2025-09-30T04:00')]
    hourly = [_bar('2025-09-30T13:00'), _bar('2025-09-30T14:00')]
    decision = _ts('2025-09-30T14:00')
    assert time_alignment.slice_available_bars(
        daily, [time_alignment.bar_available_ts(bar.time, '1d') for bar in daily], decision,
    ) == daily[:1]
    assert time_alignment.slice_available_bars(
        hourly, [time_alignment.bar_available_ts(bar.time, '1h') for bar in hourly], decision,
    ) == hourly[:1]


@pytest.mark.parametrize(('raw', 'available'), [
    ('2025-03-07T05:00', '2025-03-07T21:00'),
    ('2025-03-10T04:00', '2025-03-10T20:00'),
    ('2025-03-10T00:00', '2025-03-10T20:00'),
    ('2025-03-10T13:30', '2025-03-10T20:00'),
    ('2025-11-28T05:00', '2025-11-28T21:00'),
])
def test_daily_timestamp_normalization(raw: str, available: str) -> None:
    assert time_alignment.bar_available_ts(_ts(raw), '1d') == _ts(available)


@pytest.mark.parametrize(('interval', 'duration'), [('1m', 60), ('5m', 300), ('15m', 900), ('1h', 3600)])
def test_intraday_bar_visible_only_at_completion(interval: Interval, duration: int) -> None:
    bars = [_bar('2025-09-30T13:30'), _bar('2025-09-30T13:30')]
    bars[1].time += duration
    available = [time_alignment.bar_available_ts(bar.time, interval) for bar in bars]
    assert time_alignment.slice_available_bars(bars, available, bars[1].time - 1) == []
    assert time_alignment.slice_available_bars(bars, available, bars[1].time) == bars[:1]
    assert time_alignment.slice_available_bars(bars, available, bars[1].time + duration, max_len=1) == bars[1:]
