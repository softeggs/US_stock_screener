"""多源历史行情提供者与美东常规时段（RTH）标记工具。

支持：
1. AlpacaHistoricalProvider：基于 next_page_token 的完整多年历史分页拉取（Stage A）。
2. YahooHistoricalProvider：支持盘前盘后标记的指数（^VIX/^TNX/UUP）与补充个股拉取。
3. MarketDataProvider 抽象接口：为 Stage B 接入 Polygon(Massive) / Databento 全市场 SIP 源预留统一契约。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .config import Interval
from .schemas import BarRecord

logger = logging.getLogger(__name__)
NY_TZ = ZoneInfo('America/New_York')

YAHOO_BASE = 'https://query1.finance.yahoo.com'
ALPACA_BASE = 'https://data.alpaca.markets/v2/stocks'
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; USStockQuantLab/1.0)'}

ALPACA_TIMEFRAMES: dict[Interval, str] = {
    '1m': '1Min',
    '5m': '5Min',
    '15m': '15Min',
    '1h': '1Hour',
    '1d': '1Day',
}

YAHOO_INTERVALS: dict[Interval, tuple[str, str]] = {
    '1m': ('1m', '7d'),
    '5m': ('5m', '60d'),
    '15m': ('15m', '60d'),
    '1h': ('60m', '730d'),
    '1d': ('1d', '5y'),
}


def is_us_regular_hours(timestamp: int) -> bool:
    """判断 Unix 时间戳（秒）是否位于美东常规交易时段 RTH（09:30 <= t < 16:00，周一至周五）。"""
    dt = datetime.fromtimestamp(timestamp, UTC).astimezone(NY_TZ)
    if dt.weekday() >= 5:
        return False
    minutes = dt.hour * 60 + dt.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


def _finite_float(val: object) -> float | None:
    if isinstance(val, (int, float)) and math.isfinite(val):
        return float(val)
    return None


def _parse_iso_ts(raw: object) -> int:
    if isinstance(raw, str) and raw:
        try:
            return int(datetime.fromisoformat(raw.replace('Z', '+00:00')).astimezone(UTC).timestamp())
        except ValueError:
            return 0
    return 0


def load_runtime_settings(settings_path: Path | None = None) -> dict[str, str]:
    """安全读取本机 settings.json 或环境变量中的代理与行情 API 凭据（绝不打印或外泄）。"""
    candidates = [
        settings_path,
        Path(__file__).resolve().parent.parent.parent / 'US_stock_screener' / 'backend' / 'data' / 'settings.json',
        Path('/Users/shuangjiaolasi/Code/US_stock_screener/backend/data/settings.json'),
    ]
    data: dict[str, Any] = {}
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    data = loaded
                    break
            except (OSError, ValueError):
                continue

    return {
        'proxy_url': os.environ.get('SCREENER_PROXY_URL', str(data.get('proxy_url', '') or '')).strip(),
        'alpaca_api_key': os.environ.get('ALPACA_API_KEY', str(data.get('alpaca_api_key', '') or '')).strip(),
        'alpaca_api_secret': os.environ.get('ALPACA_API_SECRET', str(data.get('alpaca_api_secret', '') or '')).strip(),
    }


class MarketDataProvider(ABC):
    """上游历史行情数据库插件抽象基类（预留 Stage B Polygon/Databento 接入点）。"""

    name: str = 'base'

    @abstractmethod
    async def fetch_bars(
        self,
        symbol: str,
        interval: Interval,
        start_dt: datetime,
        end_dt: datetime,
        *,
        include_prepost: bool = True,
    ) -> list[BarRecord]:
        """按时间区间拉取标准化历史 OHLCV K 线。"""


class AlpacaHistoricalProvider(MarketDataProvider):
    """Alpaca v2 历史分页行情拉取器（支持 next_page_token 多年拉取）。"""

    name = 'alpaca'

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        proxy_url: str = '',
        feed: str = 'iex',
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.proxy_url = proxy_url.strip()
        self.feed = feed
        self._shared_client = client
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    async def fetch_bars(
        self,
        symbol: str,
        interval: Interval,
        start_dt: datetime,
        end_dt: datetime,
        *,
        include_prepost: bool = True,
    ) -> list[BarRecord]:
        if not self.is_configured() or symbol.startswith('^'):
            return []

        timeframe = ALPACA_TIMEFRAMES[interval]
        headers = {'APCA-API-KEY-ID': self.api_key, 'APCA-API-SECRET-KEY': self.api_secret}
        start_iso = start_dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        end_iso = end_dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')

        bars: dict[int, BarRecord] = {}
        page_token: str | None = None
        own_client = self._shared_client is None
        http = self._shared_client or httpx.AsyncClient(
            proxy=self.proxy_url or None,
            timeout=20.0,
            headers=HEADERS,
            trust_env=False,
        )
        try:
            for _ in range(120):
                params: dict[str, Any] = {
                    'timeframe': timeframe,
                    'start': start_iso,
                    'end': end_iso,
                    'limit': 10000,
                    'sort': 'asc',
                    'feed': self.feed,
                    'adjustment': 'split',
                }
                if page_token:
                    params['page_token'] = page_token
                for attempt in range(5):
                    try:
                        # 所有并发标的共用请求节流，避免各自等待仍叠加超出配额。
                        async with self._request_lock:
                            loop = asyncio.get_running_loop()
                            await asyncio.sleep(max(0.0, self._next_request_at - loop.time()))
                            self._next_request_at = loop.time() + 0.32
                        resp = await http.get(f'{ALPACA_BASE}/{symbol}/bars', params=params, headers=headers)
                        resp.raise_for_status()
                        break
                    except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                        limited = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
                        if attempt == 4 or (isinstance(exc, httpx.HTTPStatusError) and not limited):
                            raise
                        # 限流时尊重服务端要求的等待时间，不通过并发重发绕过配额。
                        delay = min(5.0, float(2 ** attempt))
                        if limited:
                            retry_after = exc.response.headers.get('Retry-After', '')
                            if retry_after.isdecimal():
                                delay = max(delay, int(retry_after))
                            self._next_request_at = max(self._next_request_at, asyncio.get_running_loop().time() + delay)
                        await asyncio.sleep(delay)
                payload = resp.json()
                for item in payload.get('bars') or []:
                    if not isinstance(item, dict):
                        continue
                    o = _finite_float(item.get('o'))
                    h = _finite_float(item.get('h'))
                    lo = _finite_float(item.get('l'))
                    c = _finite_float(item.get('c'))
                    if o is None or h is None or lo is None or c is None or c <= 0:
                        continue
                    ts = _parse_iso_ts(item.get('t'))
                    if ts <= 0:
                        continue
                    rth = True if interval == '1d' else is_us_regular_hours(ts)
                    if not include_prepost and not rth:
                        continue
                    vol_raw = _finite_float(item.get('v'))
                    bars[ts] = BarRecord(
                        time=ts,
                        open=o,
                        high=h,
                        low=lo,
                        close=c,
                        volume=int(vol_raw) if vol_raw is not None else 0,
                        is_rth=rth,
                    )
                page_token = payload.get('next_page_token')
                if not page_token:
                    break
            else:
                logger.warning('Alpaca %s %s 已达分页上限，返回的覆盖区间可能不完整', symbol, interval)
        finally:
            if own_client:
                await http.aclose()
        return [bars[ts] for ts in sorted(bars)]


class YahooHistoricalProvider(MarketDataProvider):
    """Yahoo Finance Chart 历史拉取器（支持 ^VIX / ^TNX 指数及盘前盘后标记）。"""

    name = 'yahoo'

    def __init__(self, proxy_url: str = '', client: httpx.AsyncClient | None = None) -> None:
        self.proxy_url = proxy_url.strip()
        self._shared_client = client

    async def fetch_bars(
        self,
        symbol: str,
        interval: Interval,
        start_dt: datetime,
        end_dt: datetime,
        *,
        include_prepost: bool = True,
    ) -> list[BarRecord]:
        y_iv, _ = YAHOO_INTERVALS[interval]
        params: dict[str, Any] = {
            'interval': y_iv,
            'includePrePost': 'true' if include_prepost and interval != '1d' else 'false',
        }
        # Yahoo 1m/5m/15m 对 period1/period2 跨度有上限限制，按各自最大可用窗裁剪
        max_days = {'1m': 7, '5m': 58, '15m': 58, '1h': 720, '1d': 3650}[interval]
        effective_start = max(start_dt.astimezone(UTC), datetime.now(UTC) - timedelta(days=max_days))
        end_utc = end_dt.astimezone(UTC)
        if effective_start >= end_utc:
            return []
        params['period1'] = int(effective_start.timestamp())
        params['period2'] = int(end_utc.timestamp())

        own_client = self._shared_client is None
        http = self._shared_client or httpx.AsyncClient(
            proxy=self.proxy_url or None,
            timeout=20.0,
            headers=HEADERS,
            trust_env=False,
        )
        try:
            resp = await http.get(f'{YAHOO_BASE}/v8/finance/chart/{symbol}', params=params)
            resp.raise_for_status()
            data = resp.json()['chart']['result'][0]
        finally:
            if own_client:
                await http.aclose()

        timestamps = data.get('timestamp') or []
        quote_list = (data.get('indicators') or {}).get('quote') or []
        if not timestamps or not quote_list:
            return []
        q = quote_list[0]
        opens = q.get('open') or []
        highs = q.get('high') or []
        lows = q.get('low') or []
        closes = q.get('close') or []
        volumes = q.get('volume') or []

        bars: dict[int, BarRecord] = {}
        for idx, raw_ts in enumerate(timestamps):
            if not isinstance(raw_ts, (int, float)):
                continue
            ts = int(raw_ts)
            o = _finite_float(opens[idx] if idx < len(opens) else None)
            h = _finite_float(highs[idx] if idx < len(highs) else None)
            lo = _finite_float(lows[idx] if idx < len(lows) else None)
            c = _finite_float(closes[idx] if idx < len(closes) else None)
            if o is None or h is None or lo is None or c is None or c <= 0:
                continue
            rth = True if interval == '1d' else is_us_regular_hours(ts)
            if not include_prepost and not rth:
                continue
            v = _finite_float(volumes[idx] if idx < len(volumes) else None)
            bars[ts] = BarRecord(
                time=ts,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=int(v) if v is not None else 0,
                is_rth=rth,
            )
        return [bars[ts] for ts in sorted(bars)]


async def fetch_best_history(
    symbol: str,
    interval: Interval,
    start_dt: datetime,
    end_dt: datetime,
    *,
    alpaca: AlpacaHistoricalProvider | None = None,
    yahoo: YahooHistoricalProvider | None = None,
    include_prepost: bool = True,
) -> tuple[list[BarRecord], str]:
    """智能路由：股票长历史优先 Alpaca 分页，指数或回退使用 Yahoo。"""
    if alpaca and alpaca.is_configured() and not symbol.startswith('^'):
        try:
            bars = await alpaca.fetch_bars(symbol, interval, start_dt, end_dt, include_prepost=include_prepost)
            if bars:
                return bars, 'alpaca'
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.warning('Alpaca 拉取 %s %s 失败，尝试 Yahoo 回退: %s', symbol, interval, status)
            await asyncio.sleep(0.05)

    if yahoo:
        try:
            bars = await yahoo.fetch_bars(symbol, interval, start_dt, end_dt, include_prepost=include_prepost)
            if bars:
                return bars, 'yahoo'
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.warning('Yahoo 拉取 %s %s 失败: %s', symbol, interval, status)
    return [], 'none'
