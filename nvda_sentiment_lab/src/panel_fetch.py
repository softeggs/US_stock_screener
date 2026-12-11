"""抓取面板日线、Finnhub 新闻和 SEC 精确接收时间。"""

import argparse
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from typing import Any

from .config import END_DATE, ET, START_DATE, JsonClient, published_et, required_env
from .fetch_news import FINNHUB_URL, ONE_DAY, NewsRow, dedup_hash
from .fetch_prices import PriceRow, fetch_symbol
from .fetch_sec import SEC_URL
from .panel_db import NEW_SYMBOLS, connect

CIKS = dict(zip(NEW_SYMBOLS, ("0000002488", "0001730168", "0001046179", "0001835632", "0001375365"), strict=True))
MAJOR_FORMS = frozenset({"8-K", "10-Q", "10-K", "6-K", "20-F"})
# 固定历史快照最后一个完整交易日；接口仍按研究区间请求至 12 月 7 日。
PANEL_PRICE_END = date(2026, 12, 4)
NEWS_SQL = "INSERT OR REPLACE INTO raw_news VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def in_range(timestamp: int, now: datetime) -> bool:
    return (
        START_DATE <= datetime.fromtimestamp(timestamp, ET).date() <= END_DATE
        and timestamp <= now.timestamp()
    )


def price_rows(client: JsonClient, symbol: str, now: datetime) -> list[PriceRow]:
    latest = min(PANEL_PRICE_END, now.date() - (ONE_DAY if now.time() < time(16) else timedelta()))
    rows = [row for row in fetch_symbol(client, symbol) if START_DATE <= date.fromisoformat(row[1]) <= latest]
    if not rows or len({row[1] for row in rows}) != len(rows):
        raise ValueError(f"{symbol}: 日线缺失或日期重复")
    return rows


