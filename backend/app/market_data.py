import asyncio
import hashlib
import math
import random
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar, cast

import httpx

from .schemas import AppSettings, Candle, CandleSeries, Interval, ProxyTestResult, QuoteData

YAHOO = 'https://query1.finance.yahoo.com'
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; USStockScreener/1.0)'}
WINDOWS: dict[Interval, tuple[int, str, str]] = {
    '1m': (60, '1m', '5d'), '5m': (300, '5m', '5d'), '15m': (900, '15m', '1mo'),
    '1h': (3600, '60m', '1mo'), '1d': (86400, '1d', '1y'),
}
QUOTE_TTL = 2.5
CANDLE_TTL: dict[Interval, float] = {'1m': 4.0, '5m': 4.0, '15m': 15.0, '1h': 15.0, '1d': 15.0}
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


async def chart(http: httpx.AsyncClient, symbol: str, interval: str, span: str) -> dict[str, Any]:
    response = await http.get(f'{YAHOO}/v8/finance/chart/{symbol}', params={'interval': interval, 'range': span})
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


class MarketData:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.cache: OrderedDict[tuple[str, ...], tuple[float, QuoteData | CandleSeries]] = OrderedDict()
        self.last_real: dict[tuple[str, ...], QuoteData | CandleSeries] = {}
        self.clients: dict[str, httpx.AsyncClient] = {}
        self.locks = [asyncio.Lock() for _ in range(32)]
        self.limit = asyncio.Semaphore(12)

    def http(self, proxy_url: str) -> httpx.AsyncClient:
        if proxy_url not in self.clients:
            self.clients[proxy_url] = client(proxy_url)
        return self.clients[proxy_url]

    async def aclose(self) -> None:
        clients = list(self.clients.values())
        self.clients.clear()
        await asyncio.gather(*(http.aclose() for http in clients))

    async def cached(self, real_key: tuple[str, ...], config_key: tuple[str, ...], ttl: float,
                     fetch: Callable[[], Awaitable[T]] | None, mock: Callable[[], T]) -> T:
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
                except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, OverflowError, OSError):
                    # 配置变更不丢弃最后真实行情；兜底不刷新 TTL，下次立即重试。
                    stale = self.last_real.get(real_key)
                    return cast(T, stale) if stale is not None else mock()
                self.last_real[real_key] = value
            self.cache[key] = (time.monotonic(), value)
            self.cache.move_to_end(key)
            if len(self.cache) > 512:
                self.cache.popitem(last=False)
            return value

    async def quote(self, symbol: str, settings: AppSettings) -> QuoteData:
        async def fetch() -> QuoteData:
            http = self.http(settings.proxy_url)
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

        config_key = (settings.data_source, settings.proxy_url, settings.finnhub_api_key)
        return await self.cached(('quote', symbol), config_key, QUOTE_TTL,
                                 None if settings.data_source == 'mock' else fetch,
                                 lambda: mock_quote(symbol, int(self.clock())))

    async def quotes(self, symbols: list[str], settings: AppSettings) -> list[QuoteData]:
        return list(await asyncio.gather(*(self.quote(symbol, settings) for symbol in symbols)))

    async def candles(self, symbol: str, interval: Interval, settings: AppSettings) -> CandleSeries:
        async def fetch() -> CandleSeries:
            _, period, span = WINDOWS[interval]
            result = await chart(self.http(settings.proxy_url), symbol, period, span)
            series = result['indicators']['quote'][0]
            bars: dict[int, Candle] = {}
            for stamp, o, h, lo, c, v in zip(result['timestamp'], *(series[k] for k in ('open', 'high', 'low', 'close', 'volume'))):
                if isinstance(stamp, int) and all(number(value) is not None for value in (o, h, lo, c)):
                    bars[stamp] = Candle(time=stamp, open=o, high=h, low=lo, close=c, volume=integer(v))
            if not bars:
                raise ValueError('无有效 K 线')
            return CandleSeries(symbol=symbol, interval=interval, source='yahoo', candles=[bars[t] for t in sorted(bars)])

        def mock() -> CandleSeries:
            return CandleSeries(symbol=symbol, interval=interval, source='mock', candles=mock_candles(symbol, interval, int(self.clock())))

        config_key = (settings.data_source, settings.proxy_url)
        return await self.cached(('candles', symbol, interval), config_key, CANDLE_TTL[interval],
                                 None if settings.data_source == 'mock' else fetch, mock)
