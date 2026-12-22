"""基于 DuckDB + Parquet 的本地多周期美股历史时序数仓。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from time import sleep
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from .config import (
    ALL_TRACKED_SYMBOLS,
    Interval,
    get_parquet_cache_dir,
    get_warehouse_db_path,
    safe_symbol_filename,
)
from .data_providers import (
    HEADERS,
    AlpacaHistoricalProvider,
    YahooHistoricalProvider,
    fetch_best_history,
    load_runtime_settings,
)
from .schemas import BarRecord

logger = logging.getLogger(__name__)


class MarketWarehouse:
    """统一管理本地多年多周期历史 K 线（支持 RTH 隔离与跨 Worktree 零拷贝读取）。"""

    def __init__(
        self,
        db_path: Path | None = None,
        parquet_dir: Path | None = None,
    ) -> None:
        self.db_path = db_path or get_warehouse_db_path()
        self.parquet_dir = parquet_dir or get_parquet_cache_dir()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self, *, read_only: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
        for attempt in range(12):
            try:
                con = duckdb.connect(str(self.db_path), read_only=read_only)
                break
            except duckdb.IOException as exc:
                # 仅等待暂时冲突的文件锁，绝不修改锁或进程；其他错误原样抛出。
                if attempt == 11 or 'could not set lock' not in str(exc).lower():
                    raise
                sleep(min(1.75, 0.1 * 2 ** attempt))
        try:
            yield con
        finally:
            con.close()

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS bars (
                    symbol VARCHAR NOT NULL,
                    interval VARCHAR NOT NULL,
                    time BIGINT NOT NULL,
                    open DOUBLE NOT NULL,
                    high DOUBLE NOT NULL,
                    low DOUBLE NOT NULL,
                    close DOUBLE NOT NULL,
                    volume BIGINT NOT NULL,
                    is_rth BOOLEAN NOT NULL,
                    source VARCHAR NOT NULL,
                    PRIMARY KEY (symbol, interval, time)
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_log (
                    symbol VARCHAR NOT NULL,
                    interval VARCHAR NOT NULL,
                    source VARCHAR NOT NULL,
                    bar_count BIGINT NOT NULL,
                    min_time BIGINT,
                    max_time BIGINT,
                    updated_at VARCHAR NOT NULL,
                    PRIMARY KEY (symbol, interval)
                )
                """
            )

    def upsert_bars(
        self,
        symbol: str,
        interval: Interval,
        bars: Sequence[BarRecord],
        *,
        source: str = 'alpaca',
        write_parquet: bool = True,
    ) -> int:
        """基于 PyArrow 零拷贝向 DuckDB 批量幂等写入 K 线并同步 Parquet 缓存。"""
        clean_symbol = symbol.strip().upper()
        if not bars:
            return 0
        # 按时间去重避免同一批次主键重复触发 DuckDB MERGE/ON CONFLICT 错误
        dedup: dict[int, BarRecord] = {int(b.time): b for b in bars}
        ordered = [dedup[t] for t in sorted(dedup)]
        stage_table = pa.table(
            {
                'symbol': pa.array([clean_symbol] * len(ordered), type=pa.string()),
                'interval': pa.array([interval] * len(ordered), type=pa.string()),
                'time': pa.array([int(b.time) for b in ordered], type=pa.int64()),
                'open': pa.array([float(b.open) for b in ordered], type=pa.float64()),
                'high': pa.array([float(b.high) for b in ordered], type=pa.float64()),
                'low': pa.array([float(b.low) for b in ordered], type=pa.float64()),
                'close': pa.array([float(b.close) for b in ordered], type=pa.float64()),
                'volume': pa.array([int(b.volume) for b in ordered], type=pa.int64()),
                'is_rth': pa.array([bool(b.is_rth) for b in ordered], type=pa.bool_()),
                'source': pa.array([source] * len(ordered), type=pa.string()),
            }
        )
        with self._connect() as con:
            con.register('_stage_bars', stage_table)
            con.execute(
                """
                INSERT INTO bars (symbol, interval, time, open, high, low, close, volume, is_rth, source)
                SELECT symbol, interval, time, open, high, low, close, volume, is_rth, source FROM _stage_bars
                ON CONFLICT (symbol, interval, time) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume,
                    is_rth = excluded.is_rth,
                    source = excluded.source
                """
            )
            con.unregister('_stage_bars')
            stats = con.execute(
                "SELECT COUNT(*), MIN(time), MAX(time) FROM bars WHERE symbol = ? AND interval = ?",
                [clean_symbol, interval],
            ).fetchone()
            bar_count = int(stats[0]) if stats else 0
            min_time = int(stats[1]) if stats and stats[1] is not None else None
            max_time = int(stats[2]) if stats and stats[2] is not None else None
            con.execute(
                """
                INSERT INTO sync_log (symbol, interval, source, bar_count, min_time, max_time, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol, interval) DO UPDATE SET
                    source = excluded.source,
                    bar_count = excluded.bar_count,
                    min_time = excluded.min_time,
                    max_time = excluded.max_time,
                    updated_at = excluded.updated_at
                """,
                [clean_symbol, interval, source, bar_count, min_time, max_time, datetime.now(UTC).isoformat()],
            )
            if write_parquet:
                arrow_full = con.execute(
                    """
                    SELECT time, open, high, low, close, volume, is_rth, source
                    FROM bars
                    WHERE symbol = ? AND interval = ?
                    ORDER BY time ASC
                    """,
                    [clean_symbol, interval],
                ).to_arrow_table()
                if arrow_full.num_rows > 0:
                    pq_path = self.parquet_dir / f'{safe_symbol_filename(clean_symbol)}_{interval}.parquet'
                    pq.write_table(arrow_full, pq_path, compression='snappy')
        return len(ordered)

    def query_bars(
        self,
        symbol: str,
        interval: Interval,
        *,
        start_ts: int | None = None,
        end_ts: int | None = None,
        rth_only: bool = True,
        limit: int | None = None,
    ) -> list[BarRecord]:
        """按时间区间与 RTH 过滤查询 K 线序列（按时间升序返回）。"""
        clean_symbol = symbol.strip().upper()
        clauses = ['symbol = ?', 'interval = ?']
        params: list[Any] = [clean_symbol, interval]
        if rth_only and interval != '1d':
            clauses.append('is_rth = TRUE')
        if start_ts is not None:
            clauses.append('time >= ?')
            params.append(int(start_ts))
        if end_ts is not None:
            clauses.append('time <= ?')
            params.append(int(end_ts))

        where_sql = ' AND '.join(clauses)
        if limit is not None and limit > 0:
            sql = (
                f"SELECT time, open, high, low, close, volume, is_rth FROM ("
                f"SELECT time, open, high, low, close, volume, is_rth FROM bars "
                f"WHERE {where_sql} ORDER BY time DESC LIMIT ?"
                f") sub ORDER BY time ASC"
            )
            params.append(int(limit))
        else:
            sql = f"SELECT time, open, high, low, close, volume, is_rth FROM bars WHERE {where_sql} ORDER BY time ASC"

        with self._connect(read_only=True) as con:
            rows = con.execute(sql, params).fetchall()

        return [
            BarRecord(
                time=int(r[0]),
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                volume=int(r[5]),
                is_rth=bool(r[6]),
            )
            for r in rows
        ]

    def time_bounds(self, symbol: str, interval: Interval) -> tuple[int | None, int | None]:
        """用一次查询获取已有 K 线的起止时间。"""
        with self._connect(read_only=True) as con:
            row = con.execute(
                'SELECT MIN(time), MAX(time) FROM bars WHERE symbol = ? AND interval = ?',
                [symbol.strip().upper(), interval],
            ).fetchone()
        if row is None or row[0] is None:
            return None, None
        return int(row[0]), int(row[1])

    def latest_time(self, symbol: str, interval: Interval) -> int | None:
        return self.time_bounds(symbol, interval)[1]

    def coverage_summary(self) -> list[dict[str, Any]]:
        """返回数仓各标的与周期的覆盖统计摘要。"""
        with self._connect(read_only=True) as con:
            rows = con.execute(
                """
                SELECT symbol, interval, source, bar_count, min_time, max_time, updated_at
                FROM sync_log
                ORDER BY symbol ASC, interval ASC
                """
            ).fetchall()
        return [
            {
                'symbol': r[0],
                'interval': r[1],
                'source': r[2],
                'bar_count': int(r[3]),
                'min_date': datetime.fromtimestamp(int(r[4]), UTC).strftime('%Y-%m-%d') if r[4] else None,
                'max_date': datetime.fromtimestamp(int(r[5]), UTC).strftime('%Y-%m-%d') if r[5] else None,
                'updated_at': r[6],
            }
            for r in rows
        ]

    async def sync_universe(
        self,
        symbols: Sequence[str] | None = None,
        intervals: Sequence[Interval] = ('1d', '1h', '15m', '5m'),
        *,
        lookback_days: dict[Interval, int] | None = None,
        settings_path: Path | None = None,
        backfill: bool = False,
    ) -> dict[str, Any]:
        """同步近期数据，并在指定时回补早于本地覆盖范围的历史。"""
        targets = list(dict.fromkeys(s.strip().upper() for s in (symbols or ALL_TRACKED_SYMBOLS) if s.strip()))
        days_map: dict[Interval, int] = lookback_days or {
            '1d': 1095,
            '1h': 540,
            '15m': 365,
            '5m': 180,
            '1m': 30,
        }
        cfg = load_runtime_settings(settings_path)
        now_dt = datetime.now(UTC)
        sem = asyncio.Semaphore(2)
        synced_items: list[dict[str, Any]] = []

        async with httpx.AsyncClient(
            proxy=cfg['proxy_url'] or None,
            timeout=20.0,
            headers=HEADERS,
            trust_env=False,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=12),
        ) as shared_http:
            alpaca = AlpacaHistoricalProvider(cfg['alpaca_api_key'], cfg['alpaca_api_secret'], cfg['proxy_url'], client=shared_http)
            yahoo = YahooHistoricalProvider(cfg['proxy_url'], client=shared_http)

            write_lock = asyncio.Lock()

            async def fetch_one(sym: str, iv: Interval) -> None:
                async with sem:
                    # DuckDB 连接配置必须一致，统一串行访问，与异步行情请求分离。
                    async with write_lock:
                        first_ts, last_ts = await asyncio.to_thread(self.time_bounds, sym, iv)
                    default_start = now_dt - timedelta(days=days_map.get(iv, 180))
                    windows: list[tuple[datetime, datetime]] = []
                    if backfill and first_ts is not None:
                        first_dt = datetime.fromtimestamp(first_ts, UTC)
                        if first_dt > default_start + timedelta(days=14):
                            windows.append((default_start, min(first_dt + timedelta(days=1), now_dt)))
                    recent_start = default_start if last_ts is None else max(
                        default_start, datetime.fromtimestamp(last_ts, UTC) - timedelta(days=3),
                    )
                    windows.append((recent_start, now_dt))

                    written = 0
                    sources: list[str] = []
                    for start_dt, end_dt in windows:
                        bars, src = await fetch_best_history(
                            sym, iv, start_dt, end_dt,
                            alpaca=alpaca, yahoo=yahoo, include_prepost=True,
                        )
                        if bars:
                            # 每批完成就落盘，保留此前已同步的结果，不让全部标的同时堆在内存里。
                            async with write_lock:
                                written += await asyncio.to_thread(self.upsert_bars, sym, iv, bars, source=src)
                            sources.append(src)
                        del bars
                    source = '+'.join(dict.fromkeys(sources)) or 'none'
                    synced_items.append({'symbol': sym, 'interval': iv, 'source': source, 'bars': written})
                    if backfill:
                        print(f'{sym:6s} {iv:3s} {source:12s} 写入 {written:,} 根', flush=True)

            async def safe_fetch_one(sym: str, iv: Interval) -> None:
                try:
                    await fetch_one(sym, iv)
                except (duckdb.IOException, OSError, httpx.HTTPError, ValueError) as exc:
                    logger.warning('同步 %s %s 未完成：%s', sym, iv, exc)
                    synced_items.append({'symbol': sym, 'interval': iv, 'source': 'error', 'bars': 0})

            await asyncio.gather(*(safe_fetch_one(sym, iv) for sym in targets for iv in intervals))

        total_bars = sum(item['bars'] for item in synced_items)

        return {
            'symbols_count': len(targets),
            'intervals': list(intervals),
            'total_bars_upserted': total_bars,
            'items': synced_items,
        }