def fetch_window(client: JsonClient, token: str, symbol: str, start: date, end: date,
                 caps: list[tuple[date, date, int]]) -> list[dict[str, Any]]:
    payload = client.get(FINNHUB_URL, headers={"X-Finnhub-Token": token},
                         params={"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()})
    if not isinstance(payload, list):
        raise ValueError(f"{symbol}: Finnhub 响应不是新闻数组")
    if len(payload) >= 250:
        caps.append((start, end, len(payload)))
    if len(payload) >= 220 and start < end:
        # 大窗回包可能截断，只保留子窗结果；保留原始触顶记录以便审计。
        step = 3 if (end - start).days >= 3 else 1
        rows: list[dict[str, Any]] = []
        for offset in range(0, (end - start).days + 1, step):
            day = start + timedelta(days=offset)
            rows.extend(fetch_window(client, token, symbol, day, min(day + timedelta(days=step - 1), end), caps))
        return rows
    if len(payload) >= 220:
        print(f"WARN {symbol} Finnhub {start} 单日返回 {len(payload)} 条，可能仍截断", flush=True)
    return payload


def news_row(item: dict[str, Any], now: datetime) -> NewsRow | None:
    ts = int(item["datetime"])
    headline = str(item.get("headline") or "").strip()
    if not headline or not in_range(ts, now):
        return None
    url = str(item.get("url") or "")
    key = item.get("id") or sha256(f"{ts}:{url}:{headline}".encode()).hexdigest()
    return (f"finnhub:{key}", "L2_FINNHUB", "finnhub", str(item.get("source") or "Finnhub"),
            ts, published_et(ts), headline, str(item.get("summary") or ""), url, dedup_hash(headline))


def fetch_news(client: JsonClient, token: str, symbol: str, now: datetime) -> dict[str, NewsRow]:
    # Finnhub 可能按 UTC 日期切片；多请求末日后的一个 UTC 日期，再按美东时间精确过滤。
    cutoff = min(END_DATE + ONE_DAY, now.astimezone(timezone.utc).date())
    caps: list[tuple[date, date, int]] = []
    rows: dict[str, NewsRow] = {}
    start = START_DATE
    while start <= cutoff:
        end = min(start + timedelta(days=6), cutoff)
        for item in fetch_window(client, token, symbol, start, end, caps):
            if (row := news_row(item, now)) is not None:
                rows[row[0]] = row
        if (start - START_DATE).days % 91 == 0 or end == cutoff:
            print(f"{symbol} Finnhub 进度至 {end}: 累计 {len(rows)}", flush=True)
        start = end + ONE_DAY
    if not rows:
        raise ValueError(f"{symbol}: Finnhub 未返回区间内的新闻")
    print(f"{symbol} Finnhub >=250 条窗口数={len(caps)}，其中单日={sum(a == b for a, b, _ in caps)}，"
          f"窗口详情={[(a.isoformat(), b.isoformat(), count) for a, b, count in caps]}", flush=True)
    return rows


def parse_filings(symbol: str, data: dict[str, list[str]], now: datetime) -> list[NewsRow]:
    forms = {"6-K", "20-F"} if symbol == "TSM" else {"8-K", "10-Q", "10-K", "4"}
    cik = int(CIKS[symbol])
    rows: list[NewsRow] = []
    for i, form in enumerate(data["form"]):
        if form not in forms:
            continue
        filing = data["filingDate"][i]
        accepted = data["acceptanceDateTime"][i]
        if not accepted:
            if START_DATE.isoformat() <= filing <= END_DATE.isoformat():
                raise ValueError(f"{symbol} SEC {form} {filing} 缺少精确接收时间")
            continue
        dt = datetime.fromisoformat(accepted)
        if dt.tzinfo is None:
            raise ValueError(f"{symbol}: SEC 接收时间缺少时区")
        ts = int(dt.timestamp())
        if not in_range(ts, now) or dt > now:
            continue
        accession = data["accessionNumber"][i]
        description = (data["primaryDocDescription"][i] or "").strip()
        document = data["primaryDocument"][i]
        headline = f"{symbol} SEC {'Form 4' if form == '4' else form}: {description or 'SEC filing'} ({accession})"
        summary = (f"form={form}; reportDate={data['reportDate'][i]}; filingDate={filing}; "
                   f"acceptanceDateTime={accepted}; primaryDocDescription={description}")
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
        rows.append((f"sec:{accession}", "L1_SEC", "sec", "SEC EDGAR", ts, published_et(ts),
                     headline, summary, url, dedup_hash(headline)))
    return rows


def fetch_sec(client: JsonClient, headers: dict[str, str], symbol: str, now: datetime) -> dict[str, NewsRow]:
    filings = client.get(f"{SEC_URL}CIK{CIKS[symbol]}.json", headers=headers)["filings"]
    rows = parse_filings(symbol, filings["recent"], now)
    for archive in filings.get("files", []):
        # 申报日期只用于查找归档分片，不能替代精确接收时间。
        if archive["filingTo"] >= (START_DATE - ONE_DAY).isoformat() and archive["filingFrom"] <= (END_DATE + ONE_DAY).isoformat():
            rows.extend(parse_filings(symbol, client.get(f"{SEC_URL}{archive['name']}", headers=headers), now))
    if not rows:
        raise ValueError(f"{symbol}: SEC 未返回区间内的申报")
    return {row[0]: row for row in rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append", choices=NEW_SYMBOLS, help="可重复指定；省略则抓取全部新股")
    args = parser.parse_args()
    now = datetime.now(ET)
    prices_client, news_client, sec_client = JsonClient(), JsonClient(min_interval=1.1), JsonClient(min_interval=0.2)
    token = required_env("FINNHUB_API_KEY")
    headers = {"User-Agent": required_env("SEC_USER_AGENT")}
    for symbol in dict.fromkeys(args.symbol or NEW_SYMBOLS):
        prices = price_rows(prices_client, symbol, now)
        filings = fetch_sec(sec_client, headers, symbol, now)
        news = fetch_news(news_client, token, symbol, now)
        # 单股的三个来源全部成功才提交，失败时保留此前已完整入库的股票。
        with connect() as conn:
            conn.executemany("INSERT OR REPLACE INTO prices VALUES (?, ?, ?, ?, ?, ?, ?, ?)", prices)
            conn.executemany(NEWS_SQL, ((symbol, *row) for row in (*filings.values(), *news.values())))
        print(f"{symbol} 日线={len(prices)} ({prices[0][1]}..{prices[-1][1]})，"
              f"Finnhub={len(news)}，SEC={len(filings)}", flush=True)


if __name__ == "__main__":
    main()
