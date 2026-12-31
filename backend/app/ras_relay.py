"""将已触发的本地价格预警发送到 Ras 通知平台。"""

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from io import BytesIO
import json
import logging
from math import isfinite
import os
from pathlib import Path
import re
from statistics import pstdev
import sys
from time import time
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .cross_predictor import _rsi, _sma
from .defense_lines import calc_double_ema, calc_yellow_line, evaluate_defense_lines
from .relay_alert_snapshot import render_alert_snapshot
from .schemas import (
    AlertEvent,
    AlertFeedbackOptionId,
    AppSettings,
    CandleSeries,
    DefenseEventType,
    DefenseLineEvaluation,
    DefenseLineEvent,
    Interval,
    WatchRuleEvent,
)

if TYPE_CHECKING:
    from .storage import Storage

ORIGIN = 'https://42.194.144.122'
CREDENTIAL_NAME = 'RasNotify/USStockScreener'
CREDENTIAL_USER = 'publisher'
log = logging.getLogger(__name__)
TOKEN_PATTERN = re.compile(r'[A-Za-z0-9_-]{43}')
ALERT_REPLY_WINDOW = 86400
ALERT_RESULT_GRACE = 3600
BEIJING = timezone(timedelta(hours=8), 'BJT')
CHART_PERIODS: dict[Interval, tuple[int, str]] = {
    '5m': (300, '5 分钟'),
    '15m': (900, '15 分钟'),
    '1h': (3600, '1 小时'),
}
FEEDBACK_OPTION_LABELS: dict[AlertFeedbackOptionId, str] = {
    'positions': '查看持仓信息',
    'orders': '查看待交易订单',
    'defense_chart': '查看知行双线图',
}


class RelayTargets(BaseModel):
    model_config = ConfigDict(extra='forbid')
    origin: Literal['https://42.194.144.122', 'https://notify.lasi.club'] = ORIGIN
    group_id: UUID
    device_ids: tuple[UUID, ...] = ()

    def route(self) -> dict[str, Any]:
        targets = [str(item) for item in self.device_ids]
        if len(targets) > 30 or len(set(targets)) != len(targets):
            raise ValueError('设备编号不能重复且最多 30 台')
        return {'groupId': str(self.group_id), **({'deviceIds': targets} if targets else {})}


OptionLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ConfirmationDraft(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: UUID
    previous_id: UUID | None = None
    question: str = Field(min_length=1, max_length=500)
    mode: Literal['choice', 'text', 'choice_or_text', 'choice_with_text']
    options: list[OptionLabel] = Field(default_factory=list, max_length=8)
    device_ids: list[UUID] = Field(min_length=1, max_length=30)
    policy: Literal['first', 'per_device'] = 'first'
    deadline_at: int | None = None

    @model_validator(mode='after')
    def verify(self) -> 'ConfirmationDraft':
        if (self.mode == 'text') != (not self.options):
            raise ValueError('文字模式无需选项，其余模式至少需要一个选项')
        if len(set(self.device_ids)) != len(self.device_ids) or len(set(self.options)) != len(self.options):
            raise ValueError('目标设备和选项不能重复')
        return self


def system_keyring() -> Any:
    import keyring
    backends = {
        'win32': {'keyring.backends.Windows'},
        'darwin': {'keyring.backends.macOS'},
        'linux': {'keyring.backends.SecretService', 'keyring.backends.kwallet'},
    }
    if type(keyring.get_keyring()).__module__ not in backends.get(sys.platform, set()):
        raise RuntimeError('系统凭据库不可用')
    return keyring


def credential() -> str:
    value = os.environ.get('RAS_NOTIFY_APP_TOKEN') or system_keyring().get_password(CREDENTIAL_NAME, CREDENTIAL_USER)
    if not value or not TOKEN_PATTERN.fullmatch(value):
        raise ValueError('缺少有效的 Ras 发件应用凭据')
    return value


def format_hsbc_session_event(data: dict[str, Any], request_id: str, route: dict[str, Any]) -> dict[str, Any]:
    """将汇丰会话过期或 00:00 未登录检查事件格式化为 Ras 手机通知。"""
    event_type = data.get('event_type')
    checked_at = str(data.get('checked_at_bjt') or '')
    detail = str(data.get('detail') or '')
    if event_type == 'session_expired':
        title = '汇丰会话已过期，需要重新登录'
        lines = [
            f'时间：{checked_at}（北京时间）' if checked_at else '时间：刚刚',
            '状态变化：已登录 → 需要再次登录',
        ]
        if detail:
            lines.append(f'诊断说明：{detail}')
        lines.append('提示：当前处于美股交易时段监控窗口，请打开浏览器重新扫码登录汇丰。')
    else:
        title = '汇丰 00:00 登录检查：当前未登录'
        lines = [
            f'检查时间：{checked_at}（北京时间）' if checked_at else '检查时间：00:00',
            f'当前状态：{detail or "未检测到有效登录会话"}',
            '提示：美股交易时段即将延续至收盘，请及时打开浏览器扫码登录汇丰。',
        ]
    return {
        **route,
        'requestId': request_id,
        'title': title,
        'body': '\n'.join(lines),
    }


def format_alert(event: AlertEvent, request_id: str, route: dict[str, Any]) -> dict[str, Any]:
    quote = event.quote
    alert = event.alert
    compare = '达到或高于' if alert.condition == 'above' else '达到或低于'
    quote_at = quote.updated_at.astimezone(BEIJING).strftime('%m-%d %H:%M:%S')
    distance = quote.price - alert.target_price
    lines = [
        f'触发条件：{compare} {alert.target_price:g} USD',
        f'触发价：{quote.price:g} USD，较阈值 {distance:+.4f} USD（{distance / alert.target_price:+.2%}）',
        f'报价时间：{quote_at} 北京时间 · {quote.source.upper()}',
    ]
    if quote.change_percent is not None and isfinite(quote.change_percent):
        lines.append(f'日涨跌：{quote.change_percent:+.2f}%')
    if quote.low is not None and quote.high is not None and isfinite(quote.low) and isfinite(quote.high):
        lines.append(f'日内区间：{quote.low:g}–{quote.high:g} USD')
    if quote.volume is not None:
        lines.append(f'日成交量：{quote.volume:,} 股')
    # 锁屏会显示正文前缀，因此只带公开报价和预警阈值。
    return {**route, 'requestId': request_id, 'title': f'{quote.symbol} 价格预警',
            'body': '\n'.join(lines)}


DEFENSE_TITLES: dict[str, str] = {
    'PRE_BREAK_WHITE': '知行白线边界预警',
    'BROKEN_WHITE': '跌破知行白线报警',
    'PRE_BREAK_YELLOW': '知行黄线边界预警',
    'BROKEN_YELLOW': '跌破知行黄线报警（走弱）',
}


def format_watch_rule_event(event: WatchRuleEvent, request_id: str, route: dict[str, Any]) -> dict[str, Any]:
    """将已触发的看盘规则事件格式化为 Ras 手机通知正文（仅含公开行情与参考价位）。"""
    hit = event.hit
    d = hit.details
    at = event.triggered_at.astimezone(BEIJING).strftime('%m-%d %H:%M:%S')
    lines = [
        f'周期：{hit.interval} · 数据源：{hit.source.upper()} · {at} 北京时间',
    ]
    ref = d.get('reference_price')
    if isinstance(ref, (int, float)) and not isinstance(ref, bool) and isfinite(ref):
        lines.append(f'参考价：{ref:g} USD')
    stop = d.get('stop')
    target = d.get('target_line') or d.get('target')
    if isinstance(stop, (int, float)) and not isinstance(stop, bool) and isfinite(stop):
        lines.append(f'参考止损：{stop:g} USD')
    if isinstance(target, (int, float)) and not isinstance(target, bool) and isfinite(target):
        lines.append(f'目标/激活线：{target:g} USD')
    exit_line = d.get('exit_line')
    if isinstance(exit_line, (int, float)) and not isinstance(exit_line, bool) and isfinite(exit_line):
        lines.append(f'追踪离场线：{exit_line:g} USD')
    pnl_pct = d.get('pnl_pct')
    if isinstance(pnl_pct, (int, float)) and not isinstance(pnl_pct, bool) and isfinite(pnl_pct):
        lines.append(f'参考波段收益：{pnl_pct:+.2f}%')
    exit_profiles = d.get('exit_profiles')
    if isinstance(exit_profiles, dict):
        state_map = {'watching': '观察中', 'activated': '追踪中', 'triggered': '已触发'}
        for key, fallback_label in (
            ('prev_high', '震荡档(前高)'),
            ('rsi70', '轮动档(RSI70)'),
            ('trail5', '趋势档(追踪)'),
        ):
            prof = exit_profiles.get(key)
            if not isinstance(prof, dict):
                continue
            st = state_map.get(str(prof.get('status', '')), str(prof.get('status', '观察中')))
            rp = prof.get('ref_price')
            tp = prof.get('trigger_price')
            pnl = prof.get('est_pnl_pct')
            parts = [f'{fallback_label}：{st}']
            if prof.get('status') == 'triggered' and isinstance(tp, (int, float)) and not isinstance(tp, bool) and isfinite(tp):
                parts.append(f'@{tp:g}')
            elif isinstance(rp, (int, float)) and not isinstance(rp, bool) and isfinite(rp):
                parts.append(f'参考 {rp:g}')
            if isinstance(pnl, (int, float)) and not isinstance(pnl, bool) and isfinite(pnl):
                parts.append(f'({pnl:+.2f}%)')
            lines.append(' '.join(parts))
    gates: list[str] = []
    if d.get('daily_trend_checked') is True:
        gates.append('日线知行多头 ✓')
    if d.get('qqq_bull_checked') is True:
        gates.append('QQQ > MA50 ✓')
    if gates:
        lines.append('门控校验：' + ' · '.join(gates))
    lines.append('仅本地策略观察参考，不构成自动下单。')
    return {
        **route,
        'requestId': request_id,
        'title': f'[看盘规则] {hit.symbol} · {hit.title}',
        'body': '\n'.join(lines),
    }


def format_defense_event(event: DefenseLineEvent, request_id: str, route: dict[str, Any]) -> dict[str, Any]:
    ev = event.evaluation
    title_suffix = DEFENSE_TITLES.get(event.event_type, '知行双线提醒')
    at = event.triggered_at.astimezone(BEIJING).strftime('%m-%d %H:%M:%S')
    lines = [
        f'监控周期：{ev.interval} · 数据源：{ev.source.upper()}',
        f'当前价格：{ev.current_price:g} USD（{at} 北京时间）',
    ]
    if ev.white_line is not None and ev.white_break_price is not None:
        dist_w = f'（距边界 {ev.dist_to_white_pct:+.2f}%）' if ev.dist_to_white_pct is not None else ''
        lines.append(f'白线(短)：{ev.white_line:.2f} · 临界边界 {ev.white_break_price:.2f} USD{dist_w}')
    if ev.yellow_line is not None and ev.yellow_break_price is not None:
        dist_y = f'（距边界 {ev.dist_to_yellow_pct:+.2f}%）' if ev.dist_to_yellow_pct is not None else ''
        lines.append(f'黄线(中)：{ev.yellow_line:.2f} · 临界边界 {ev.yellow_break_price:.2f} USD{dist_y}')
    if ev.reasons:
        lines.append(f'研判：{ev.reasons[0]}')
    return {
        **route,
        'requestId': request_id,
        'title': f'{ev.symbol} {title_suffix}',
        'body': '\n'.join(lines),
    }


def render_defense_snapshot(
    series: CandleSeries,
    ev: DefenseLineEvaluation,
    event_type: DefenseEventType | None = None,
    settings: AppSettings | None = None,
) -> bytes | None:
    """渲染附带知行白线、黄线及临界边界虚线的 K 线快照图，支持预警与按需回传共用。"""
    from PIL import Image, ImageDraw, ImageFont

    if series.source == 'mock' or series.symbol != ev.symbol:
        return None
    cleaned = sorted(
        (bar for bar in series.candles if all(isfinite(v) for v in (bar.open, bar.high, bar.low, bar.close))),
        key=lambda bar: bar.time,
    )
    if len(cleaned) < 20:
        return None
    bars = cleaned[-100:]
    closes = [bar.close for bar in cleaned]
    _, white_all = calc_double_ema(closes)
    yellow_all = calc_yellow_line(closes)
    white_vis = white_all[-len(bars):]
    yellow_vis = yellow_all[-len(bars):]

    settings = settings or AppSettings()
    up, down = ('#30d158', '#ff453a') if settings.color_scheme == 'us' else ('#ff453a', '#30d158')
    tz = BEIJING if settings.time_zone == 'cn' else ZoneInfo('America/New_York')
    zone_label = 'BJT' if settings.time_zone == 'cn' else 'ET'
    canvas = Image.new('RGB', (1100, 520), '#19191c')
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=17)
    title = ImageFont.load_default(size=22)
    muted = '#b5b5c0'
    badge = DEFENSE_TITLES.get(event_type, '知行双线') if event_type else '知行双线'
    draw.text((22, 17), f'{ev.symbol}  |  {series.interval}  |  {badge}', font=title, fill='#f2f2f5')
    draw.text((22, 48), f'Price {ev.current_price:g} USD   White {ev.white_line or 0:.2f}   Yellow {ev.yellow_line or 0:.2f}', font=font, fill=muted)
    draw.line((18, 103, 1081, 103), fill='#3a3a42')
    axis_y = 479
    draw.line((18, axis_y, 1081, axis_y), fill='#3a3a42')
    draw.line((1003, 103, 1003, axis_y), fill='#3a3a42')

    levels = [ev.current_price]
    for extra in (ev.white_break_price, ev.yellow_break_price):
        if extra is not None and isfinite(extra):
            levels.append(extra)
    levels.extend(v for v in white_vis if v is not None)
    levels.extend(v for v in yellow_vis if v is not None)
    low = min(min(bar.low for bar in bars), *levels)
    high = max(max(bar.high for bar in bars), *levels)
    span = max(high - low, 0.01)

    def y(price: float) -> int:
        return 449 - round((price - low) / span * 322)

    step = 950 / len(bars)

    def x(index: int) -> int:
        return round(28 + (index + 0.5) * step)

    for index in range(6):
        price = low + span * index / 5
        for left in range(18, 1003, 10):
            draw.line((left, y(price), min(left + 4, 1002), y(price)), fill='#2b2b31')
        draw.text((1015, y(price)), f'{price:.2f}', font=font, anchor='lm', fill=muted)
    for index in sorted({round((len(bars) - 1) * fraction / 5) for fraction in range(6)}):
        column = x(index)
        stamp = datetime.fromtimestamp(bars[index].time, UTC).astimezone(tz)
        label_x = max(22, min(column - 42, 890))
        label = stamp.strftime('%m-%d') if series.interval == '1d' else stamp.strftime('%m-%d %H:%M')
        draw.text((label_x, axis_y + 10), label, font=font, fill=muted)
    draw.text((1015, axis_y + 10), zone_label, font=font, fill=muted)

    width = max(2, min(8, int(step / 3)))
    for index, bar in enumerate(bars):
        column = x(index)
        color = up if bar.close >= bar.open else down
        draw.line((column, y(bar.high), column, y(bar.low)), fill=color, width=2)
        top, bottom = sorted((y(bar.open), y(bar.close)))
        draw.rectangle((column - width, top, column + width, max(top + 1, bottom)), fill=color)

    white_pts = [(x(i), y(v)) for i, v in enumerate(white_vis) if v is not None]
    if len(white_pts) >= 2:
        draw.line(white_pts, fill='#f8fafc', width=2)
    yellow_pts = [(x(i), y(v)) for i, v in enumerate(yellow_vis) if v is not None]
    if len(yellow_pts) >= 2:
        draw.line(yellow_pts, fill='#facc15', width=2)
    if ev.white_line is not None:
        draw.text((22, 76), f'White(Short) {ev.white_line:.2f}', font=font, fill='#f8fafc')
    if ev.yellow_line is not None:
        draw.text((260, 76), f'Yellow(Mid) {ev.yellow_line:.2f}', font=font, fill='#facc15')
    # 标出触发相关临界线
    ref_price = ev.yellow_break_price if (event_type and 'YELLOW' in event_type) else ev.white_break_price
    if ref_price is not None:
        ref_y = y(ref_price)
        ref_color = '#facc15' if (event_type and 'YELLOW' in event_type) else '#38bdf8'
        for left in range(18, 1003, 12):
            draw.line((left, ref_y, min(left + 6, 1002), ref_y), fill=ref_color, width=2)
    with BytesIO() as buffer:
        canvas.save(buffer, format='PNG', optimize=True)
        return buffer.getvalue()


