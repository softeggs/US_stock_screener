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
from .market_data import MarketData
from .hsbc_status import HsbcStatusStore
from .schemas import ActiveViewState, Candle, CrossPredictorConfig, Interval
from .storage import Storage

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
) -> dict[str, Any]:
    """展开指定周期最近 N 根 K 线与全套技术指标，便于 AI 精讲形态。"""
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

    clamped = max(1, min(120, limit))
    start_idx = max(0, len(candles) - clamped)
    rows: list[dict[str, Any]] = []
    for i in range(start_idx, len(candles)):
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

    return {
        'symbol': symbol,
        'interval': interval,
        'source': source,
        'time_zone': tz_short,
        'total_bars': len(candles),
        'returned_bars': len(rows),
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
    ) -> None:
        self.settings_store = settings_store
        self.storage = storage
        self.market = market
        self.get_view_state = get_view_state
        self.hsbc_status = hsbc_status or HsbcStatusStore()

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

    async def candles_detail_payload(self, symbol: str | None = None, interval: Interval | None = None, limit: int = 30) -> dict[str, Any]:
        view = self.get_view_state()
        target = self.resolve_symbol(symbol)
        iv: Interval = interval or view.interval
        cfg = self.settings_store.load()
        series = await self.market.candles(target, iv, cfg)
        return compute_candles_detail(target, iv, series.source, series.candles, cfg.time_zone, limit=limit)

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
        description='展开指定股票和周期（1m/5m/15m/1h/1d）的详细 K 线 OHLCV 与逐根技术指标（MA5/10/20/60、MACD、RSI14、BOLL、ATR14）。不传 symbol 或 interval 时自动使用用户当前页面设置。',
        annotations=READONLY_ANNOTATIONS,
    )
    async def screener_get_candles_and_indicators(
        symbol: str | None = None,
        interval: Interval | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        return await service.candles_detail_payload(symbol=symbol, interval=interval, limit=limit)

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

    return mcp
