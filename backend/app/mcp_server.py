"""美股看盘终端 MCP Server：向 AI 同步用户当前看盘视口、多周期 K 线指标与金叉/死叉预测。"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import SettingsStore
from .cross_predictor import _atr, _ema, _macd_hist, _rsi, _sma, predict_cross
from .defense_lines import calc_double_ema, calc_yellow_line, evaluate_defense_lines
from .market_data import MarketData
from .hsbc_status import HsbcStatusStore
from .schemas import ActiveViewState, Candle, CrossPredictorConfig, DefenseInterval, Interval, Symbol
from .storage import Storage
from .watch_rules.registry import WatchRuleEngine

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .quant_service import QuantService

READONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

ALL_INTERVALS: tuple[Interval, ...] = ('1m', '5m', '15m', '1h', '1d')
DEFAULT_MULTI_TF: tuple[Interval, ...] = ('5m', '15m', '1h', '1d')


def _zone(mode: str) -> tuple[ZoneInfo, str]:
    if mode == 'cn':
        return ZoneInfo('Asia/Shanghai'), 'BJT'
    return ZoneInfo('America/New_York'), 'ET'


def _fmt_ts(ts: int, tz: ZoneInfo, daily: bool) -> str:
    dt = datetime.fromtimestamp(ts, tz)
    return dt.strftime('%Y-%m-%d') if daily else dt.strftime('%m-%d %H:%M')


def _round_opt(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _macd_components(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """计算 MACD 的 DIF、DEA 与柱状图序列。"""
    n = len(closes)
    difs_full: list[float | None] = [None] * n
    deas_full: list[float | None] = [None] * n
    hist_full: list[float | None] = [None] * n
    ema_fast = _ema(closes, fast)
    ema_slow = _ema(closes, slow)
    difs: list[float] = []
    dif_indices: list[int] = []
    for i in range(n):
        f_val, s_val = ema_fast[i], ema_slow[i]
        if f_val is not None and s_val is not None:
            dif = f_val - s_val
            difs.append(dif)
            dif_indices.append(i)
            difs_full[i] = dif
    if len(difs) < signal:
        return difs_full, deas_full, hist_full
    deas = _ema(difs, signal)
    for pos, orig_i in enumerate(dif_indices):
        dea_val = deas[pos]
        if dea_val is not None:
            deas_full[orig_i] = dea_val
            hist_full[orig_i] = difs[pos] - dea_val
    return difs_full, deas_full, hist_full


def _boll(closes: list[float], period: int = 20, mult: float = 2.0) -> list[dict[str, float] | None]:
    """计算布林带 BOLL(20, 2)。"""
    n = len(closes)
    mid_seq = _sma(closes, period)
    out: list[dict[str, float] | None] = [None] * n
    for i in range(period - 1, n):
        mid = mid_seq[i]
        if mid is None:
            continue
        window = closes[i - period + 1 : i + 1]
        std = math.sqrt(sum((x - mid) ** 2 for x in window) / period)
        out[i] = {
            'upper': round(mid + mult * std, 4),
            'middle': round(mid, 4),
            'lower': round(mid - mult * std, 4),
        }
    return out


def compute_candles_detail(
    symbol: str,
    interval: Interval,
    source: str,
    candles: list[Candle],
    tz_mode: str,
    limit: int = 30,
    *,
    start_time: int | None = None,
    end_time: int | None = None,
    cursor: int | None = None,
) -> dict[str, Any]:
    """展开指定周期 K 线与全套技术指标（含知行白/黄线），支持时间区间与分页查询（上限 5000 根）。"""
    tz, tz_short = _zone(tz_mode)
    daily = interval == '1d'
    closes = [c.close for c in candles]
    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    difs, deas, hists = _macd_components(closes)
    rsis = _rsi(closes, 14)
    bolls = _boll(closes, 20, 2.0)
    atrs = _atr(candles, 14)
    _, zhixing_white = calc_double_ema(closes)
    zhixing_yellow = calc_yellow_line(closes)

    clamped = max(1, min(5000, limit))
    eligible_indices: list[int] = []
    for i, bar in enumerate(candles):
        if start_time is not None and bar.time < start_time:
            continue
        if end_time is not None and bar.time > end_time:
            continue
        if cursor is not None and bar.time <= cursor:
            continue
        eligible_indices.append(i)

    # 若指定了 cursor 或 start_time，按正向分页切片；否则取最近 clamped 根
    if cursor is not None or start_time is not None:
        selected_indices = eligible_indices[:clamped]
        has_more = len(eligible_indices) > clamped
    else:
        selected_indices = eligible_indices[-clamped:]
        has_more = len(eligible_indices) > clamped

    rows: list[dict[str, Any]] = []
    for i in selected_indices:
        bar = candles[i]
        rows.append({
            'time': _fmt_ts(bar.time, tz, daily),
            'timestamp': bar.time,
            'open': round(bar.open, 4),
            'high': round(bar.high, 4),
            'low': round(bar.low, 4),
            'close': round(bar.close, 4),
            'volume': bar.volume,
            'ma5': _round_opt(ma5[i]),
            'ma10': _round_opt(ma10[i]),
            'ma20': _round_opt(ma20[i]),
            'ma60': _round_opt(ma60[i]),
            'zhixing_white': _round_opt(zhixing_white[i]),
            'zhixing_yellow': _round_opt(zhixing_yellow[i]),
            'macd_dif': _round_opt(difs[i], 3),
            'macd_dea': _round_opt(deas[i], 3),
            'macd_hist': _round_opt(hists[i], 3),
            'rsi14': _round_opt(rsis[i], 2),
            'boll': bolls[i],
            'atr14': _round_opt(atrs[i]),
        })

    recent20 = candles[-20:] if candles else []
    range_high = round(max(c.high for c in recent20), 4) if recent20 else None
    range_low = round(min(c.low for c in recent20), 4) if recent20 else None
    next_cursor = rows[-1]['timestamp'] if (has_more and rows) else None

    return {
        'symbol': symbol,
        'interval': interval,
        'source': source,
        'time_zone': tz_short,
        'total_bars': len(candles),
        'returned_bars': len(rows),
        'has_more': has_more,
        'next_cursor': next_cursor,
        'recent_20_high': range_high,
        'recent_20_low': range_low,
        'latest': rows[-1] if rows else None,
        'bars': rows,
    }


def summarize_timeframe(
    symbol: str,
    interval: Interval,
    source: str,
    candles: list[Candle],
    tz_mode: str,
    is_user_selected: bool,
) -> dict[str, Any]:
    """为多周期联合讲解生成紧凑的单周期趋势与指标摘要。"""
    detail = compute_candles_detail(symbol, interval, source, candles, tz_mode, limit=5)
    latest = detail['latest'] or {}
    ma5 = latest.get('ma5')
    ma20 = latest.get('ma20')
    trend_hint = '数据不足'
    if ma5 is not None and ma20 is not None:
        if ma5 > ma20 * 1.001:
            trend_hint = '短期均线多头（MA5 > MA20）'
        elif ma5 < ma20 * 0.999:
            trend_hint = '短期均线空头（MA5 < MA20）'
        else:
            trend_hint = '均线粘合震荡（MA5 ≈ MA20）'
    return {
        'interval': interval,
        'is_user_selected': is_user_selected,
        'source': source,
        'trend_hint': trend_hint,
        'recent_20_high': detail['recent_20_high'],
        'recent_20_low': detail['recent_20_low'],
        'latest_bar': latest,
        'recent_5_bars': detail['bars'],
    }


class ScreenerService:
    """共享的看盘数据聚合服务，供 FastAPI REST 与 FastMCP 工具共同调用。"""

    def __init__(
        self,
        settings_store: SettingsStore,
        storage: Storage,
        market: MarketData,
        get_view_state: Callable[[], ActiveViewState],
        hsbc_status: HsbcStatusStore | None = None,
        quant_service: 'QuantService | None' = None,
        get_dom_picker: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.settings_store = settings_store
        self.storage = storage
        self.market = market
        self.get_view_state = get_view_state
        self.hsbc_status = hsbc_status or HsbcStatusStore()
        self.quant_service = quant_service
        self.get_dom_picker = get_dom_picker or (lambda: {'host': '', 'path': '', 'updated_at': None, 'count': 0, 'items': []})
        self.watch_rules = WatchRuleEngine(settings_store, storage, market)

    def dom_picker_payload(self) -> dict[str, Any]:
        raw = self.get_dom_picker()
        items = raw.get('items', []) if isinstance(raw, dict) else []
        if not isinstance(items, list):
            items = []
        return {
            'host': str(raw.get('host', '')) if isinstance(raw, dict) else '',
            'path': str(raw.get('path', '')) if isinstance(raw, dict) else '',
            'updated_at': raw.get('updated_at') if isinstance(raw, dict) else None,
            'count': len(items),
            'items': items,
        }

    def watch_rules_payload(self) -> dict[str, Any]:
        items = self.watch_rules.items()
        return {'count': len(items), 'items': [item.model_dump(mode='json') for item in items]}

    async def scan_watch_rules_payload(self, rule_id: str | None = None, symbol: str | None = None) -> dict[str, Any]:
        try:
            result = await self.watch_rules.scan(rule_id, [symbol] if symbol else None)
        except KeyError:
            return {'error': 'WATCH_RULE_NOT_FOUND', 'rule_id': rule_id}
        return result.model_dump(mode='json')

    def resolve_symbol(self, symbol: str | None) -> str:
        if symbol and symbol.strip():
            return symbol.strip().upper()
        view = self.get_view_state()
        return view.symbol

    async def active_view_payload(self) -> dict[str, Any]:
        view = self.get_view_state()
        cfg = self.settings_store.load()
        watchlist = [item.symbol for item in self.storage.watchlist()]
        return {
            'active_symbol': view.symbol,
            'active_interval': view.interval,
            'active_indicators': view.indicators,
            'view_updated_at': view.updated_at.isoformat() if view.updated_at else None,
            'watchlist': watchlist,
            'data_source_mode': cfg.data_source,
            'time_zone': '北京时间 (BJT)' if cfg.time_zone == 'cn' else '北美时间 (ET)',
            'color_scheme': '红涨绿跌 (A股配色)' if cfg.color_scheme == 'cn' else '绿涨红跌 (美股配色)',
        }

    async def full_analysis_payload(self, symbol: str | None = None, include_unselected_intervals: bool = True) -> dict[str, Any]:
        view = self.get_view_state()
        target = self.resolve_symbol(symbol)
        cfg = self.settings_store.load()
        selected_interval: Interval = view.interval if target == view.symbol else '15m'

        # 决定需要展开的时间周期：始终包含当前周期 + 其余未选择的常用周期
        intervals_to_fetch: list[Interval] = [selected_interval]
        if include_unselected_intervals:
            for iv in DEFAULT_MULTI_TF:
                if iv not in intervals_to_fetch:
                    intervals_to_fetch.append(iv)

        quote_task = self.market.quote(target, cfg)
        candle_tasks = [self.market.candles(target, iv, cfg) for iv in intervals_to_fetch]
        quote, *series_list = await asyncio.gather(quote_task, *candle_tasks)

        series_map = {s.interval: s for s in series_list}
        main_series = series_map[selected_interval]
        htf_series = series_map.get('1d') if selected_interval != '1d' else None
        prediction = predict_cross(
            symbol=target,
            interval=selected_interval,
            candles=main_series.candles,
            config=CrossPredictorConfig(),
            higher_tf_candles=htf_series.candles if htf_series else None,
        )

        # 计算 L1 盘口买卖力道
        demand_pct: float | None = None
        if quote.bid_size is not None and quote.ask_size is not None and (quote.bid_size + quote.ask_size) > 0:
            demand_pct = round(quote.bid_size / (quote.bid_size + quote.ask_size) * 100.0, 1)

        timeframes = [
            summarize_timeframe(
                symbol=target,
                interval=iv,
                source=series_map[iv].source,
                candles=series_map[iv].candles,
                tz_mode=cfg.time_zone,
                is_user_selected=(iv == selected_interval),
            )
            for iv in intervals_to_fetch
        ]

        alerts = [a.model_dump(mode='json') for a in self.storage.alerts() if a.symbol == target]
        plans = [p.model_dump(mode='json') for p in self.storage.plans() if p.symbol == target]
        portfolio = await self.positions_payload(quote_overrides={target: quote})
        current_position = next((item for item in portfolio['items'] if item['symbol'] == target), None)

        return {
            'view_context': {
                'symbol': target,
                'synced_with_user_screen': target == view.symbol,
                'user_selected_interval': view.interval,
                'user_selected_indicators': view.indicators,
                'unselected_intervals_expanded': [iv for iv in intervals_to_fetch if iv != selected_interval],
                'time_zone': 'BJT' if cfg.time_zone == 'cn' else 'ET',
                'color_scheme': 'cn (红涨绿跌)' if cfg.color_scheme == 'cn' else 'us (绿涨红跌)',
            },
            'quote': {
                **quote.model_dump(mode='json'),
                'bid_demand_pct': demand_pct,
            },
            'position': current_position,
            'portfolio_summary': portfolio['summary'],
            'cross_prediction': prediction.model_dump(mode='json'),
            'timeframes': timeframes,
            'alerts': alerts,
            'trade_plans': plans,
        }

    async def candles_detail_payload(
        self,
        symbol: str | None = None,
        interval: Interval | None = None,
        limit: int = 30,
        *,
        start_time: int | None = None,
        end_time: int | None = None,
        cursor: int | None = None,
    ) -> dict[str, Any]:
        view = self.get_view_state()
        target = self.resolve_symbol(symbol)
        iv: Interval = interval or view.interval
        cfg = self.settings_store.load()
        series = await self.market.candles(target, iv, cfg)
        candles = list(series.candles)
        source = series.source

        # 若请求超长窗口或指定时间区间且已挂载本地 DuckDB 数仓，自动无缝衔接历史数仓
        if self.quant_service is not None and (limit > len(candles) or start_time is not None or cursor is not None):
            try:
                wh_bars = await asyncio.to_thread(
                    self.quant_service.warehouse.query_bars,
                    target,
                    iv,
                    start_ts=start_time,
                    end_ts=end_time,
                    rth_only=True,
                )
                if wh_bars:
                    merged: dict[int, Candle] = {
                        b.time: Candle(time=b.time, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume)
                        for b in wh_bars
                    }
                    if series.source != 'mock':
                        for c in candles:
                            merged[c.time] = c
                    candles = [merged[t] for t in sorted(merged)]
                    source = f'{series.source}+warehouse' if series.source != 'mock' else 'warehouse'
            except Exception:
                pass

        return compute_candles_detail(
            target,
            iv,
            source,
            candles,
            cfg.time_zone,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            cursor=cursor,
        )

    async def defense_lines_payload(self, symbol: str | None = None, interval: Interval | None = None) -> dict[str, Any]:
        view = self.get_view_state()
        target = self.resolve_symbol(symbol)
        iv: Interval = interval or view.interval
        cfg = self.settings_store.load()
        dl_cfg = self.storage.notification_settings().defense_lines
        series, quote = await asyncio.gather(
            self.market.candles(target, iv, cfg),
            self.market.quote(target, cfg),
        )
        live_price = quote.price if quote.source == series.source else None
        ev = evaluate_defense_lines(
            target,
            iv,
            series.candles,
            live_price=live_price,
            source=series.source,
            warn_threshold_pct=dl_cfg.warn_threshold_pct,
        )
        return ev.model_dump(mode='json')

    async def scan_defense_lines_payload(self, interval: DefenseInterval | None = None) -> dict[str, Any]:
        dl_cfg = self.storage.notification_settings().defense_lines
        use_iv: DefenseInterval = interval or dl_cfg.interval
        if dl_cfg.scope == 'custom':
            targets = list(dict.fromkeys(dl_cfg.custom_symbols))
        else:
            held = [item.symbol for item in self.storage.positions() if item.shares > 0]
            if dl_cfg.scope == 'positions':
                targets = list(dict.fromkeys(held))
            else:
                watched = [item.symbol for item in self.storage.watchlist()]
                targets = list(dict.fromkeys([*held, *watched]))
        if not targets:
            return {'interval': use_iv, 'count': 0, 'items': []}
        items = await asyncio.gather(*(self.defense_lines_payload(sym, use_iv) for sym in targets))
        return {'interval': use_iv, 'count': len(items), 'items': list(items)}

    async def orders_payload(
        self,
        category: str | None = None,
        symbol: str | None = None,
        side: str | None = None,
    ) -> dict[str, Any]:
        rows = self.storage.orders(category=category, symbol=symbol, side=side)
        return {'count': len(rows), 'items': rows}

    async def realized_profit_payload(self) -> dict[str, Any]:
        return self.storage.realized_profit()

    async def notifications_history_payload(self, limit: int = 50) -> dict[str, Any]:
        rows = self.storage.relay_history(limit=limit)
        return {'count': len(rows), 'items': [r.model_dump(mode='json') for r in rows]}

    async def market_regime_payload(self) -> dict[str, Any]:
        if self.quant_service is None:
            return {'error': 'QUANT_SERVICE_UNAVAILABLE'}
        snap = await self.quant_service.market_regime_payload()
        return snap.model_dump(mode='json')

    async def list_models_payload(self) -> dict[str, Any]:
        if self.quant_service is None:
            return {'count': 0, 'items': []}
        models = await self.quant_service.list_models()
        return {'count': len(models), 'items': [m.model_dump(mode='json') for m in models]}

    async def backtest_runs_payload(self, model_version: str | None = None, limit: int = 20) -> dict[str, Any]:
        if self.quant_service is None:
            return {'count': 0, 'items': []}
        runs = await self.quant_service.list_backtest_runs(model_version=model_version, limit=limit)
        return {'count': len(runs), 'items': runs}

    async def backtest_detail_payload(self, run_id: str) -> dict[str, Any]:
        if self.quant_service is None:
            return {'error': 'QUANT_SERVICE_UNAVAILABLE'}
        detail = await self.quant_service.get_backtest_detail(run_id)
        if detail is None:
            return {'error': 'NOT_FOUND', 'run_id': run_id}
        return detail.model_dump(mode='json')

    async def sim_portfolio_payload(self, session_id: str = 'default-live') -> dict[str, Any]:
        if self.quant_service is None:
            return {'error': 'QUANT_SERVICE_UNAVAILABLE'}
        snap = await self.quant_service.get_live_portfolio(session_id)
        return snap.model_dump(mode='json')

    async def sim_signals_payload(self, session_id: str = 'default-live', limit: int = 50) -> dict[str, Any]:
        if self.quant_service is None:
            return {'count': 0, 'items': []}
        items = await self.quant_service.get_live_signals(session_id, limit=limit)
        return {'session_id': session_id, 'count': len(items), 'items': [s.model_dump(mode='json') for s in items]}

    async def cross_prediction_payload(
        self,
        symbol: str | None = None,
        interval: Interval | None = None,
        higher_tf: Interval | None = '1d',
        fast_period: int = 5,
        slow_period: int = 20,
    ) -> dict[str, Any]:
        view = self.get_view_state()
        target = self.resolve_symbol(symbol)
        iv: Interval = interval or view.interval
        cfg_model = CrossPredictorConfig(fast_period=fast_period, slow_period=slow_period)
        app_cfg = self.settings_store.load()
        if higher_tf and higher_tf != iv:
            main_s, htf_s = await asyncio.gather(
                self.market.candles(target, iv, app_cfg),
                self.market.candles(target, higher_tf, app_cfg),
            )
            htf_candles = htf_s.candles
        else:
            main_s = await self.market.candles(target, iv, app_cfg)
            htf_candles = None
        result = predict_cross(target, iv, main_s.candles, cfg_model, higher_tf_candles=htf_candles)
        return result.model_dump(mode='json')

    async def positions_payload(self, quote_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        """汇总全部持仓的实时估值、未变现盈亏、冻结股数与仓位占比。"""
        cfg = self.settings_store.load()
        rows = self.storage.positions()
        if not rows:
            return {
                'count': 0,
                'summary': {
                    'total_cost': 0.0,
                    'total_market_value': 0.0,
                    'total_unrealized_pnl': 0.0,
                    'total_unrealized_pnl_pct': 0.0,
                },
                'items': [],
            }

        overrides = quote_overrides or {}
        missing = [row.symbol for row in rows if row.symbol not in overrides]
        fetched = await self.market.quotes(missing, cfg) if missing else []
        quote_map = {**overrides, **{q.symbol: q for q in fetched}}

        enriched: list[dict[str, Any]] = []
        total_cost = 0.0
        total_mv = 0.0
        for row in rows:
            q = quote_map.get(row.symbol)
            price = q.price if q is not None else row.avg_cost
            cost_basis = row.avg_cost * row.shares
            market_value = price * row.shares
            pnl = market_value - cost_basis
            pnl_pct = (pnl / cost_basis * 100.0) if cost_basis > 0 else 0.0
            total_cost += cost_basis
            total_mv += market_value
            enriched.append({
                'symbol': row.symbol,
                'shares': row.shares,
                'available_shares': row.available_shares,
                'frozen_shares': round(max(0.0, row.shares - row.available_shares), 6),
                'avg_cost': round(row.avg_cost, 4),
                'current_price': round(price, 4),
                'cost_basis': round(cost_basis, 2),
                'market_value': round(market_value, 2),
                'unrealized_pnl': round(pnl, 2),
                'unrealized_pnl_pct': round(pnl_pct, 2),
                'source': row.source,
                'note': row.note,
                'updated_at': row.updated_at.isoformat(),
            })

        for item in enriched:
            item['weight_pct'] = round(item['market_value'] / total_mv * 100.0, 1) if total_mv > 0 else 0.0

        total_pnl = total_mv - total_cost
        total_pnl_pct = (total_pnl / total_cost * 100.0) if total_cost > 0 else 0.0
        return {
            'count': len(enriched),
            'summary': {
                'total_cost': round(total_cost, 2),
                'total_market_value': round(total_mv, 2),
                'total_unrealized_pnl': round(total_pnl, 2),
                'total_unrealized_pnl_pct': round(total_pnl_pct, 2),
            },
            'items': enriched,
        }

    async def watchlist_overview_payload(self) -> dict[str, Any]:
        view = self.get_view_state()
        cfg = self.settings_store.load()
        symbols = [item.symbol for item in self.storage.watchlist()]
        quotes = await self.market.quotes(symbols, cfg) if symbols else []
        return {
            'active_symbol': view.symbol,
            'count': len(quotes),
            'items': [
                {
                    'symbol': q.symbol,
                    'is_active': q.symbol == view.symbol,
                    'price': q.price,
                    'change': q.change,
                    'change_percent': q.change_percent,
                    'volume': q.volume,
                    'bid': q.bid,
                    'ask': q.ask,
                    'spread': q.spread,
                    'source': q.source,
                }
                for q in quotes
            ],
        }


def create_mcp_server(service: ScreenerService) -> FastMCP:
    """构建挂载在 FastAPI (/mcp) 的无状态 Streamable HTTP MCP Server。"""
    mcp = FastMCP(
        'us-stock-screener',
        instructions='读取美股看盘终端的当前页面股票、多周期 K 线指标、L1 盘口与金叉/死叉预测，辅助面向初级投资者的通俗盘面讲解（不涉及自动下单）。',
        stateless_http=True,
        json_response=True,
        streamable_http_path='/',
    )

    @mcp.tool(
        name='screener_get_hsbc_connection_status',
        description='只读查询汇丰网银持仓页面最近一次可见连接检查状态。超过 3 分钟未更新时返回 unknown，不会尝试登录或执行交易。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_hsbc_connection_status() -> dict[str, Any]:
        return service.hsbc_status.get_status().model_dump(mode='json')

    @mcp.tool(
        name='screener_get_active_view',
        description='获取用户当前在看盘工具页面上正在查看的股票代码、K线周期、已勾选技术指标以及自选股列表。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_active_view() -> dict[str, Any]:
        return await service.active_view_payload()

    @mcp.tool(
        name='screener_get_full_analysis',
        description='一键获取股票的全维度看盘信息与多周期 K 线摘要（含实时报价、L1盘口、基本面、金叉/死叉预测、当前周期及未选择的其他时间周期指标、预警与交易计划）。不传 symbol 时自动同步用户当前页面正在看的股票，最适合用于向初级投资者讲解当前盘面。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_full_analysis(
        symbol: str | None = None,
        include_unselected_intervals: bool = True,
    ) -> dict[str, Any]:
        return await service.full_analysis_payload(symbol=symbol, include_unselected_intervals=include_unselected_intervals)

    @mcp.tool(
        name='screener_get_candles_and_indicators',
        description='展开指定股票和周期（1m/5m/15m/1h/1d）的详细 K 线 OHLCV 与逐根技术指标（MA5/10/20/60、知行白/黄线、MACD、RSI14、BOLL、ATR14），支持 start_time/end_time/cursor 分页及最多 5000 根历史数仓查询。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_candles_and_indicators(
        symbol: str | None = None,
        interval: Interval | None = None,
        limit: int = 30,
        start_time: int | None = None,
        end_time: int | None = None,
        cursor: int | None = None,
    ) -> dict[str, Any]:
        return await service.candles_detail_payload(
            symbol=symbol,
            interval=interval,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            cursor=cursor,
        )

    @mcp.tool(
        name='screener_get_cross_prediction',
        description='针对指定股票和周期运行金叉/死叉预测引擎，返回精确临界交叉价、预计步数、置信度评分、慢线扣抵价、风控警告标签与中文原因。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_cross_prediction(
        symbol: str | None = None,
        interval: Interval | None = None,
        higher_tf: Interval | None = '1d',
        fast_period: int = 5,
        slow_period: int = 20,
    ) -> dict[str, Any]:
        return await service.cross_prediction_payload(
            symbol=symbol,
            interval=interval,
            higher_tf=higher_tf,
            fast_period=fast_period,
            slow_period=slow_period,
        )

    @mcp.tool(
        name='screener_list_watchlist_overview',
        description='获取用户自选股列表中全部标的的实时报价、涨跌幅、成交量与 L1 价差概览，便于横向对比。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_list_watchlist_overview() -> dict[str, Any]:
        return await service.watchlist_overview_payload()

    @mcp.tool(
        name='screener_get_positions',
        description='获取用户已同步的全部美股持仓明细（含股数、挂单冻结数、成本均价、实时市值、未变现盈亏及仓位占比）与账户总盈亏汇总。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_positions() -> dict[str, Any]:
        return await service.positions_payload()

    @mcp.tool(
        name='screener_get_defense_lines',
        description='计算指定标的与周期的知行双线（白线双层EMA10 + 黄线四均线）当前位置、破位临界价与防守状态。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_defense_lines(symbol: str | None = None, interval: Interval | None = None) -> dict[str, Any]:
        return await service.defense_lines_payload(symbol=symbol, interval=interval)

    @mcp.tool(
        name='screener_scan_defense_lines',
        description='批量扫描自选股与持仓标的的知行双线防守状态。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_scan_defense_lines(interval: DefenseInterval | None = None) -> dict[str, Any]:
        return await service.scan_defense_lines_payload(interval=interval)

    @mcp.tool(name='screener_list_watch_rules', description='列出本地看盘提示规则及配置。', annotations=READONLY_ANNOTATIONS)
    async def screener_list_watch_rules() -> dict[str, Any]:
        return service.watch_rules_payload()

    @mcp.tool(name='screener_scan_watch_rules', description='试扫指定规则或当前启用规则；不保存触发、不发送通知。', annotations=READONLY_ANNOTATIONS)
    async def screener_scan_watch_rules(rule_id: str | None = None, symbol: Symbol | None = None) -> dict[str, Any]:
        return await service.scan_watch_rules_payload(rule_id, symbol)

    @mcp.tool(
        name='screener_get_orders',
        description='查询本地已同步的汇丰订单列表（支持按状态分类、股票代码、买卖方向过滤）。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_orders(
        category: str | None = None,
        symbol: str | None = None,
        side: str | None = None,
    ) -> dict[str, Any]:
        return await service.orders_payload(category=category, symbol=symbol, side=side)

    @mcp.tool(
        name='screener_get_realized_profit',
        description='查询基于已同步成交明细核算的已实现盈亏汇总。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_realized_profit() -> dict[str, Any]:
        return await service.realized_profit_payload()

    @mcp.tool(
        name='screener_get_notifications_history',
        description='查询近期价格预警、知行双线及模型模拟盘通知发送历史记录。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_notifications_history(limit: int = 50) -> dict[str, Any]:
        return await service.notifications_history_payload(limit=limit)

    @mcp.tool(
        name='screener_get_market_regime',
        description='获取三层大盘宏观温度快照（宽基 SPY/QQQ/IWM + 行业 SMH/SOXX/XLK + 宏观 ^VIX/^TNX/UUP 及门控状态）。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_market_regime() -> dict[str, Any]:
        return await service.market_regime_payload()

    @mcp.tool(
        name='screener_list_models',
        description='列出全部已归档的交易决策模型版本（含纯白盒规则基线与 LightGBM 模型参数及评估摘要）。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_list_models() -> dict[str, Any]:
        return await service.list_models_payload()

    @mcp.tool(
        name='screener_get_backtest_runs',
        description='查询历史零费率纯净沙盒回测运行记录列表（含核心收益、夏普、回撤指标）。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_backtest_runs(model_version: str | None = None, limit: int = 20) -> dict[str, Any]:
        return await service.backtest_runs_payload(model_version=model_version, limit=limit)

    @mcp.tool(
        name='screener_get_backtest_detail',
        description='获取指定回测运行编号（run_id）的完整净值曲线、基准对比与逐笔白盒+SHAP中文归因交割明细。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_backtest_detail(run_id: str) -> dict[str, Any]:
        return await service.backtest_detail_payload(run_id=run_id)

    @mcp.tool(
        name='screener_get_sim_portfolio',
        description='只读查询实时开盘模拟沙盒账户的资产净值、现金、虚拟持仓及当前止损防线（与汇丰真实账户完全隔离）。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_sim_portfolio(session_id: str = 'default-live') -> dict[str, Any]:
        return await service.sim_portfolio_payload(session_id=session_id)

    @mcp.tool(
        name='screener_get_sim_signals',
        description='查询实时开盘模拟沙盒的近期盯盘扫描信号、模型胜率打分与中文白盒决策归因日志。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_sim_signals(session_id: str = 'default-live', limit: int = 50) -> dict[str, Any]:
        return await service.sim_signals_payload(session_id=session_id, limit=limit)

    @mcp.tool(
        name='screener_get_dom_picker',
        description='只读查询 Chrome 扩展「页面元素拾取器」最新上报的脱敏 DOM 定位指纹（含推荐选择器、匹配数量、data-locale-key、aria 属性与所属容器 ID），用于辅助网页操作与扩展开发。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_dom_picker() -> dict[str, Any]:
        return service.dom_picker_payload()

    return mcp
