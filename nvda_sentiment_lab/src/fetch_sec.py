"""抓取 SEC EDGAR 申报，按市场首次可知的接收时间落库。"""

from datetime import datetime, timezone
from typing import Any

from .config import END_DATE, START_DATE, JsonClient, published_et, required_env
from .db import connect
from .fetch_news import NEWS_SQL, NewsRow, dedup_hash

SEC_URL = "https://data.sec.gov/submissions/"
FORMS = {"8-K", "10-Q", "10-K", "4"}
CIK = "1045810"


def parse_filings(data: dict[str, list[str]]) -> list[NewsRow]:
    rows: list[NewsRow] = []
    for index, form in enumerate(data["form"]):
        if form not in FORMS:
            continue
        filing_date = data["filingDate"][index]
        accepted = data["acceptanceDateTime"][index]
        if not accepted:
            if START_DATE.isoformat() <= filing_date <= END_DATE.isoformat():
                raise ValueError(f"SEC {form} {filing_date} 缺少精确接收时间，不能按零点推断")
            continue
        dt = datetime.fromisoformat(accepted)
        if dt.tzinfo is None:
            raise ValueError("SEC 接收时间缺少时区")
        ts = int(dt.astimezone(timezone.utc).timestamp())
        et = published_et(ts)
        if not START_DATE.isoformat() <= et[:10] <= END_DATE.isoformat():
            continue
        accession = data["accessionNumber"][index]
        description = (data["primaryDocDescription"][index] or "").strip()
        document = data["primaryDocument"][index]
        report_date = data["reportDate"][index]
        headline = f"NVDA SEC {'Form 4' if form == '4' else form}: {description or 'SEC filing'} ({accession})"
        summary = (f"form={form}; reportDate={report_date}; filingDate={filing_date}; "
                   f"acceptanceDateTime={accepted}; primaryDocDescription={description}")
        url = f"https://www.sec.gov/Archives/edgar/data/{CIK}/{accession.replace('-', '')}/{document}"
        rows.append((f"sec:{accession}", "L1_SEC", "sec", "SEC EDGAR", ts, et, headline, summary, url, dedup_hash(headline)))
    return rows


def main() -> None:
    client = JsonClient(min_interval=0.2)
    headers = {"User-Agent": required_env("SEC_USER_AGENT")}
    data: dict[str, Any] = client.get(f"{SEC_URL}CIK{CIK.zfill(10)}.json", headers=headers)
    filings = data["filings"]
    rows = parse_filings(filings["recent"])
    for archive in filings.get("files", []):
        if archive["filingTo"] >= START_DATE.isoformat() and archive["filingFrom"] <= END_DATE.isoformat():
            rows.extend(parse_filings(client.get(f"{SEC_URL}{archive['name']}", headers=headers)))
    with connect() as conn:
        conn.executemany(NEWS_SQL, rows)
    print(f"SEC filings: {len(rows)}")


if __name__ == "__main__":
    main()
