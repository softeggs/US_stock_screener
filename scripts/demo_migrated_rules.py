"""迁入规则历史数据库实时逐柱回放 Demo 与 K 线图渲染脚本。

设计目标：
1. 以只读模式连接本地 DuckDB 数仓（默认 ~/.us_stock_screener/registry/market_warehouse.duckdb），
   在默认非 Holdout 区间（2024-01-01 ~ 2026-03-31）内逐柱回放生产环境 watch_rules 实现，
   严禁触碰 2026-04-01 及以后的 Holdout 数据。
2. 对每根已闭合 K 线仅截取历史切片 seq[:i+1] 调用 rule.evaluate()，确保零前视偏差。
3. 为 7 条迁入规则与 1 组多规则 AND 共振场景各挑选 1 个最具代表性的真实历史触发点，
   输出结构化 JSON 与高清暗色系 Pillow K 线触发点示意图。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import duckdb
from PIL import Image, ImageDraw, ImageFont

# 将 backend 加入导入路径，确保直接复用生产环境规则逻辑与指标实现。
ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / 'backend'
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.cross_predictor import _rsi, _sma  # noqa: E402
from app.schemas import Candle, Interval, WatchRuleHit  # noqa: E402
from app.watch_rules.base import WatchRuleConfig, WatchRuleHandler, closed_time  # noqa: E402
from app.watch_rules.custom_condition.rule import CustomConditionRule  # noqa: E402
from app.watch_rules.event_calendar.rule import EventCalendarRule  # noqa: E402
from app.watch_rules.low_vol_leader.rule import LowVolLeaderRule  # noqa: E402
from app.watch_rules.ma_squeeze_breakout.rule import MaSqueezeBreakoutRule  # noqa: E402
from app.watch_rules.platform_breakout.rule import PlatformBreakoutRule  # noqa: E402
from app.watch_rules.rsi_midline_pullback.rule import RsiMidlinePullbackRule  # noqa: E402
from app.watch_rules.volume_surge.rule import VolumeSurgeRule  # noqa: E402

NY = ZoneInfo('America/New_York')
CST = ZoneInfo('Asia/Shanghai')
DEFAULT_DB = Path.home() / '.us_stock_screener' / 'registry' / 'market_warehouse.duckdb'
DEFAULT_SYMBOLS: tuple[str, ...] = (
    'NVDA', 'AMD', 'AVGO', 'MSFT', 'META', 'GOOGL', 'AMZN',
    'MU', 'PLTR', 'TSM', 'INTC', 'SNDK', 'ORCL', 'ANET',
)
# 按用户自选与高关注度科技股排序，便于挑选最具代表性的 Demo 触发点。
PREFERRED_SYMBOLS: tuple[str, ...] = (
    'NVDA', 'AVGO', 'MSFT', 'META', 'AMD', 'MU', 'PLTR',
    'GOOGL', 'AMZN', 'TSM', 'ORCL', 'ANET', 'INTC', 'SNDK',
)

# 真实公开历史事件日程（用于离线演示 event_calendar 规则的提前提醒窗口触发）。
DEMO_CALENDAR_EVENTS: list[dict[str, Any]] = [
    {'symbol': 'NVDA', 'event_type': '财报', 'remind_date': '2025-11-19', 'lead_days': 3, 'note': 'FY26 Q3 盘后财报（历史回放示例）'},
    {'symbol': 'NVDA', 'event_type': '财报', 'remind_date': '2026-02-25', 'lead_days': 3, 'note': 'FY26 Q4 盘后财报（历史回放示例）'},
    {'symbol': 'NVDA', 'event_type': 'FOMC', 'remind_date': '2026-01-28', 'lead_days': 3, 'note': '美联储议息决议（历史回放示例）'},
    {'symbol': 'MSFT', 'event_type': '财报', 'remind_date': '2026-01-28', 'lead_days': 3, 'note': 'FY26 Q2 盘后财报（历史回放示例）'},
]


@dataclass
class TriggerRecord:
    """单次规则实时逐柱命中的结构化快照。"""
    demo_key: str
    rule_id: str
    rule_name: str
    symbol: str
    interval: Interval
    bar_index: int
    bar_time: int
    closed_ts: int
    time_et: str
    time_cst: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    title: str
    details: dict[str, Any]
    forward_5: float | None = None
    forward_10: float | None = None
    forward_20: float | None = None
    max_gain_20: float | None = None
    max_dd_20: float | None = None
    extra_hits: list[dict[str, Any]] | None = None


def _parse_date_ts(text: str, *, end_of_day: bool = False) -> int:
    d = date.fromisoformat(text)
    t = time(23, 59, 59) if end_of_day else time(0, 0, 0)
    return int(datetime.combine(d, t, tzinfo=NY).timestamp())


def _fmt_ts(ts: int) -> tuple[str, str]:
    dt = datetime.fromtimestamp(ts, UTC)
    return (
        dt.astimezone(NY).strftime('%Y-%m-%d %H:%M ET'),
        dt.astimezone(CST).strftime('%Y-%m-%d %H:%M CST'),
    )


def _find_font_path() -> str | None:
    """按清晰度优先级探测 macOS 中文字体，避免 Pillow 绘制中文时出现方块乱码。"""
    candidates = (
        '/System/Library/Fonts/Hiragino Sans GB.ttc',
        '/System/Library/Fonts/STHeiti Medium.ttc',
        '/System/Library/Fonts/PingFang.ttc',
        '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
        '/Library/Fonts/Arial Unicode.ttf',
    )
    for cand in candidates:
        if Path(cand).is_file():
            return cand
    return None


def _load_fonts() -> dict[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    path = _find_font_path()
    if path is None:
        base = ImageFont.load_default()
        return {'title': base, 'subtitle': base, 'body': base, 'small': base, 'badge': base}
    return {
        'title': ImageFont.truetype(path, 22),
        'subtitle': ImageFont.truetype(path, 14),
        'body': ImageFont.truetype(path, 13),
        'small': ImageFont.truetype(path, 11),
        'badge': ImageFont.truetype(path, 12),
    }


def load_bars_readonly(
    db_path: Path,
    symbols: list[str],
    interval: Interval,
    start_ts: int,
    end_ts: int,
) -> dict[str, list[Candle]]:
    """只读读取 DuckDB 中指定区间与预热窗口内的常规时段 K 线。"""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        placeholders = ', '.join(['?'] * len(symbols))
        # 日线多取 180 天预热以确保 MA60/RSI14 完整；小时线多取 14 天预热。
        warmup_sec = 180 * 86400 if interval == '1d' else 14 * 86400
        query = f"""
            SELECT symbol, time, open, high, low, close, volume
            FROM bars
            WHERE interval = ?
              AND is_rth = TRUE
              AND symbol IN ({placeholders})
              AND time >= ?
              AND time <= ?
            ORDER BY symbol, time
        """
        rows = con.execute(query, [interval, *symbols, start_ts - warmup_sec, end_ts]).fetchall()
    finally:
        con.close()

    out: dict[str, list[Candle]] = {sym: [] for sym in symbols}
    for sym, ts, o, h, l, c, v in rows:
        out.setdefault(sym, []).append(
            Candle(
                time=int(ts),
                open=float(o),
                high=float(h),
                low=float(l),
                close=float(c),
                volume=float(v or 0),
            )
        )
    return out


def _compute_forward_stats(seq: list[Candle], idx: int) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """计算触发柱收盘后的客观历史演进（仅供复盘说明，不构成未来预测）。"""
    entry = seq[idx].close
    if entry <= 0:
        return None, None, None, None, None

    def ret_at(offset: int) -> float | None:
        target = idx + offset
        if target >= len(seq):
            return None
        return round((seq[target].close - entry) / entry * 100.0, 2)

    window = seq[idx + 1 : min(len(seq), idx + 21)]
    max_gain: float | None = None
    max_dd: float | None = None
    if window:
        max_hi = max(b.high for b in window)
        min_lo = min(b.low for b in window)
        max_gain = round((max_hi - entry) / entry * 100.0, 2)
        max_dd = round((min_lo - entry) / entry * 100.0, 2)
    return ret_at(5), ret_at(10), ret_at(20), max_gain, max_dd


def _build_record(
    demo_key: str,
    rule_name: str,
    symbol: str,
    interval: Interval,
    seq: list[Candle],
    idx: int,
    hit: WatchRuleHit,
    extra_hits: list[dict[str, Any]] | None = None,
) -> TriggerRecord:
    bar = seq[idx]
    time_et, time_cst = _fmt_ts(hit.closed_ts)
    f5, f10, f20, mg20, mdd20 = _compute_forward_stats(seq, idx)
    return TriggerRecord(
        demo_key=demo_key,
        rule_id=hit.rule_id,
        rule_name=rule_name,
        symbol=symbol,
        interval=interval,
        bar_index=idx,
        bar_time=bar.time,
        closed_ts=hit.closed_ts,
        time_et=time_et,
        time_cst=time_cst,
        open=round(bar.open, 4),
        high=round(bar.high, 4),
        low=round(bar.low, 4),
        close=round(bar.close, 4),
        volume=round(float(bar.volume or 0), 0),
        title=hit.title,
        details=hit.details,
        forward_5=f5,
        forward_10=f10,
        forward_20=f20,
        max_gain_20=mg20,
        max_dd_20=mdd20,
        extra_hits=extra_hits,
    )


def replay_rule(
    demo_key: str,
    rule: WatchRuleHandler,
    cfg: WatchRuleConfig,
    interval: Interval,
    bars_map: dict[str, list[Candle]],
    start_ts: int,
    end_ts: int,
    *,
    dedup_bars: int = 8,
    score_fn: Callable[[TriggerRecord], tuple[Any, ...]] | None = None,
) -> tuple[int, int, dict[str, int], TriggerRecord | None]:
    """逐柱回放单个规则，返回总命中数、覆盖标的数、每标的计数与精选代表记录。"""
    norm_cfg = rule.normalize(cfg)
    total_hits = 0
    per_symbol: dict[str, int] = {}
    candidates: list[TriggerRecord] = []

    for sym, seq in bars_map.items():
        if len(seq) < 30:
            continue
        last_hit_idx = -10_000
        # 仅保留窗口内的逐柱评估，前序柱作为指标预热切片。
        for i in range(25, len(seq)):
            bar = seq[i]
            if bar.time < start_ts or bar.time > end_ts:
                continue
            now_ts = closed_time(bar.time, interval) + 60
            # 为性能考虑，仅传入足以覆盖所有指标的最近历史切片（<= 160 根）。
            slice_start = max(0, i - 159)
            hit = rule.evaluate(sym, norm_cfg, {interval: seq[slice_start : i + 1]}, 'alpaca', now_ts)
            if hit is None:
                continue
            total_hits += 1
            per_symbol[sym] = per_symbol.get(sym, 0) + 1
            # 同一标的冷却去重，避免连续多日重复选同一波段。
            if i - last_hit_idx >= dedup_bars:
                last_hit_idx = i
                candidates.append(_build_record(demo_key, rule.definition.name, sym, interval, seq, i, hit))

    if not candidates:
        return total_hits, len(per_symbol), per_symbol, None

    def default_score(rec: TriggerRecord) -> tuple[Any, ...]:
        pref = PREFERRED_SYMBOLS.index(rec.symbol) if rec.symbol in PREFERRED_SYMBOLS else 999
        has_fwd = 1 if rec.forward_20 is not None else 0
        # 优先选取存在完整 +20 根后续观察窗口、且靠近期明星股的样本。
        return (has_fwd, -pref, rec.bar_time)

    chosen = max(candidates, key=score_fn or default_score)
    return total_hits, len(per_symbol), per_symbol, chosen


def replay_event_calendar(
    bars_map: dict[str, list[Candle]],
    start_ts: int,
    end_ts: int,
) -> tuple[int, int, dict[str, int], TriggerRecord | None]:
    """按交易日逐日回放离线关键日历提醒规则。"""
    rule = EventCalendarRule()
    cfg = rule.normalize(WatchRuleConfig(
        enabled=False,
        params={'events_json': json.dumps(DEMO_CALENDAR_EVENTS, ensure_ascii=False)},
    ))
    total_hits = 0
    per_symbol: dict[str, int] = {}
    chosen: TriggerRecord | None = None

    for sym in ('NVDA', 'MSFT'):
        seq = bars_map.get(sym, [])
        for i, bar in enumerate(seq):
            if bar.time < start_ts or bar.time > end_ts:
                continue
            now_ts = closed_time(bar.time, '1d')
            hit = rule.evaluate(sym, cfg, {}, 'local', now_ts)
            if hit is None:
                continue
            total_hits += 1
            per_symbol[sym] = per_symbol.get(sym, 0) + 1
            # 优先挑选 NVDA 2026-02-25 财报 T-1 或 T-2 窗口作为代表性 Demo。
            if sym == 'NVDA' and hit.details.get('primary', {}).get('remind_date') == '2026-02-25':
                if hit.details.get('days_left') in (1, 2):
                    chosen = _build_record('demo_03_event_calendar', rule.definition.name, sym, '1d', seq, i, hit)
            elif chosen is None:
                chosen = _build_record('demo_03_event_calendar', rule.definition.name, sym, '1d', seq, i, hit)
    return total_hits, len(per_symbol), per_symbol, chosen


def replay_resonance(
    bars_map: dict[str, list[Candle]],
    start_ts: int,
    end_ts: int,
) -> tuple[int, int, dict[str, int], TriggerRecord | None]:
    """模拟 scan_batch(mode='and', min_hits=2) 在历史日线上检索同柱多规则共振点。"""
    rules: list[tuple[WatchRuleHandler, WatchRuleConfig]] = [
        (PlatformBreakoutRule(), WatchRuleConfig(enabled=False)),
        (MaSqueezeBreakoutRule(), WatchRuleConfig(enabled=False)),
        (RsiMidlinePullbackRule(), WatchRuleConfig(enabled=False)),
        (LowVolLeaderRule(), WatchRuleConfig(enabled=False)),
        (VolumeSurgeRule(), WatchRuleConfig(enabled=False, params={
            'interval': '1d', 'lookback_bars': 20, 'min_vol_ratio': 1.5,
            'direction': 'up', 'min_change_pct': 1.0, 'max_bar_age_bars': 2,
        })),
    ]
    norm_rules = [(r, r.normalize(c)) for r, c in rules]
    total_hits = 0
    per_symbol: dict[str, int] = {}
    candidates: list[TriggerRecord] = []

    for sym, seq in bars_map.items():
        if len(seq) < 70:
            continue
        last_hit_idx = -10_000
        for i in range(60, len(seq)):
            bar = seq[i]
            if bar.time < start_ts or bar.time > end_ts:
                continue
            now_ts = closed_time(bar.time, '1d') + 60
            slice_seq = seq[max(0, i - 159) : i + 1]
            hits: list[WatchRuleHit] = []
            for r, cfg in norm_rules:
                h = r.evaluate(sym, cfg, {'1d': slice_seq}, 'alpaca', now_ts)
                if h is not None:
                    hits.append(h)
            if len(hits) >= 2:
                total_hits += 1
                per_symbol[sym] = per_symbol.get(sym, 0) + 1
                if i - last_hit_idx >= 10:
                    last_hit_idx = i
                    names = [
                        next(r.definition.name for r, _ in norm_rules if r.definition.id == h.rule_id)
                        for h in hits
                    ]
                    merged_hit = WatchRuleHit(
                        rule_id='batch_resonance',
                        version='1.0.0',
                        symbol=sym,
                        interval='1d',
                        source='alpaca',
                        closed_ts=closed_time(bar.time, '1d'),
                        title=f"AND 共振命中 {len(hits)} 条：{' + '.join(names)}",
                        stage='confirmed',
                        risk_valid=True,
                        details={
                            'hit_count': len(hits),
                            'rule_ids': [h.rule_id for h in hits],
                            'rule_names': names,
                            'reference_price': bar.close,
                            'sub_titles': [h.title for h in hits],
                            'disclaimer': '多规则同柱共振演示，对应扫描页 scan_batch(mode=and)。',
                        },
                    )
                    extra = [{'rule_id': h.rule_id, 'title': h.title, 'details': h.details} for h in hits]
                    candidates.append(
                        _build_record('demo_08_resonance', '多规则 AND 共振', sym, '1d', seq, i, merged_hit, extra_hits=extra)
                    )

    if not candidates:
        return total_hits, len(per_symbol), per_symbol, None

    def score_res(rec: TriggerRecord) -> tuple[Any, ...]:
        pref = PREFERRED_SYMBOLS.index(rec.symbol) if rec.symbol in PREFERRED_SYMBOLS else 999
        hit_cnt = int(rec.details.get('hit_count', 0))
        has_fwd = 1 if rec.forward_20 is not None else 0
        # 优先展示命中规则数 >= 3 或含突破+放量的高辨识度共振样本。
        rule_ids = set(rec.details.get('rule_ids', []))
        has_breakout = 1 if ('platform_breakout' in rule_ids or 'ma_squeeze_breakout' in rule_ids) else 0
        return (hit_cnt >= 3, has_breakout, has_fwd, -pref, rec.bar_time)

    return total_hits, len(per_symbol), per_symbol, max(candidates, key=score_res)


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: tuple[int, int, int, int] | tuple[int, int, int],
    width: int = 1,
    dash: int = 8,
    gap: int = 5,
) -> None:
    if y1 == y2:
        x = x1
        while x < x2:
            draw.line([(x, y1), (min(x + dash, x2), y2)], fill=color, width=width)
            x += dash + gap
    elif x1 == x2:
        y = y1
        while y < y2:
            draw.line([(x1, y), (x2, min(y + dash, y2))], fill=color, width=width)
            y += dash + gap


def _hex_to_rgb(hx: str, default: tuple[int, int, int] = (56, 189, 248)) -> tuple[int, int, int]:
    h = hx.lstrip('#')
    if len(h) != 6:
        return default
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return default


def render_trigger_chart(
    out_path: Path,
    rec: TriggerRecord,
    seq: list[Candle],
    *,
    badge_text: str,
    accent_hex: str,
    summary_lines: list[str],
    subchart_mode: str = 'volume',
    box_days: int = 0,
    show_mas: tuple[int, ...] = (5, 10, 20),
) -> None:
    """用 Pillow 绘制 1280x720 暗色系 Liquid Glass 风格 K 线触发点 Demo 图。"""
    W, H = 1280, 720
    bg = (14, 15, 19)
    panel = (22, 24, 30)
    border = (48, 52, 64)
    grid = (36, 39, 49)
    text_main = (241, 245, 249)
    text_sub = (148, 163, 184)
    green = (48, 209, 88)
    red = (255, 69, 58)
    accent = _hex_to_rgb(accent_hex)

    img = Image.new('RGBA', (W, H), (*bg, 255))
    overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    odraw = ImageDraw.Draw(overlay)
    fonts = _load_fonts()

    # 顶栏与主图/副图/底部摘要布局。
    draw.rounded_rectangle([18, 16, W - 18, 92], radius=14, fill=(*panel, 255), outline=(*border, 255), width=1)
    draw.rounded_rectangle([18, 104, W - 18, 492], radius=14, fill=(*panel, 255), outline=(*border, 255), width=1)
    draw.rounded_rectangle([18, 504, W - 18, 634], radius=14, fill=(*panel, 255), outline=(*border, 255), width=1)
    draw.rounded_rectangle([18, 646, W - 18, H - 14], radius=14, fill=(*panel, 255), outline=(*border, 255), width=1)

    # 顶栏内容：规则徽章（画在 overlay 上以实现真正的半透明效果）+ 标题 + 触发时间 + 后续客观演进胶囊。
    badge_w = max(86, len(badge_text) * 14 + 16)
    odraw.rounded_rectangle([34, 30, 34 + badge_w, 56], radius=12, fill=(*accent, 45), outline=(*accent, 190), width=1)
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)
    overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    draw.text((48, 36), badge_text, font=fonts['badge'], fill=accent)
    title_x = 48 + badge_w
    draw.text((title_x, 28), f'{rec.rule_name}  ·  {rec.symbol} ({rec.interval})', font=fonts['title'], fill=text_main)
    draw.text((36, 62), f'触发标题：{rec.title}    |    闭合时间：{rec.time_et} / {rec.time_cst}', font=fonts['subtitle'], fill=text_sub)

    # 右上角客观演进胶囊（+5 / +10 / +20 根收盘涨跌）。
    pill_parts: list[str] = []
    for lbl, val in (('+5柱', rec.forward_5), ('+10柱', rec.forward_10), ('+20柱', rec.forward_20)):
        if val is not None:
            pill_parts.append(f'{lbl} {val:+.1f}%')
    pill_str = '  |  '.join(pill_parts) if pill_parts else '历史样本演进不足'
    pw = max(210, len(pill_str) * 8 + 30)
    draw.rounded_rectangle([W - 34 - pw, 30, W - 34, 58], radius=12, fill=(32, 36, 46, 255), outline=(*border, 255), width=1)
    draw.text((W - 22 - pw, 37), pill_str, font=fonts['badge'], fill=(226, 232, 240))

    # 窗口切片：触发前 30 根 + 触发柱 + 触发后最多 18 根。
    before = 30
    after = 18
    win_start = max(0, rec.bar_index - before)
    win_end = min(len(seq), rec.bar_index + after + 1)
    window = seq[win_start:win_end]
    trig_local = rec.bar_index - win_start
    n = len(window)

    # 主图坐标区。
    px1, py1, px2, py2 = 46, 126, W - 98, 464
    sx1, sy1, sx2, sy2 = 46, 524, W - 98, 616
    plot_w = px2 - px1
    plot_h = py2 - py1
    step = plot_w / max(n, 1)
    cw = max(4, int(step * 0.60))

    # 收集价格范围（含参考线）。
    all_highs = [b.high for b in window]
    all_lows = [b.low for b in window]
    price_lines: list[tuple[float, str, tuple[int, int, int]]] = []
    ov = rec.details.get('overlay') or {}
    for pl in ov.get('price_lines', []):
        p_val = float(pl['price'])
        price_lines.append((p_val, str(pl.get('title', '')), _hex_to_rgb(str(pl.get('color', '#38bdf8')))))
        all_highs.append(p_val)
        all_lows.append(p_val)
    if rec.details.get('stop'):
        stop_v = float(rec.details['stop'])
        if all(abs(stop_v - p) > 1e-6 for p, _, _ in price_lines):
            price_lines.append((stop_v, '参考止损', (245, 158, 11)))
            all_highs.append(stop_v)
            all_lows.append(stop_v)

    lo_p = min(all_lows)
    hi_p = max(all_highs)
    pad = max((hi_p - lo_p) * 0.10, hi_p * 0.01)
    lo_p -= pad
    hi_p += pad

    def x_of(i: int) -> int:
        return int(px1 + (i + 0.5) * step)

    def y_of(price: float) -> int:
        return int(py2 - (price - lo_p) / max(hi_p - lo_p, 1e-9) * plot_h)

    # 网格与右侧价格刻度。
    for k in range(5):
        frac = k / 4.0
        gy = int(py1 + frac * plot_h)
        gp = hi_p - frac * (hi_p - lo_p)
        draw.line([(px1, gy), (px2, gy)], fill=grid, width=1)
        draw.text((px2 + 8, gy - 6), f'{gp:.2f}', font=fonts['small'], fill=text_sub)

    # 高亮触发柱竖带与后续观察区阴影。
    tx = x_of(trig_local)
    odraw.rectangle([int(tx - step * 0.55), py1, int(tx + step * 0.55), sy2], fill=(*accent, 34))
    if trig_local + 1 < n:
        odraw.rectangle([int(tx + step * 0.55), py1, px2, py2], fill=(148, 163, 184, 14))

    # 平台突破箱体阴影区。
    if box_days > 0 and 'box_high' in rec.details and 'box_low' in rec.details:
        b_start = max(0, trig_local - box_days)
        bx1 = int(x_of(b_start) - step * 0.45)
        bx2 = int(x_of(trig_local - 1) + step * 0.45)
        by_hi = y_of(float(rec.details['box_high']))
        by_lo = y_of(float(rec.details['box_low']))
        odraw.rectangle([bx1, by_hi, bx2, by_lo], fill=(56, 189, 248, 30), outline=(56, 189, 248, 150), width=1)

    # 事件日历提醒窗口阴影带（T-lead → T0）。
    if rec.rule_id == 'event_calendar' and rec.details.get('primary'):
        prim = rec.details['primary']
        days_left = int(rec.details.get('days_left', 0))
        lead_days = int(prim.get('lead_days', 3))
        ev_start = max(0, trig_local - max(0, lead_days - days_left))
        odraw.rectangle([int(x_of(ev_start) - step * 0.5), py1, int(tx + step * 0.5), py2], fill=(251, 191, 36, 32))

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    # 预计算全序列均线以保证窗口左侧均线连续。
    closes_all = [b.close for b in seq]
    ma_colors = {5: (250, 204, 21), 10: (56, 189, 248), 20: (190, 179, 255), 60: (251, 146, 60)}
    for period in show_mas:
        ma_seq = _sma(closes_all, period)
        pts: list[tuple[int, int]] = []
        for idx_l in range(n):
            v = ma_seq[win_start + idx_l]
            if v is not None:
                pts.append((x_of(idx_l), y_of(v)))
        if len(pts) >= 2:
            draw.line(pts, fill=ma_colors.get(period, (148, 163, 184)), width=2)

    # 绘制主图 K 线。
    for idx_l, bar in enumerate(window):
        cx = x_of(idx_l)
        col = green if bar.close >= bar.open else red
        draw.line([(cx, y_of(bar.high)), (cx, y_of(bar.low))], fill=col, width=2)
        yo = y_of(bar.open)
        yc = y_of(bar.close)
        top = min(yo, yc)
        bot = max(yo, yc)
        if bot - top < 2:
            bot = top + 2
        draw.rectangle([cx - cw // 2, top, cx + cw // 2, bot], fill=col, outline=col)

    # 绘制水平参考价位线，并对接近的标签做垂直避让防止重叠。
    used_label_ys: list[int] = []
    for p_val, p_title, p_col in price_lines:
        ly = y_of(p_val)
        if py1 <= ly <= py2:
            _draw_dashed_line(draw, px1, ly, px2, ly, p_col, width=1)
            lbl = f'{p_title} {p_val:.2f}' if p_title else f'{p_val:.2f}'
            label_y = max(py1 + 2, ly - 18)
            for prev_y in used_label_ys:
                if abs(label_y - prev_y) < 20:
                    label_y = min(py2 - 20, prev_y + 21) if prev_y <= ly else max(py1 + 2, prev_y - 21)
            used_label_ys.append(label_y)
            box_w = 18 + int(sum(13 if ord(ch) > 127 else 7.2 for ch in lbl))
            draw.rounded_rectangle([px1 + 8, label_y, px1 + box_w, label_y + 18], radius=4, fill=(18, 20, 26))
            draw.text((px1 + 13, label_y + 2), lbl, font=fonts['small'], fill=p_col)

    # 在触发柱下方绘制明显触发三角箭头与标签。
    tbar = window[trig_local]
    ay = min(py2 - 22, y_of(tbar.low) + 12)
    draw.polygon([(tx, ay - 9), (tx - 7, ay + 4), (tx + 7, ay + 4)], fill=accent)
    draw.text((tx - 24, ay + 7), '触发点', font=fonts['small'], fill=accent)

    # 均线图例。
    lx = px1 + 8
    for period in show_mas:
        col = ma_colors.get(period, text_sub)
        draw.line([(lx, py1 - 10), (lx + 16, py1 - 10)], fill=col, width=2)
        draw.text((lx + 20, py1 - 16), f'MA{period}', font=fonts['small'], fill=col)
        lx += 68

    # 时间轴标签（左 / 触发 / 右）。
    for idx_t, color_t in ((0, text_sub), (trig_local, accent), (n - 1, text_sub)):
        dt_str = datetime.fromtimestamp(window[idx_t].time, NY).strftime('%m-%d %H:%M' if rec.interval != '1d' else '%Y-%m-%d')
        draw.text((max(px1, min(px2 - 70, x_of(idx_t) - 34)), py2 + 6), dt_str, font=fonts['small'], fill=color_t)

    # 副图绘制：成交量或 RSI14。
    if subchart_mode == 'rsi':
        draw.text((sx1, sy1 - 16), 'RSI(14)  ·  中轴观察区 [45, 60] / 强势阈值 65', font=fonts['small'], fill=text_sub)
        rsi_all = _rsi(closes_all, 14)
        ry1, ry2 = sy1 + 4, sy2 - 4

        def y_rsi(val: float) -> int:
            clamped = max(30.0, min(80.0, val))
            return int(ry2 - (clamped - 30.0) / 50.0 * (ry2 - ry1))

        # 绘制 45~60 区间参考带。
        band_overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(band_overlay)
        bdraw.rectangle([sx1, y_rsi(60), sx2, y_rsi(45)], fill=(56, 189, 248, 28))
        img = Image.alpha_composite(img, band_overlay)
        draw = ImageDraw.Draw(img)
        for rv, rcol in ((45, (56, 189, 248)), (60, (56, 189, 248)), (65, (250, 204, 21))):
            yy = y_rsi(rv)
            _draw_dashed_line(draw, sx1, yy, sx2, yy, rcol, width=1)
            y_txt = yy - 12 if rv == 65 else (yy - 2 if rv == 60 else yy - 6)
            draw.text((sx2 + 8, y_txt), str(rv), font=fonts['small'], fill=rcol)
        pts = [(x_of(idx_l), y_rsi(rsi_all[win_start + idx_l])) for idx_l in range(n) if rsi_all[win_start + idx_l] is not None]  # type: ignore[arg-type]
        if len(pts) >= 2:
            draw.line(pts, fill=(190, 179, 255), width=2)
        if rsi_all[rec.bar_index] is not None:
            rval = float(rsi_all[rec.bar_index])  # type: ignore[arg-type]
            draw.ellipse([tx - 4, y_rsi(rval) - 4, tx + 4, y_rsi(rval) + 4], fill=accent, outline=text_main)
    else:
        draw.text((sx1, sy1 - 16), '成交量（Volume）  ·  虚线为触发前 5 根均量参考', font=fonts['small'], fill=text_sub)
        max_v = max(max(b.volume for b in window), 1.0)
        for idx_l, bar in enumerate(window):
            cx = x_of(idx_l)
            col = (*green, 185) if bar.close >= bar.open else (*red, 185)
            bh = int((bar.volume / max_v) * (sy2 - sy1 - 6))
            draw.rectangle([cx - cw // 2, sy2 - bh, cx + cw // 2, sy2], fill=col[:3])
        ref_slice = window[max(0, trig_local - 5):trig_local]
        if ref_slice:
            avg_v = sum(b.volume for b in ref_slice) / len(ref_slice)
            ay_v = sy2 - int((avg_v / max_v) * (sy2 - sy1 - 6))
            _draw_dashed_line(draw, sx1, ay_v, sx2, ay_v, (250, 204, 21), width=1)
            draw.text((sx2 + 8, ay_v - 6), '5柱均量', font=fonts['small'], fill=(250, 204, 21))

    # 底部真实 details 摘要栏。
    y_line = 656
    for line in summary_lines[:2]:
        draw.text((34, y_line), line, font=fonts['body'], fill=(226, 232, 240))
        y_line += 21

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert('RGB').save(out_path, format='PNG', optimize=True)


def run_all_demos(
    db_path: Path,
    symbols: list[str],
    start_str: str,
    end_str: str,
    export_json: Path | None,
    render_dir: Path | None,
) -> dict[str, Any]:
    start_ts = _parse_date_ts(start_str)
    end_ts = _parse_date_ts(end_str, end_of_day=True)
    bars_1d = load_bars_readonly(db_path, symbols, '1d', start_ts, end_ts)
    # 1h 历史数据量大，默认优先从核心代表股中加载以保持回放秒级完成。
    h_syms = [s for s in ('NVDA', 'AMD', 'AVGO', 'MSFT', 'META', 'MU', 'PLTR') if s in symbols] or symbols[:6]
    bars_1h = load_bars_readonly(db_path, h_syms, '1h', start_ts, end_ts)

    demos: list[dict[str, Any]] = []

    # 1) custom_condition：先统计默认条件，再演示实用波段回踩条件组合。
    cc_rule = CustomConditionRule()
    def_hits, def_syms, _, _ = replay_rule(
        'demo_01_custom_default', cc_rule, WatchRuleConfig(enabled=False), '1d', bars_1d, start_ts, end_ts
    )
    cc_practical_conds = [
        {'field': 'close', 'op': '>', 'right': 'field:ma20'},
        {'field': 'rsi14', 'op': '<', 'right': 52},
        {'field': 'vol_ratio_5d', 'op': '>=', 'right': 1.25},
    ]
    cc_cfg = WatchRuleConfig(enabled=False, params={
        'interval': '1d',
        'logic': 'and',
        'max_bar_age_bars': 3,
        'conditions_json': json.dumps(cc_practical_conds, ensure_ascii=False),
    })
    cnt, scnt, per_sym, rec = replay_rule('demo_01_custom_condition', cc_rule, cc_cfg, '1d', bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_01_custom_condition',
        'rule_id': 'custom_condition',
        'rule_name': '自定义条件组合',
        'default_condition_hits': def_hits,
        'default_condition_symbols': def_syms,
        'used_conditions': cc_practical_conds,
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_01_custom_condition.png', rec, bars_1d[rec.symbol],
            badge_text='通用规则 2A', accent_hex='#beb3ff',
            summary_lines=[
                f"组合条件(AND)：close > field:ma20  且  rsi14 < 52  且  vol_ratio_5d >= 1.25（零 eval 白名单求值）",
                f"命中详情：{'  |  '.join(rec.details.get('matched', []))}    |    样本期共 {cnt} 次触发（默认极严组合 {def_hits} 次）",
            ],
            subchart_mode='rsi', show_mas=(20, 60),
        )

    # 2) volume_surge（原生 1h 盘中闭合柱 Demo）
    vs_rule = VolumeSurgeRule()
    vs_cfg = WatchRuleConfig(enabled=False)  # 默认 1h, lookback=20, min_vol_ratio=2.0, up, >=1.0%
    cnt, scnt, per_sym, rec = replay_rule(
        'demo_02_volume_surge', vs_rule, vs_cfg, '1h', bars_1h, start_ts, end_ts, dedup_bars=14,
        score_fn=lambda r: (1 if r.forward_20 is not None else 0, float(r.details.get('vol_ratio', 0)) >= 2.5,
                            -(PREFERRED_SYMBOLS.index(r.symbol) if r.symbol in PREFERRED_SYMBOLS else 999), r.bar_time),
    )
    demos.append({
        'key': 'demo_02_volume_surge',
        'rule_id': 'volume_surge',
        'rule_name': '放量异动观察 (1h)',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_02_volume_surge.png', rec, bars_1h[rec.symbol],
            badge_text='通用规则 2A', accent_hex='#30d158',
            summary_lines=[
                f"当根 1h 闭合柱 OHLC：{rec.open:.2f} / {rec.high:.2f} / {rec.low:.2f} / {rec.close:.2f}  ·  涨幅 {rec.details.get('change_pct'):+.2f}%",
                f"量比：{rec.details.get('vol_ratio')}x（当柱 {int(rec.details.get('volume', 0)):,} / 前20柱均量 {int(rec.details.get('avg_volume', 0)):,}）  |  1h 样本共 {cnt} 次触发",
            ],
            subchart_mode='volume', show_mas=(5, 20),
        )

    # 3) event_calendar（离线日程提前提醒窗口 Demo）
    cnt, scnt, per_sym, rec = replay_event_calendar(bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_03_event_calendar',
        'rule_id': 'event_calendar',
        'rule_name': '关键日历提醒 (离线)',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'events_loaded': DEMO_CALENDAR_EVENTS,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        prim = rec.details.get('primary', {})
        render_trigger_chart(
            render_dir / 'demo_03_event_calendar.png', rec, bars_1d[rec.symbol],
            badge_text='日历提醒 2A', accent_hex='#f59e0b',
            summary_lines=[
                f"事件类型：[{prim.get('event_type')}]  目标日期：{prim.get('remind_date')}  提前窗口：{prim.get('lead_days')} 天  当前状态：距今 {rec.details.get('days_left')} 天",
                f"备注：{prim.get('note')}    |    离线 source='local'，无行情依赖，支持 财报 / FOMC / CPI / 除息 / 自定义",
            ],
            subchart_mode='volume', show_mas=(20, 60),
        )

    # 4) platform_breakout
    pb_rule = PlatformBreakoutRule()
    cnt, scnt, per_sym, rec = replay_rule('demo_04_platform_breakout', pb_rule, WatchRuleConfig(enabled=False), '1d', bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_04_platform_breakout',
        'rule_id': 'platform_breakout',
        'rule_name': '平台整理突破',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_04_platform_breakout.png', rec, bars_1d[rec.symbol],
            badge_text='波段观察 2B', accent_hex='#38bdf8',
            summary_lines=[
                f"箱体区间：[{rec.details.get('box_low'):.2f}, {rec.details.get('box_high'):.2f}]  振幅：{rec.details.get('range_pct')}%  参考止损：{rec.details.get('stop'):.2f}",
                f"突破日涨幅：{rec.details.get('change_pct'):+.2f}%  ·  量比：{rec.details.get('vol_ratio')}x  |  样本期共 {cnt} 次触发（{scnt} 只标的）",
            ],
            subchart_mode='volume', box_days=10, show_mas=(5, 20),
        )

    # 5) ma_squeeze_breakout
    ms_rule = MaSqueezeBreakoutRule()
    cnt, scnt, per_sym, rec = replay_rule('demo_05_ma_squeeze_breakout', ms_rule, WatchRuleConfig(enabled=False), '1d', bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_05_ma_squeeze_breakout',
        'rule_id': 'ma_squeeze_breakout',
        'rule_name': '均线粘合突破',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_05_ma_squeeze_breakout.png', rec, bars_1d[rec.symbol],
            badge_text='波段观察 2B', accent_hex='#a78bfa',
            summary_lines=[
                f"前5日 MA5/10/20 最大离散度：{rec.details.get('max_spread_pct')}%  ·  MA20：{rec.details.get('ma20'):.2f}  ·  参考止损：{rec.details.get('stop'):.2f}",
                f"突破日涨幅：{rec.details.get('change_pct'):+.2f}%  ·  量比：{rec.details.get('vol_ratio')}x  |  样本期共 {cnt} 次触发（{scnt} 只标的）",
            ],
            subchart_mode='volume', show_mas=(5, 10, 20),
        )

    # 6) rsi_midline_pullback
    rsi_rule = RsiMidlinePullbackRule()
    cnt, scnt, per_sym, rec = replay_rule('demo_06_rsi_midline_pullback', rsi_rule, WatchRuleConfig(enabled=False), '1d', bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_06_rsi_midline_pullback',
        'rule_id': 'rsi_midline_pullback',
        'rule_name': 'RSI 中轴回踩',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_06_rsi_midline_pullback.png', rec, bars_1d[rec.symbol],
            badge_text='波段观察 2B', accent_hex='#38bdf8',
            summary_lines=[
                f"当日收盘：{rec.close:.2f} > MA60 ({rec.details.get('ma60'):.2f})  ·  当前 RSI(14)：{rec.details.get('rsi')}  ·  近5日峰值 RSI：{rec.details.get('recent_rsi_max')}",
                f"趋势回踩确认：强势记忆后回归 [45, 60] 中轴企稳  |  样本期共 {cnt} 次触发（{scnt} 只标的）",
            ],
            subchart_mode='rsi', show_mas=(20, 60),
        )

    # 7) low_vol_leader
    lv_rule = LowVolLeaderRule()
    cnt, scnt, per_sym, rec = replay_rule('demo_07_low_vol_leader', lv_rule, WatchRuleConfig(enabled=False), '1d', bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_07_low_vol_leader',
        'rule_id': 'low_vol_leader',
        'rule_name': '低波动趋势龙头',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        render_trigger_chart(
            render_dir / 'demo_07_low_vol_leader.png', rec, bars_1d[rec.symbol],
            badge_text='波段观察 2B', accent_hex='#34d399',
            summary_lines=[
                f"20日动量：{rec.details.get('momentum_pct'):+.2f}%  ·  20日年化波动率：{rec.details.get('annual_vol_pct')}% (<30%)  ·  MA20：{rec.details.get('ma20'):.2f}",
                f"收盘 {rec.close:.2f} 稳居 MA20 上方  |  样本期共 {cnt} 次触发（{scnt} 只标的，默认关闭）",
            ],
            subchart_mode='volume', show_mas=(20, 60),
        )

    # 8) 多规则 AND 共振 Demo
    cnt, scnt, per_sym, rec = replay_resonance(bars_1d, start_ts, end_ts)
    demos.append({
        'key': 'demo_08_resonance',
        'rule_id': 'batch_resonance',
        'rule_name': '多规则 AND 共振',
        'total_hits': cnt,
        'covered_symbols': scnt,
        'per_symbol_hits': per_sym,
        'sample': asdict(rec) if rec else None,
    })
    if render_dir and rec:
        sub_t = '  |  '.join(rec.details.get('sub_titles', [])[:3])
        render_trigger_chart(
            render_dir / 'demo_08_resonance.png', rec, bars_1d[rec.symbol],
            badge_text='扫描共振', accent_hex='#f472b6',
            summary_lines=[
                f"同柱共振 {rec.details.get('hit_count')} 条：{' + '.join(rec.details.get('rule_names', []))}",
                f"明细：{sub_t}",
            ],
            subchart_mode='volume', show_mas=(5, 10, 20),
        )

    payload: dict[str, Any] = {
        'db_path': str(db_path),
        'window': f'{start_str}~{end_str}',
        'holdout_touched': False,
        'symbols': symbols,
        'generated_at': datetime.now(CST).isoformat(),
        'demos': demos,
    }
    if export_json:
        export_json.parent.mkdir(parents=True, exist_ok=True)
        export_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description='迁入规则本地 DuckDB 实时逐柱回放 Demo')
    parser.add_argument('--db', type=Path, default=DEFAULT_DB, help='只读 DuckDB 数仓路径')
    parser.add_argument('--symbols', type=str, default=','.join(DEFAULT_SYMBOLS), help='逗号分隔标的代码')
    parser.add_argument('--start', type=str, default='2024-01-01', help='回放起始日期 (YYYY-MM-DD)')
    parser.add_argument('--end', type=str, default='2026-03-31', help='回放结束日期 (YYYY-MM-DD，严禁进入 Holdout)')
    parser.add_argument('--export-json', type=Path, default=None, help='导出结构化结果 JSON 路径')
    parser.add_argument('--render-charts', type=Path, default=None, help='输出 PNG 示意图目录')
    args = parser.parse_args()

    symbols = [s.strip().upper() for s in args.symbols.split(',') if s.strip()]
    if args.end >= '2026-04-01':
        raise SystemExit('安全保护：回放结束日期不得进入 Holdout 区间（>= 2026-04-01）')

    payload = run_all_demos(args.db, symbols, args.start, args.end, args.export_json, args.render_charts)
    for item in payload['demos']:
        sample = item.get('sample')
        if sample:
            print(f"[{item['rule_id']:22s}] hits={item['total_hits']:4d} syms={item['covered_symbols']:2d} | demo={sample['symbol']} {sample['time_et']} | {sample['title']} | +5={sample['forward_5']} +10={sample['forward_10']} +20={sample['forward_20']}")
        else:
            print(f"[{item['rule_id']:22s}] hits={item['total_hits']:4d} syms={item['covered_symbols']:2d} | demo=NONE")


if __name__ == '__main__':
    main()
