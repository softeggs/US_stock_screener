"""抓取 Yahoo Finance 标的日线。"""

from datetime import datetime, time, timedelta, timezone
from typing import Any

from .config import END_DATE, ET, START_DATE, JsonClient, published_et
from .db import connect

SYMBOLS = ("NVDA", "SMH", "QQQ")
PriceRow = tuple[str, str, float, float, float, float, float, int]


def fetch_symbol(client: JsonClient, symbol: str) -> list[PriceRow]:
    start, end = (
        int(datetime.combine(day, time.min, ET).timestamp())
        for day in (START_DATE, END_DATE + timedelta(days=1))
    )
    data: Any = client.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
        params={"period1": start, "period2": end, "interval": "1d", "includeAdjustedClose": "true"},
    )
    result = data["chart"]["result"][0]
    indicators = result["indicators"]
    quotes = indicators["quote"][0]
    adjustment = indicators["adjclose"][0]["adjclose"]
    now = datetime.now(timezone.utc).astimezone(ET)
    rows: list[PriceRow] = []
    for i, timestamp in enumerate(result["timestamp"]):
        day = published_et(timestamp)[:10]
        # 当日未收盘的报价不能作为目标变量；保守地在常规收盘后才纳入。
        if day == now.date().isoformat() and now.time() < time(16):
            continue
        values = [quotes[key][i] for key in ("open", "high", "low", "close", "volume")]
        if any(value is None for value in values) or adjustment[i] is None:
            raise RuntimeError(f"{symbol} {day} 缺少完整日线数据")
        op, hi, lo, close, volume = values
        rows.append((symbol, day, float(op), float(hi), float(lo), float(close), float(adjustment[i]), int(volume)))
    if not rows:
        raise RuntimeError(f"{symbol} 未返回日线")
    return rows


def main() -> None:
    client = JsonClient()
    prices = {symbol: fetch_symbol(client, symbol) for symbol in SYMBOLS}
    with connect() as conn:
        for rows in prices.values():
            conn.executemany("INSERT OR REPLACE INTO prices VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    for symbol, rows in prices.items():
        print(f"{symbol}: {len(rows)} bars, {rows[0][1]} to {rows[-1][1]}")


if __name__ == "__main__":
    main()