def render_defense_chart(series: CandleSeries, event: DefenseLineEvent, settings: AppSettings | None = None) -> bytes | None:
    """渲染附带知行白线、黄线及临界边界虚线的 K 线快照图。"""
    return render_defense_snapshot(series, event.evaluation, event.event_type, settings)


def render_chart(series: CandleSeries, event: AlertEvent, settings: AppSettings | None = None) -> bytes | None:
    from PIL import Image, ImageDraw, ImageFont

    period = CHART_PERIODS.get(series.interval)
    if period is None or series.source == 'mock' or series.symbol != event.quote.symbol:
        return None
    cutoff = int(event.quote.updated_at.timestamp())
    # 各周期都以触发时刻截断，避免事后取图混入尚未收盘的价格。
    closed = sorted((bar for bar in series.candles if bar.time + period[0] <= cutoff and
                     all(isfinite(value) for value in (bar.open, bar.high, bar.low, bar.close))),
                    key=lambda bar: bar.time)
    bars = closed[-100:]
    if len(bars) < 2:
        return None
    # 和 GUI 一样先用完整历史计算均线，再裁出最近 100 根，避免左侧出现人为断点。
    closes = [bar.close for bar in closed]
    averages = [(window, color, _sma(closes, window)[-len(bars):])
                for window, color in ((5, '#fbbf24'), (20, '#38bdf8'))]
    show_indicators = series.interval in ('15m', '1h')
    bollinger: list[tuple[int, float, float]] = []
    rsi = _rsi(closes)[-len(bars):] if show_indicators else []
    if show_indicators:
        # BOLL(20,2) 中轨等于已绘制的 MA20。上下轨使用与 GUI 相同的总体标准差。
        first_visible = len(closed) - len(bars)
        for index, middle in enumerate(averages[1][2]):
            if middle is not None:
                end = first_visible + index + 1
                width = 2 * pstdev(closes[end - 20:end])
                bollinger.append((index, middle + width, middle - width))
    settings = settings or AppSettings()
    up, down = ('#30d158', '#ff453a') if settings.color_scheme == 'us' else ('#ff453a', '#30d158')
    tz = BEIJING if settings.time_zone == 'cn' else ZoneInfo('America/New_York')
    zone_label = 'BJT' if settings.time_zone == 'cn' else 'ET'
    canvas = Image.new('RGB', (1100, 656 if show_indicators else 520), '#19191c')
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=17)
    title = ImageFont.load_default(size=22)
    muted = '#b5b5c0'
    draw.text((22, 17), f'{event.quote.symbol}  |  {series.interval}  |  {series.source.upper()}', font=title, fill='#f2f2f5')
    draw.text((22, 48), f'Quote {event.quote.price:g} USD   Alert {event.alert.target_price:g} USD', font=font, fill=muted)
    draw.line((18, 103, 1081, 103), fill='#3a3a42')
    axis_y = 615 if show_indicators else 479
    draw.line((18, axis_y, 1081, axis_y), fill='#3a3a42')
    draw.line((1003, 103, 1003, axis_y), fill='#3a3a42')
    levels = [event.alert.target_price, event.quote.price]
    levels.extend(value for _, _, values in averages for value in values if value is not None)
    levels.extend(value for _, upper, lower in bollinger for value in (upper, lower))
    low = min(min(bar.low for bar in bars), *levels)
    high = max(max(bar.high for bar in bars), *levels)
    span = max(high - low, 0.01)

    def y(price: float) -> int:
        return 449 - round((price - low) / span * 322)

    step = 950 / len(bars)

    def x(index: int) -> int:
        return round(28 + (index + 0.5) * step)

    for index in range(6):
        price = low + span * index / 5
        for left in range(18, 1003, 10):
            draw.line((left, y(price), min(left + 4, 1002), y(price)), fill='#2b2b31')
        draw.text((1015, y(price)), f'{price:.2f}', font=font, anchor='lm', fill=muted)
    for index in sorted({round((len(bars) - 1) * fraction / 5) for fraction in range(6)}):
        column = x(index)
        for top in range(104, axis_y - 2, 10):
            draw.line((column, top, column, top + 4), fill='#2b2b31')
        stamp = datetime.fromtimestamp(bars[index].time, UTC).astimezone(tz)
        label_x = max(22, min(column - 48, 880))
        if len(bars) < 6 or index in (0, len(bars) - 1):
            label = stamp.strftime('%m-%d %H:%M')
        else:
            label = stamp.strftime('%H:%M')
        draw.text((label_x, axis_y + 10), label, font=font, fill=muted)
    draw.text((1015, axis_y + 10), zone_label, font=font, fill=muted)

    target_y = y(event.alert.target_price)
    for left in range(18, 1003, 12):
        draw.line((left, target_y, min(left + 6, 1002), target_y), fill='#0a84ff', width=2)
    width = max(2, min(8, int(step / 3)))
    max_volume = max((bar.volume or 0 for bar in bars), default=0)
    for index, bar in enumerate(bars):
        column = x(index)
        rising = bar.close >= bar.open
        color = up if rising else down
        if bar.volume and max_volume > 0:
            volume_color = '#245331' if color == '#30d158' else '#652d2b'
            draw.rectangle((column - width, 478 - max(1, round(60 * bar.volume / max_volume)),
                            column + width, 478), fill=volume_color)
        draw.line((column, y(bar.high), column, y(bar.low)), fill=color, width=2)
        top, bottom = sorted((y(bar.open), y(bar.close)))
        draw.rectangle((column - width, top, column + width, max(top + 1, bottom)), fill=color)
    for index, (window, color, values) in enumerate(averages):
        points = [(x(i), y(value)) for i, value in enumerate(values) if value is not None]
        if (last := values[-1]) is not None:
            draw.line(points, fill=color, width=2)
            draw.text((22 + index * 137, 76), f'MA{window}  {last:.2f}', font=font, fill=color)
    if show_indicators:
        band_color = '#818cf8'
        if bollinger:
            draw.line([(x(index), y(upper)) for index, upper, _ in bollinger], fill=band_color, width=2)
            draw.line([(x(index), y(lower)) for index, _, lower in bollinger], fill=band_color, width=2)
        boll_label = 'BOLL(20,2)  Upper / Lower'
        if bollinger:
            _, upper, lower = bollinger[-1]
            boll_label = f'BOLL(20,2)  {upper:.2f} / {lower:.2f}'
        draw.text((320, 76), boll_label, font=font, fill=band_color)
        draw.line((18, 484, 1081, 484), fill='#3a3a42')

        def rsi_y(value: float) -> int:
            return 602 - round(value * 0.89)

        for level in (30, 70):
            for left in range(18, 1003, 10):
                draw.line((left, rsi_y(level), min(left + 4, 1002), rsi_y(level)), fill='#64748b')
            draw.text((1015, rsi_y(level)), str(level), font=font, anchor='lm', fill=muted)
        rsi_color = '#c084fc'
        rsi_points = [(x(index), rsi_y(value)) for index, value in enumerate(rsi) if value is not None]
        if rsi_points:
            draw.line(rsi_points, fill=rsi_color, width=2)
        latest_rsi = rsi[-1]
        rsi_label = 'RSI(14)' if latest_rsi is None else f'RSI(14)  {latest_rsi:.2f}'
        draw.text((22, 491), rsi_label, font=font, fill=rsi_color)
    quote_y = y(event.quote.price)
    draw.ellipse((984, quote_y - 4, 992, quote_y + 4), fill='#ffca7b')
    with BytesIO() as buffer:
        canvas.save(buffer, format='PNG', optimize=True)
        return buffer.getvalue()


