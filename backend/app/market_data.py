import asyncio
import hashlib
import logging
import math
import random
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar, cast

import httpx

from .schemas import AppSettings, Candle, CandleSeries, Interval, ProxyTestResult, QuoteData

logger = logging.getLogger('uvicorn.error')

YAHOO = 'https://query1.finance.yahoo.com'
ALPACA = 'https://data.alpaca.markets/v2/stocks'
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; USStockScreener/1.0)'}
WINDOWS: dict[Interval, tuple[int, str, str]] = {
    '1m': (60, '1m', '5d'), '5m': (300, '5m', '5d'), '15m': (900, '15m', '1mo'),
    '1h': (3600, '60m', '3mo'), '1d': (86400, '1d', '1y'),
}
ALPACA_BARS: dict[Interval, tuple[str, int]] = {
    '1m': ('1Min', 4), '5m': ('5Min', 10), '15m': ('15Min', 30),
    '1h': ('1Hour', 60), '1d': ('1Day', 365),
}
QUOTE_TTL = 2.5
ALPACA_QUOTE_TTL = 0.8
CANDLE_TTL: dict[Interval, float] = {'1m': 4.0, '5m': 4.0, '15m': 15.0, '1h': 15.0, '1d': 15.0}
FUNDAMENTALS_TTL = 600.0
BASES = {'AAPL': 225, 'NVDA': 138, 'MSFT': 420, 'TSLA': 275, 'QQQ': 510, 'SPY': 595}
T = TypeVar('T', QuoteData, CandleSeries)


def number(value: object) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def integer(value: object) -> int | None:
    result = number(value)
    return int(result) if result is not None else None


