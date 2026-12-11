"""分窗抓取 Finnhub，防止静默截断。"""

import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from typing import Any

from .config import END_DATE, START_DATE, JsonClient, published_et, required_env
from .db import connect

FINNHUB_URL = "https://finnhub.io/api/v1/company-news"
NEWS_SQL = "INSERT OR REPLACE INTO raw_news VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
NewsRow = tuple[str, str, str, str, int, str, str, str, str, str]
ONE_DAY = timedelta(days=1)


def dedup_hash(headline: str) -> str:
    return sha256(" ".join(re.findall(r"\w+", headline.casefold())).encode()).hexdigest()


def fetch_window(client: JsonClient, token: str, start: date, end: date) -> list[dict[str, Any]]:
    payload = client.get(
        FINNHUB_URL, headers={"X-Finnhub-Token": token},
        params={"symbol": "NVDA", "from": start.isoformat(), "to": end.isoformat()},
    )
    if not isinstance(payload, list):
        raise ValueError("Finnhub 响应不是新闻数组")
    if len(payload) >= 220 and start < end:
        # 大窗口可能被截断，不能和拆分结果一起计数，否则会重复放大声量。
        return [item for offset in range((end - start).days + 1)
                for item in fetch_window(client, token, start + timedelta(days=offset), start + timedelta(days=offset))]
    if len(payload) >= 220:
        print(f"WARNING: {start} single-day window returned {len(payload)} records; provider may truncate", flush=True)
    return payload


def to_row(item: dict[str, Any]) -> NewsRow | None:
    timestamp = int(item["datetime"])
    et = published_et(timestamp)
    headline = str(item.get("headline") or "").strip()
    if not headline or not START_DATE.isoformat() <= et[:10] <= END_DATE.isoformat():
        return None
    url = str(item.get("url") or "")
    key = item.get("id") or sha256(f"{timestamp}:{url}:{headline}".encode()).hexdigest()
    return (f"finnhub:{key}", "L2_FINNHUB", "finnhub", str(item.get("source") or "Finnhub"),
            timestamp, et, headline, str(item.get("summary") or ""), url, dedup_hash(headline))


def main() -> None:
    # 按美东日期过滤；额外请求末日后一个供应商日期，防止漏掉美东盘后跨 UTC 日的数据。
    cutoff = min(END_DATE + ONE_DAY, datetime.now(timezone.utc).date())
    client = JsonClient(min_interval=1.1)
    token = required_env("FINNHUB_API_KEY")
    start = START_DATE
    rows: dict[str, NewsRow] = {}
    while start <= cutoff:
        end = min(start + timedelta(days=2), cutoff)
        window_rows = [row for item in fetch_window(client, token, start, end) if (row := to_row(item)) is not None]
        rows.update((row[0], row) for row in window_rows)
        print(f"Finnhub {start}..{end}: {len(window_rows)}", flush=True)
        start = end + ONE_DAY
    if not rows:
        raise RuntimeError("Finnhub 未返回区间内的新闻")
    # 只在全年请求完全结束后落库，防止网络中断让部分新闻被误当全年样本。
    with connect() as conn:
        conn.executemany(NEWS_SQL, rows.values())
    print(f"Finnhub unique news: {len(rows)}")


if __name__ == "__main__":
    main()