def join_chart_images(charts: list[bytes]) -> bytes:
    from PIL import Image

    if len(charts) == 1:
        return charts[0]
    sizes = []
    for chart in charts:
        with Image.open(BytesIO(chart)) as image:
            sizes.append(image.size)
    gap = 16
    canvas = Image.new('RGB', (max(width for width, _ in sizes),
                               sum(height for _, height in sizes) + gap * (len(sizes) - 1)), '#29292e')
    top = 0
    for chart, (_, height) in zip(charts, sizes):
        with Image.open(BytesIO(chart)) as image:
            canvas.paste(image, (0, top))
        top += height + gap
    with BytesIO() as buffer:
        canvas.save(buffer, format='PNG', optimize=True)
        return buffer.getvalue()


class RelayPublisher:
    def __init__(self, targets: RelayTargets, token: str, storage: 'Storage',
                 candles: Callable[[AlertEvent, Interval], Awaitable[CandleSeries]],
                 chart_settings: Callable[[], AppSettings] = AppSettings,
                 defense_candles: Callable[[str, Interval], Awaitable[CandleSeries]] | None = None) -> None:
        self.route = targets.route()
        self.origin = targets.origin
        self.token = token
        self.storage = storage
        self.candles = candles
        self.chart_settings = chart_settings
        self.defense_candles = defense_candles

    async def feedback_request(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.post(self.origin + '/api/apps/' + endpoint, json=payload,
                                         headers={'Authorization': f'Bearer {self.token}'})
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError('反馈接口返回格式无效')
            return result

    async def test_push(self) -> tuple[int, int]:
        # 测试沿用当前通知组权限，不创建或触发任何价格预警。
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.post(self.origin + '/api/apps/test-push', json=self.route,
                                         headers={'Authorization': f'Bearer {self.token}'})
            response.raise_for_status()
            results = response.json()['results']
            if not isinstance(results, list) or not all(
                isinstance(item, dict) and isinstance(item.get('accepted'), bool) for item in results
            ):
                raise ValueError('测试推送结果格式无效')
            return sum(item['accepted'] for item in results), len(results)

    def _build_feedback(
        self,
        row_id: str,
        created: int,
        symbol: str,
        option_ids: list[AlertFeedbackOptionId],
        question_template: str,
    ) -> dict[str, Any] | None:
        """按可视化规则构造预警后的单选追问体；无防线数据源时自动跳过知行双线图选项。"""
        options = [
            {'id': opt_id, 'label': FEEDBACK_OPTION_LABELS[opt_id]}
            for opt_id in option_ids
            if opt_id in FEEDBACK_OPTION_LABELS and (opt_id != 'defense_chart' or self.defense_candles is not None)
        ]
        if not options:
            return None
        question = question_template.replace('{symbol}', symbol).strip() or f'{symbol} 预警已触发，是否需要补充以下信息？'
        return {
            'taskId': row_id,
            'round': 1,
            'mode': 'choice',
            'policy': 'first',
            'question': question,
            'options': options,
            'deadlineAt': (created + ALERT_REPLY_WINDOW) * 1000,
        }

    async def payload(self, row: dict[str, Any]) -> dict[str, Any]:
        if row['payload']:
            return json.loads(row['payload'])
        notif_settings = self.storage.notification_settings()
        followup = notif_settings.alert_followup
        if row.get('kind') == 'hsbc_session':
            session_data = json.loads(row['event'])
            payload = format_hsbc_session_event(session_data, row['id'], json.loads(row['route']))
            return json.loads(self.storage.freeze_relay_payload(row['id'], json.dumps(payload, ensure_ascii=False)))
        if row.get('kind') == 'watch_rule':
            rule_event = WatchRuleEvent.model_validate_json(row['event'])
            payload = format_watch_rule_event(rule_event, row['id'], json.loads(row['route']))
            return json.loads(self.storage.freeze_relay_payload(row['id'], json.dumps(payload, ensure_ascii=False)))
        if row.get('kind') == 'sim_signal':
            sim_data = json.loads(row['event'])
            route = json.loads(row['route'])
            side_cn = '模拟买入' if sim_data.get('side') == 'BUY' else '模拟卖出'
            sym = sim_data.get('symbol', row.get('symbol', ''))
            price = sim_data.get('price', 0)
            shares = sim_data.get('shares', 0)
            model_ver = sim_data.get('model_version', '')
            reason_cn = sim_data.get('summary_cn', row.get('summary', ''))
            payload = {
                'requestId': row['id'],
                'groupId': route['groupId'],
                **({'deviceIds': route['deviceIds']} if route.get('deviceIds') else {}),
                'title': f'[模型模拟盘] {sym} {side_cn} {shares} 股 @ ${price}',
                'body': (
                    f'标的：{sym} | 动作：{side_cn} {shares} 股 | 参考价：${price}\n'
                    f'模型版本：{model_ver}（零费率纯净沙盒 · 不涉及汇丰真实下单）\n'
                    f'决策依据：{reason_cn}'
                ),
            }
            return json.loads(self.storage.freeze_relay_payload(row['id'], json.dumps(payload, ensure_ascii=False)))
        if row.get('kind') == 'defense_line':
            defense_event = DefenseLineEvent.model_validate_json(row['event'])
            payload = format_defense_event(defense_event, row['id'], json.loads(row['route']))
            notif_cfg = notif_settings.defense_lines
            if notif_cfg.attach_chart and self.defense_candles is not None:
                try:
                    async with asyncio.timeout(6):
                        series = await self.defense_candles(defense_event.evaluation.symbol, defense_event.evaluation.interval)
                        png = await asyncio.to_thread(render_defense_chart, series, defense_event, self.chart_settings())
                        if png and 0 < len(png) <= 4 * 1024 * 1024:
                            payload['image'] = {'type': 'image/png', 'base64': base64.b64encode(png).decode('ascii')}
                except Exception as error:
                    log.info('Ras 防线 K 线附图不可用（%s）', type(error).__name__)
            if followup.enabled and followup.apply_to_defense_lines:
                fb = self._build_feedback(
                    row['id'],
                    row['created'],
                    defense_event.evaluation.symbol,
                    followup.defense_line_options,
                    followup.question_template,
                )
                if fb:
                    payload['feedback'] = fb
            return json.loads(self.storage.freeze_relay_payload(row['id'], json.dumps(payload, ensure_ascii=False)))
        event = AlertEvent.model_validate_json(row['event'])
        payload = format_alert(event, row['id'], json.loads(row['route']))
        should_ask = event.alert.ask_feedback or (followup.enabled and followup.apply_to_all_price_alerts)
        if should_ask and followup.enabled:
            fb = self._build_feedback(
                row['id'],
                row['created'],
                event.alert.symbol,
                followup.price_alert_options,
                followup.question_template,
            )
            if fb:
                payload['feedback'] = fb
        async def chart(interval: Interval) -> tuple[bytes, str] | None:
            try:
                async with asyncio.timeout(5):
                    series = await self.candles(event, interval)
                    if series.interval == interval:
                        png = await asyncio.to_thread(render_chart, series, event, settings)
                        if png is not None:
                            return png, series.source.upper()
            except Exception as error:
                log.info('Ras %s K 线不可用（%s）', interval, type(error).__name__)
            return None

        # 并行取图。某个行情周期超时，仍可以发送其余周期，且只生成一条通知。
        png = b''
        charts: list[tuple[bytes, str] | None] = []
        try:
            settings = self.chart_settings()
            charts = await asyncio.gather(*(chart(interval) for interval in CHART_PERIODS))
            images = [result[0] for result in charts if result is not None]
            if images:
                png = await asyncio.to_thread(join_chart_images, images)
        except (ValueError, OSError) as error:
            log.info('Ras K 线附件不可用（%s）', type(error).__name__)
        if 0 < len(png) <= 4 * 1024 * 1024:
            payload['image'] = {'type': 'image/png', 'base64': base64.b64encode(png).decode('ascii')}
            payload['body'] += '\nK 线截至触发时最近已收盘的价格柱'
            for (_, label), result in zip(CHART_PERIODS.values(), charts):
                payload['body'] += f'\n{label} K 线：{result[1] if result else "暂不可用"}'
        else:
            payload['body'] += '\nK 线附件暂不可用'
        # 首次网络请求前固定消息和附件，后续重试复用相同请求编号与内容。
        return json.loads(self.storage.freeze_relay_payload(row['id'], json.dumps(payload, ensure_ascii=False)))

    async def deliver(self, client: httpx.AsyncClient, row: dict[str, Any]) -> None:
        now = int(time())
        if row['created'] + ALERT_REPLY_WINDOW <= now:
            self.storage.finish_relay(row['id'], state='failed', message='发送期限已过')
            return
        payload = await self.payload(row)
        wants_feedback = 'feedback' in payload
        endpoint = 'feedback-messages' if wants_feedback else 'messages'
        status = 0
        try:
            response = await client.post(self.origin + '/api/apps/' + endpoint, json=payload,
                                         headers={'Authorization': f'Bearer {self.token}'})
            status = response.status_code
        except httpx.HTTPError:
            pass
        if status in (200, 202):
            try:
                result = response.json()
                relay_id = str(UUID(result['id']))
                if wants_feedback and result.get('feedback') is not True:
                    raise ValueError('反馈未登记')
            except (ValueError, KeyError, TypeError):
                # 服务器可能已收到，使用同一请求再次核对。
                status = 0
            else:
                symbol: str | None = None
                if wants_feedback:
                    if row.get('kind') == 'defense_line':
                        symbol = DefenseLineEvent.model_validate_json(row['event']).evaluation.symbol
                    else:
                        symbol = AlertEvent.model_validate_json(row['event']).alert.symbol
                self.storage.finish_relay(row['id'], state='accepted', message=relay_id, feedback_symbol=symbol)
                return
        attempts = row['attempts'] + 1
        if (not status or status in (408, 429) or status >= 500) and attempts < 8:
            self.storage.finish_relay(row['id'], state='queued', message=f'HTTP {status}' if status else '连接中断',
                                      next_at=now + 30 * 2 ** (attempts - 1))
        else:
            self.storage.finish_relay(row['id'], state='failed', message=f'HTTP {status}' if status else '连接中断')

    async def alert_result(self, client: httpx.AsyncClient, row: dict[str, Any], route: dict[str, Any]) -> dict[str, Any] | None:
        response = await client.post(self.origin + '/api/apps/feedback', json={'id': row['message_id']},
                                     headers={'Authorization': f'Bearer {self.token}'})
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or (
            result.get('id'), result.get('taskId'), result.get('round'), result.get('groupId')
        ) != (row['message_id'], row['request_id'], 1, route['groupId']):
            raise ValueError('反馈回复与原预警不匹配')
        if result.get('status') in ('expired', 'unavailable'):
            self.storage.finish_alert_result(row['request_id'], 'closed')
            return None
        if result.get('status') == 'pending':
            self.storage.finish_alert_result(row['request_id'], 'waiting', next_at=int(time()) + 6)
            return None
        replies = result.get('replies')
        if result.get('status') != 'answered' or not isinstance(replies, list) or len(replies) != 1 or not isinstance(replies[0], dict):
            raise ValueError('反馈回复数量无效')
        answer = replies[0]
        kind = answer.get('optionId')
        if kind not in ('positions', 'orders', 'defense_chart'):
            raise ValueError('反馈回复选项无效')
        try:
            device = str(UUID(answer.get('deviceId', '')))
        except (ValueError, AttributeError, TypeError) as error:
            raise ValueError('反馈回复设备无效') from error
        # 仅回传给实际作答且仍在本机发件设置允许范围内的设备。
        if route.get('deviceIds') and device not in route['deviceIds']:
            raise ValueError('反馈回复设备与原预警不匹配')
        self.check_result_target(route['groupId'], [device])
        symbol = row['symbol']
        if kind == 'defense_chart':
            result_payload = await self._build_defense_chart_reply(row['request_id'], route['groupId'], device, symbol)
            return self.storage.freeze_alert_result(row['request_id'], result_payload)
        png = await asyncio.to_thread(render_alert_snapshot, self.storage, symbol, kind, datetime.now(UTC))
        result_payload = {
            'requestId': f"{row['request_id']}-result",
            'groupId': route['groupId'],
            'deviceIds': [device],
            'title': f'{symbol} {"持仓信息" if kind == "positions" else "挂单信息"}',
            'body': '打开通知查看本机记录的快照。数据更新时间见附件。',
            'image': {'type': 'image/png', 'base64': base64.b64encode(png).decode('ascii')},
        }
        return self.storage.freeze_alert_result(row['request_id'], result_payload)

    async def _build_defense_chart_reply(
        self,
        request_id: str,
        group_id: str,
        device_id: str,
        symbol: str,
    ) -> dict[str, Any]:
        """按用户选择实时计算知行双线评估并渲染回传附图。"""
        base: dict[str, Any] = {
            'requestId': f'{request_id}-result',
            'groupId': group_id,
            'deviceIds': [device_id],
            'title': f'{symbol} 知行双线图',
        }
        if self.defense_candles is None:
            base['body'] = '当前后端未配置知行双线行情源，暂时无法生成附图。'
            return base
        dl_cfg = self.storage.notification_settings().defense_lines
        try:
            async with asyncio.timeout(8):
                series = await self.defense_candles(symbol, dl_cfg.interval)
        except Exception:
            base['body'] = f'拉取 {symbol} {dl_cfg.interval} K 线超时或失败，请稍后在看盘端查看。'
            return base
        ev = evaluate_defense_lines(
            symbol,
            dl_cfg.interval,
            series.candles,
            source=series.source,
            warn_threshold_pct=dl_cfg.warn_threshold_pct,
        )
        lines = [
            f'周期：{dl_cfg.interval} · 现价 {ev.current_price:g} USD · {ev.source.upper()}',
        ]
        if ev.white_line is not None and ev.white_break_price is not None:
            dist_w = f'（距边界 {ev.dist_to_white_pct:+.2f}%）' if ev.dist_to_white_pct is not None else ''
            lines.append(f'白线(短)：{ev.white_line:.2f} · 边界 {ev.white_break_price:.2f} USD{dist_w}')
        if ev.yellow_line is not None and ev.yellow_break_price is not None:
            dist_y = f'（距边界 {ev.dist_to_yellow_pct:+.2f}%）' if ev.dist_to_yellow_pct is not None else ''
            lines.append(f'黄线(中)：{ev.yellow_line:.2f} · 边界 {ev.yellow_break_price:.2f} USD{dist_y}')
        if ev.reasons:
            lines.append(f'研判：{ev.reasons[0]}')
        png = await asyncio.to_thread(render_defense_snapshot, series, ev, None, self.chart_settings())
        if png and 0 < len(png) <= 4 * 1024 * 1024:
            base['image'] = {'type': 'image/png', 'base64': base64.b64encode(png).decode('ascii')}
        else:
            lines.append('注：当前实盘 K 线不足，暂无法生成知行双线附图。')
        base['body'] = '\n'.join(lines)
        return base

    def check_result_target(self, group: str, devices: list[str]) -> None:
        if group != self.route['groupId'] or (
            self.route.get('deviceIds') and not set(devices).issubset(self.route['deviceIds'])
        ):
            raise ValueError('反馈回复目标与当前通知配置不一致')

    async def follow_alert_reply(self, client: httpx.AsyncClient, row: dict[str, Any]) -> None:
        request_id, now = row['request_id'], int(time())
        if row['created'] + ALERT_REPLY_WINDOW + ALERT_RESULT_GRACE <= now:
            self.storage.finish_alert_result(request_id, 'closed')
            return
        try:
            route = json.loads(row['route'])
            if route['groupId'] != self.route['groupId']:
                raise ValueError('反馈通知组已更改')
            payload = json.loads(row['payload']) if row['payload'] else await self.alert_result(client, row, route)
            if payload is None:
                return
            self.check_result_target(payload['groupId'], payload['deviceIds'])
            response = await client.post(self.origin + '/api/apps/messages', json=payload,
                                         headers={'Authorization': f'Bearer {self.token}'})
            response.raise_for_status()
            try:
                UUID(response.json()['id'])
            except (KeyError, ValueError, TypeError, AttributeError) as error:
                # 接收结果不明时用已固定的同一快照和编号重试。
                raise httpx.ReadError('回传通知状态不明') from error
        except (httpx.HTTPError, OSError) as error:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else 0
            attempts = row['attempts'] + 1
            if attempts < 8 and (not status or status in (408, 429) or status >= 500):
                self.storage.finish_alert_result(request_id, 'waiting', now + 10 * 2 ** (attempts - 1), attempts)
            else:
                self.storage.finish_alert_result(request_id, 'failed')
            return
        except (KeyError, TypeError, ValueError):
            self.storage.finish_alert_result(request_id, 'failed')
            return
        self.storage.finish_alert_result(request_id, 'sent')

    async def run(self) -> None:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            while True:
                try:
                    batch = self.storage.relay_due(int(time()))
                    for row in batch:
                        await self.deliver(client, row)
                    for row in self.storage.relay_alert_replies_due(int(time())):
                        await self.follow_alert_reply(client, row)
                except Exception as error:
                    log.warning('Ras 预警发送队列暂不可用（%s）', type(error).__name__)
                await asyncio.sleep(2)