def client(proxy_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(proxy=proxy_url or None, timeout=10.0, headers=HEADERS, trust_env=False,
                             limits=httpx.Limits(max_connections=24, max_keepalive_connections=24, keepalive_expiry=30.0))


async def chart(
    http: httpx.AsyncClient,
    symbol: str,
    interval: str,
    span: str,
    *,
    include_prepost: bool = False,
) -> dict[str, Any]:
    params: dict[str, str] = {'interval': interval, 'range': span}
    if include_prepost:
        params['includePrePost'] = 'true'
    response = await http.get(f'{YAHOO}/v8/finance/chart/{symbol}', params=params)
    response.raise_for_status()
    result = response.json()['chart']['result'][0]
    if not isinstance(result, dict) or not isinstance(result.get('meta'), dict):
        raise ValueError('Yahoo 未返回有效的 Chart 数据')
    return result


async def test_proxy(proxy_url: str) -> ProxyTestResult:
    start = time.monotonic()
    try:
        settings = AppSettings(proxy_url=proxy_url)
        async with client(settings.proxy_url) as http:
            await chart(http, 'SPY', '1d', '5d')
        ok, message = True, 'Yahoo Finance 连通正常'
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        ok, message = False, f'无法访问 Yahoo Finance：{type(exc).__name__}'
        if isinstance(exc, httpx.HTTPStatusError):
            message += f'（HTTP {exc.response.status_code}）'
    return ProxyTestResult(ok=ok, latency_ms=round((time.monotonic() - start) * 1000), message=message)


def mock_candles(symbol: str, interval: Interval, now: int) -> list[Candle]:
    step = WINDOWS[interval][0]
    seed = int.from_bytes(hashlib.blake2s(symbol.encode(), digest_size=4).digest())
    base = BASES.get(symbol, 40 + seed % 410)

    def price(timestamp: int) -> float:
        # 用同一条时间函数生成各周期价格，切换周期不产生独立跳价。
        return round(base * (1 + .063 * math.sin(timestamp / 1_030_000 + seed % 37)
                             + .012 * math.sin(timestamp / 27_000 + seed % 17)
                             + .0016 * math.sin(timestamp / 1913 + seed % 9)), 2)

    end = now // step * step
    result: list[Candle] = []
    for stamp in range(end - 179 * step, end + step, step):
        until = min(stamp + step, now)
        points = [price(stamp + (until - stamp) * fraction // 8) for fraction in range(9)]
        rng = random.Random(seed + stamp + step)
        wiggle = base * min(.01, .0006 * math.sqrt(step / 60)) * rng.uniform(.2, 1)
        result.append(Candle(time=stamp, open=points[0], close=points[-1], high=round(max(points) + wiggle, 2),
                             low=round(min(points) - wiggle, 2), volume=int(rng.uniform(120, 1900) * (until - stamp) / 60)))
    return result


def mock_quote(symbol: str, now: int) -> QuoteData:
    candles = mock_candles(symbol, '1d', now)
    last, prev = candles[-1], candles[-2]
    price = last.close
    return QuoteData(symbol=symbol, price=price, source='mock', updated_at=datetime.fromtimestamp(now, UTC),
                     change=round(price - prev.close, 2), change_percent=round((price / prev.close - 1) * 100, 4),
                     open=last.open, high=last.high, low=last.low, prev_close=prev.close, volume=last.volume,
                     market_cap=price * 1_200_000_000, pe_ratio=23.8, week52_high=max(c.high for c in candles),
                     week52_low=min(c.low for c in candles), bid=round(price - .02, 2), ask=round(price + .02, 2),
                     bid_size=100 + now // 3 % 11 * 40, ask_size=100 + now // 7 % 9 * 50, spread=.04)


async def yahoo_quote(http: httpx.AsyncClient, symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
    async def details() -> dict[str, Any]:
        # Chart 是免 Key 基础源；补充端点若拒绝访问，不影响基础报价。
        try:
            response = await http.get(f'{YAHOO}/v7/finance/quote', params={'symbols': symbol}, timeout=2.0)
            response.raise_for_status()
            data = response.json()['quoteResponse']['result'][0]
            return data if isinstance(data, dict) else {}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
            return {}

    result, extra = await asyncio.gather(chart(http, symbol, '1d', '5d'), details(), return_exceptions=True)
    extra = extra if isinstance(extra, dict) else {}
    if not isinstance(result, dict):
        return {}, extra
    meta = result['meta'].copy()
    indicators = result.get('indicators')
    raw_series = indicators.get('quote') if isinstance(indicators, dict) else None
    day = raw_series[0] if isinstance(raw_series, list) and raw_series and isinstance(raw_series[0], dict) else {}
    raw_closes = day.get('close')
    closes = [value for value in raw_closes if number(value) is not None] if isinstance(raw_closes, list) else []
    for key, field in (('open', 'regularMarketOpen'), ('high', 'regularMarketDayHigh'),
                       ('low', 'regularMarketDayLow'), ('volume', 'regularMarketVolume')):
        entries = day.get(key)
        if number(meta.get(field)) is None and isinstance(entries, list) and entries and number(entries[-1]) is not None:
            meta[field] = entries[-1]
    if len(closes) >= 2:
        # 日线最后一根对应最近交易日；chartPreviousClose 是整个查询窗口前一日，不是昨收。
        meta['dailyPreviousClose'] = closes[-2]
    return meta, extra


async def finnhub_quote(http: httpx.AsyncClient, symbol: str, key: str) -> dict[str, Any]:
    response = await http.get('https://finnhub.io/api/v1/quote', params={'symbol': symbol}, headers={'X-Finnhub-Token': key})
    response.raise_for_status()
    quote = response.json()
    if (number(quote['c']) or 0) <= 0 or (number(quote['t']) or 0) <= 0:
        raise ValueError('Finnhub 未返回有效报价')
    return quote


def _parse_iso_time(raw: object, fallback: float) -> datetime:
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace('Z', '+00:00')).astimezone(UTC)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback, UTC)


async def alpaca_snapshots(
    http: httpx.AsyncClient, symbols: list[str], key: str, secret: str, clock: Callable[[], float]
) -> dict[str, QuoteData]:
    """通过 Alpaca 批量快照接口一次性拉取多只标的的实时报价与 L1 盘口。"""
    headers = {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}
    response = await http.get(
        f'{ALPACA}/snapshots',
        params={'symbols': ','.join(symbols), 'feed': 'iex'},
        headers=headers,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        return {}
    now = clock()
    output: dict[str, QuoteData] = {}
    for symbol in symbols:
        snap = payload.get(symbol)
        if not isinstance(snap, dict):
            continue
        trade = snap.get('latestTrade') if isinstance(snap.get('latestTrade'), dict) else {}
        quote = snap.get('latestQuote') if isinstance(snap.get('latestQuote'), dict) else {}
        daily = snap.get('dailyBar') if isinstance(snap.get('dailyBar'), dict) else {}
        prev_daily = snap.get('prevDailyBar') if isinstance(snap.get('prevDailyBar'), dict) else {}
        price = number(trade.get('p')) or number(daily.get('c'))
        if price is None or price <= 0:
            continue
        prev = number(prev_daily.get('c'))
        bid, ask = number(quote.get('bp')), number(quote.get('ap'))
        bid_size = integer(quote.get('bs')) if bid and bid > 0 else None
        ask_size = integer(quote.get('as')) if ask and ask > 0 else None
        updated_at = _parse_iso_time(trade.get('t') or quote.get('t'), now)
        output[symbol] = QuoteData(
            symbol=symbol,
            price=price,
            source='alpaca',
            updated_at=updated_at,
            prev_close=prev,
            change=round(price - prev, 4) if prev else None,
            change_percent=round((price / prev - 1) * 100, 4) if prev else None,
            open=number(daily.get('o')),
            high=number(daily.get('h')),
            low=number(daily.get('l')),
            volume=integer(daily.get('v')),
            bid=bid if bid and bid > 0 else None,
            ask=ask if ask and ask > 0 else None,
            bid_size=bid_size,
            ask_size=ask_size,
            spread=round(ask - bid, 4) if bid and ask and ask >= bid > 0 else None,
        )
    return output


async def alpaca_bars_range(
    http: httpx.AsyncClient,
    symbol: str,
    interval: Interval,
    key: str,
    secret: str,
    *,
    start_dt: datetime | None = None,
    end_dt: datetime | None = None,
    max_pages: int = 20,
) -> CandleSeries:
    """支持时间区间与 next_page_token 分页拉取 Alpaca IEX 历史 K 线。"""
    timeframe, days = ALPACA_BARS[interval]
    start_str = (start_dt or (datetime.now(UTC) - timedelta(days=days))).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    end_str = (end_dt or datetime.now(UTC)).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    headers = {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}
    bars_map: dict[int, Candle] = {}
    page_token: str | None = None
    for _ in range(max_pages):
        params: dict[str, Any] = {
            'timeframe': timeframe,
            'start': start_str,
            'end': end_str,
            'limit': 10000,
            'sort': 'asc',
            'feed': 'iex',
            'adjustment': 'split',
        }
        if page_token:
            params['page_token'] = page_token
        response = await http.get(f'{ALPACA}/{symbol}/bars', params=params, headers=headers)
        response.raise_for_status()
        payload = response.json()
        for item in payload.get('bars') or []:
            if not isinstance(item, dict):
                continue
            o, h, lo, c = number(item.get('o')), number(item.get('h')), number(item.get('l')), number(item.get('c'))
            if o is None or h is None or lo is None or c is None:
                continue
            ts = int(_parse_iso_time(item.get('t'), 0).timestamp())
            if ts <= 0:
                continue
            bars_map[ts] = Candle(time=ts, open=o, high=h, low=lo, close=c, volume=integer(item.get('v')))
        page_token = payload.get('next_page_token')
        if not page_token:
            break
    if not bars_map:
        raise ValueError('Alpaca 未返回有效 K 线')
    return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=[bars_map[t] for t in sorted(bars_map)])


async def alpaca_bars(http: httpx.AsyncClient, symbol: str, interval: Interval, key: str, secret: str) -> CandleSeries:
    """拉取 Alpaca IEX 历史 K 线。"""
    timeframe, days = ALPACA_BARS[interval]
    start = (datetime.now(UTC) - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
    headers = {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}
    response = await http.get(
        f'{ALPACA}/{symbol}/bars',
        params={'timeframe': timeframe, 'start': start, 'limit': 200, 'sort': 'desc', 'feed': 'iex', 'adjustment': 'split'},
        headers=headers,
    )
    response.raise_for_status()
    raw_bars = response.json().get('bars') or []
    bars: list[Candle] = []
    for item in raw_bars:
        if not isinstance(item, dict):
            continue
        o, h, lo, c = number(item.get('o')), number(item.get('h')), number(item.get('l')), number(item.get('c'))
        if o is None or h is None or lo is None or c is None:
            continue
        ts = int(_parse_iso_time(item.get('t'), 0).timestamp())
        if ts <= 0:
            continue
        bars.append(Candle(time=ts, open=o, high=h, low=lo, close=c, volume=integer(item.get('v'))))
    if not bars:
        raise ValueError('Alpaca 未返回有效 K 线')
    bars.sort(key=lambda bar: bar.time)
    return CandleSeries(symbol=symbol, interval=interval, source='alpaca', candles=bars)


class MarketData:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.cache: OrderedDict[tuple[str, ...], tuple[float, QuoteData | CandleSeries]] = OrderedDict()
        self.last_real: dict[tuple[str, ...], QuoteData | CandleSeries] = {}
        self.clients: dict[str, httpx.AsyncClient] = {}
        self.locks = [asyncio.Lock() for _ in range(32)]
        self.limit = asyncio.Semaphore(12)
        self.fundamentals: dict[str, tuple[float, dict[str, float | None]]] = {}
        self._fund_inflight: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    def http(self, proxy_url: str) -> httpx.AsyncClient:
        if proxy_url not in self.clients:
            self.clients[proxy_url] = client(proxy_url)
        return self.clients[proxy_url]

    async def reset_http(self, proxy_url: str) -> None:
        old = self.clients.pop(proxy_url, None)
        if old is not None:
            await old.aclose()

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        clients = list(self.clients.values())
        self.clients.clear()
        await asyncio.gather(*(http.aclose() for http in clients))

    async def cached(self, real_key: tuple[str, ...], config_key: tuple[str, ...], ttl: float,
                     fetch: Callable[[], Awaitable[T]] | None, mock: Callable[[], T],
                     proxy_url: str = '') -> T:
        key = (*real_key, *config_key)
        # 合并同一键的并发请求，避免 REST、图表和推送同时打到上游。
        async with self.locks[hash(real_key) % len(self.locks)]:
            record = self.cache.get(key)
            if record and time.monotonic() - record[0] < ttl:
                return cast(T, record[1])
            if fetch is None:
                value = mock()
            else:
                try:
                    async with self.limit:
                        value = await fetch()
                except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, OverflowError, OSError) as exc:
                    logger.warning('上游行情请求失败 %s: %s: %s', real_key, type(exc).__name__, exc)
                    if isinstance(exc, httpx.TransportError):
                        await self.reset_http(proxy_url)
                    # 配置变更不丢弃最后真实行情；兜底不刷新 TTL，下次立即重试。
                    stale = self.last_real.get(real_key)
                    return cast(T, stale) if stale is not None else mock()
                self.last_real[real_key] = value
            self.cache[key] = (time.monotonic(), value)
            self.cache.move_to_end(key)
            if len(self.cache) > 512:
                self.cache.popitem(last=False)
            return value

    def _apply_fundamentals(self, q: QuoteData) -> QuoteData:
        if q.source == 'mock':
            return q
        record = self.fundamentals.get(q.symbol)
        if not record:
            return q
        _, data = record
        return q.model_copy(update={
            'market_cap': q.market_cap or data.get('market_cap'),
            'pe_ratio': q.pe_ratio or data.get('pe_ratio'),
            'week52_high': q.week52_high or data.get('week52_high'),
            'week52_low': q.week52_low or data.get('week52_low'),
        })

    def _schedule_fundamentals(self, symbol: str, proxy_url: str) -> None:
        record = self.fundamentals.get(symbol)
        if (record and time.monotonic() - record[0] < FUNDAMENTALS_TTL) or symbol in self._fund_inflight:
            return
        self._fund_inflight.add(symbol)

        async def _load() -> None:
            try:
                def _fetch() -> dict[str, float | None]:
                    import yfinance as yf
                    ticker = yf.Ticker(symbol)
                    info = ticker.info or {}
                    return {
                        'market_cap': number(info.get('marketCap')),
                        'pe_ratio': number(info.get('trailingPE')),
                        'week52_high': number(info.get('fiftyTwoWeekHigh')),
                        'week52_low': number(info.get('fiftyTwoWeekLow')),
                    }
                data = await asyncio.to_thread(_fetch)
                self.fundamentals[symbol] = (time.monotonic(), data)
            except Exception:
                self.fundamentals[symbol] = (time.monotonic() - FUNDAMENTALS_TTL + 60, {})
            finally:
                self._fund_inflight.discard(symbol)

        task = asyncio.create_task(_load())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    def _has_alpaca(settings: AppSettings) -> bool:
        return bool(settings.alpaca_api_key and settings.alpaca_api_secret)

    async def quote(self, symbol: str, settings: AppSettings) -> QuoteData:
        async def fetch() -> QuoteData:
            http = self.http(settings.proxy_url)
            if self._has_alpaca(settings) and settings.data_source in ('auto', 'alpaca'):
                try:
                    snaps = await alpaca_snapshots(http, [symbol], settings.alpaca_api_key, settings.alpaca_api_secret, self.clock)
                    if symbol in snaps:
                        return snaps[symbol]
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                    logger.warning('Alpaca 报价失败 %s: %s: %s', symbol, type(exc).__name__, exc)
                    if settings.data_source == 'alpaca':
                        raise

            if settings.data_source == 'alpaca':
                raise ValueError('未配置 Alpaca API Key / Secret')

            requests: list[Awaitable[Any]] = [yahoo_quote(http, symbol)]
            if settings.finnhub_api_key and settings.data_source in ('auto', 'finnhub'):
                requests.append(finnhub_quote(http, symbol, settings.finnhub_api_key))
            results = await asyncio.gather(*requests, return_exceptions=True)
            meta, extra = results[0] if isinstance(results[0], tuple) else ({}, {})
            fin = results[1] if len(results) == 2 and isinstance(results[1], dict) else {}
            price = number(fin.get('c')) or number(extra.get('regularMarketPrice')) or number(meta.get('regularMarketPrice'))
            if price is None or price <= 0:
                raise ValueError('无有效报价')
            prev = number(fin.get('pc')) or number(extra.get('regularMarketPreviousClose')) or number(meta.get('dailyPreviousClose'))
            bid, ask = number(extra.get('bid')), number(extra.get('ask'))
            stamp = number(fin.get('t')) or number(extra.get('regularMarketTime')) or number(meta.get('regularMarketTime')) or self.clock()
            return QuoteData(symbol=symbol, price=price, source='finnhub' if fin else 'yahoo',
                             updated_at=datetime.fromtimestamp(stamp, UTC), prev_close=prev,
                             change=round(price - prev, 4) if prev else None,
                             change_percent=round((price / prev - 1) * 100, 4) if prev else None,
                             open=number(fin.get('o')) or number(extra.get('regularMarketOpen')) or number(meta.get('regularMarketOpen')),
                             high=number(fin.get('h')) or number(extra.get('regularMarketDayHigh')) or number(meta.get('regularMarketDayHigh')),
                             low=number(fin.get('l')) or number(extra.get('regularMarketDayLow')) or number(meta.get('regularMarketDayLow')),
                             volume=integer(extra.get('regularMarketVolume', meta.get('regularMarketVolume'))),
                             market_cap=number(extra.get('marketCap')), pe_ratio=number(extra.get('trailingPE')),
                             week52_high=number(extra.get('fiftyTwoWeekHigh', meta.get('fiftyTwoWeekHigh'))),
                             week52_low=number(extra.get('fiftyTwoWeekLow', meta.get('fiftyTwoWeekLow'))),
                             bid=bid if bid and bid > 0 else None, ask=ask if ask and ask > 0 else None,
                             bid_size=integer(extra.get('bidSize')) if bid and bid > 0 else None,
                             ask_size=integer(extra.get('askSize')) if ask and ask > 0 else None,
                             spread=round(ask - bid, 4) if bid and ask and ask >= bid > 0 else None)

        config_key = (settings.data_source, settings.proxy_url, settings.finnhub_api_key, settings.alpaca_api_key, settings.alpaca_api_secret)
        ttl = ALPACA_QUOTE_TTL if self._has_alpaca(settings) and settings.data_source in ('auto', 'alpaca') else QUOTE_TTL
        result = await self.cached(('quote', symbol), config_key, ttl,
                                   None if settings.data_source == 'mock' else fetch,
                                   lambda: mock_quote(symbol, int(self.clock())),
                                   proxy_url=settings.proxy_url)
        if result.source == 'alpaca' and (result.market_cap is None or result.pe_ratio is None):
            self._schedule_fundamentals(symbol, settings.proxy_url)
        return self._apply_fundamentals(result)

    async def quotes(self, symbols: list[str], settings: AppSettings) -> list[QuoteData]:
        if not symbols:
            return []
        if self._has_alpaca(settings) and settings.data_source in ('auto', 'alpaca'):
            config_key = (settings.data_source, settings.proxy_url, settings.finnhub_api_key, settings.alpaca_api_key, settings.alpaca_api_secret)
            now_mono = time.monotonic()
            cached_map: dict[str, QuoteData] = {}
            missing: list[str] = []
            for sym in symbols:
                rec = self.cache.get(('quote', sym, *config_key))
                if rec and now_mono - rec[0] < ALPACA_QUOTE_TTL:
                    cached_map[sym] = cast(QuoteData, rec[1])
                else:
                    missing.append(sym)
            if missing:
                try:
                    async with self.limit:
                        snaps = await alpaca_snapshots(self.http(settings.proxy_url), missing, settings.alpaca_api_key, settings.alpaca_api_secret, self.clock)
                    stamp = time.monotonic()
                    for sym, q in snaps.items():
                        self.last_real[('quote', sym)] = q
                        self.cache[('quote', sym, *config_key)] = (stamp, q)
                        self.cache.move_to_end(('quote', sym, *config_key))
                        cached_map[sym] = q
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                    logger.warning('Alpaca 批量快照失败: %s: %s', type(exc).__name__, exc)
                    if isinstance(exc, httpx.TransportError):
                        await self.reset_http(settings.proxy_url)
            if len(cached_map) == len(symbols):
                out: list[QuoteData] = []
                for sym in symbols:
                    q = cached_map[sym]
                    if q.market_cap is None or q.pe_ratio is None:
                        self._schedule_fundamentals(sym, settings.proxy_url)
                    out.append(self._apply_fundamentals(q))
                return out
        return list(await asyncio.gather(*(self.quote(symbol, settings) for symbol in symbols)))

    async def candles(self, symbol: str, interval: Interval, settings: AppSettings) -> CandleSeries:
        async def fetch() -> CandleSeries:
            # 用请求开始时点表示最早可能取得的快照；缓存复用时不能刷新该时间。
            observed_at = int(self.clock())
            http = self.http(settings.proxy_url)
            if self._has_alpaca(settings) and settings.data_source in ('auto', 'alpaca'):
                try:
                    result = await alpaca_bars(http, symbol, interval, settings.alpaca_api_key, settings.alpaca_api_secret)
                    return result.model_copy(update={'observed_at_ts': observed_at})
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                    logger.warning('Alpaca K线失败 %s/%s: %s: %s', symbol, interval, type(exc).__name__, exc)
                    if settings.data_source == 'alpaca':
                        raise
            if settings.data_source == 'alpaca':
                raise ValueError('未配置 Alpaca API Key / Secret')
            _, period, span = WINDOWS[interval]
            result = await chart(http, symbol, period, span)
            series = result['indicators']['quote'][0]
            bars: dict[int, Candle] = {}
            for stamp, o, h, lo, c, v in zip(result['timestamp'], *(series[k] for k in ('open', 'high', 'low', 'close', 'volume'))):
                if isinstance(stamp, int) and all(number(value) is not None for value in (o, h, lo, c)):
                    bars[stamp] = Candle(time=stamp, open=o, high=h, low=lo, close=c, volume=integer(v))
            if not bars:
                raise ValueError('无有效 K 线')
            return CandleSeries(
                symbol=symbol, interval=interval, source='yahoo',
                candles=[bars[t] for t in sorted(bars)], observed_at_ts=observed_at,
            )

        def mock() -> CandleSeries:
            return CandleSeries(symbol=symbol, interval=interval, source='mock', candles=mock_candles(symbol, interval, int(self.clock())))

        config_key = (settings.data_source, settings.proxy_url, settings.alpaca_api_key, settings.alpaca_api_secret)
        return await self.cached(('candles', symbol, interval), config_key, CANDLE_TTL[interval],
                                 None if settings.data_source == 'mock' else fetch, mock,
                                 proxy_url=settings.proxy_url)
