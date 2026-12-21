"""关键日历提醒规则：内置美股常见事件标签（财报 / FOMC / CPI / 除息 / 自定义），离线可用。"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ...schemas import Candle, Interval, Source, Symbol
from ..base import (
    NY,
    WatchRuleConfig,
    WatchRuleDefinition,
    WatchRuleFieldSpec,
    WatchRuleHit,
    with_params,
)

EventType = Literal['财报', 'FOMC', 'CPI', '除息', '自定义']


class CalendarEventSpec(BaseModel):
    model_config = ConfigDict(extra='forbid')
    symbol: Symbol
    event_type: EventType = '财报'
    remind_date: str
    lead_days: int = Field(default=3, ge=0, le=30)
    note: str = Field(default='', max_length=160)

    @field_validator('remind_date')
    @classmethod
    def check_date(cls, value: str) -> str:
        text = value.strip()
        date.fromisoformat(text)
        return text


class Parameters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    events_json: str = Field(default='[]')

    @field_validator('events_json')
    @classmethod
    def check_events(cls, value: str) -> str:
        try:
            raw = json.loads(value)
        except ValueError as exc:
            raise ValueError('events_json 不是合法 JSON') from exc
        if not isinstance(raw, list) or len(raw) > 50:
            raise ValueError('事件数量不得超过 50 条')
        parsed = [CalendarEventSpec.model_validate(item) for item in raw]
        return json.dumps([item.model_dump() for item in parsed], ensure_ascii=False)


class EventCalendarRule:
    definition = WatchRuleDefinition(
        id='event_calendar',
        version='1.0.0',
        name='关键日历提醒',
        badge='日历提醒',
        default_enabled=False,
        description='手工登记财报、FOMC、CPI、除息或自定义关键日期，在提前提醒窗口内每天提示一次。',
        fields=[
            WatchRuleFieldSpec(key='events_json', label='事件日程（由专属编辑器管理）', kind='number', default=0),
        ],
    )

    def normalize(self, config: WatchRuleConfig) -> WatchRuleConfig:
        try:
            params = Parameters.model_validate(config.params)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        return with_params(config, params)

    def intervals(self, config: WatchRuleConfig) -> tuple[Interval, ...]:
        del config
        return ()

    def evaluate(
        self,
        symbol: str,
        config: WatchRuleConfig,
        candles: dict[Interval, list[Candle]],
        source: Source,
        now: int,
    ) -> WatchRuleHit | None:
        del candles, source
        p = Parameters.model_validate(config.params)
        events = [CalendarEventSpec.model_validate(item) for item in json.loads(p.events_json)]
        today = datetime.fromtimestamp(now, NY).date()
        matched: list[tuple[int, CalendarEventSpec]] = []
        for item in events:
            if item.symbol != symbol:
                continue
            target = date.fromisoformat(item.remind_date)
            start = target - timedelta(days=item.lead_days)
            if start <= today <= target:
                matched.append(((target - today).days, item))
        if not matched:
            return None
        matched.sort(key=lambda pair: pair[0])
        days_left, primary = matched[0]
        day_ts = int(datetime.combine(today, time(9, 30), tzinfo=NY).timestamp())
        countdown = '今日发生' if days_left == 0 else f'距今 {days_left} 天'
        return WatchRuleHit(
            rule_id=self.definition.id,
            version=self.definition.version,
            symbol=symbol,
            interval='1d',
            source='local',
            closed_ts=day_ts,
            title=f'[{primary.event_type}] {primary.remind_date} · {countdown}',
            stage='confirmed',
            risk_valid=None,
            details={
                'primary': primary.model_dump(),
                'days_left': days_left,
                'matches': [item.model_dump() for _, item in matched],
                'disclaimer': '日历提醒为手工维护日程，仅作本地风控注意，请以官方发布为准。',
            },
        )
