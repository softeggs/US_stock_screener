"""获准来源的采集辅助函数，不伪装浏览器。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable


def fetch_windows(fetch: Callable[[date, date], list[dict[str, Any]]], start: date, end: date, caps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if start > end:
        raise ValueError('起始日期晚于结束日期')
    rows: list[dict[str, Any]] = []
    cursor = start
    while cursor <= end:
        last = min(cursor + timedelta(days=6), end)
        rows.extend(_window(fetch, cursor, last, caps))
        cursor = last + timedelta(days=1)
    return rows


def _window(fetch: Callable[[date, date], list[dict[str, Any]]], start: date, end: date, caps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = fetch(start, end)
    if not isinstance(data, list):
        raise ValueError('响应不是数组')
    if len(data) >= 220:
        caps.append({'start': start.isoformat(), 'end': end.isoformat(), 'count': len(data), 'possibly_truncated': len(data) >= 250 or start == end})
        if start < end:
            step = 3 if (end - start).days >= 3 else 1
            out: list[dict[str, Any]] = []
            cursor = start
            while cursor <= end:
                last = min(cursor + timedelta(days=step - 1), end)
                out.extend(_window(fetch, cursor, last, caps))
                cursor = last + timedelta(days=1)
            return out
    return data


def collect_federal_register(c: Any, start: date, end: date, mode: str, fetch: Callable[[int], dict[str, Any]]) -> int:
    from .event_store import add_observation, utcnow
    if start > end or mode not in ('backfill', 'prospective'):
        raise ValueError('日期或采集模式无效')
    run = c.execute('INSERT INTO collection_runs(source,start_date,end_date,mode,status,started_at_utc) VALUES (?,?,?,?,?,?)', ('federal_register', start.isoformat(), end.isoformat(), mode, 'running', utcnow())).lastrowid
    c.commit()
    count = 0
    try:
        page = 1
        while True:
            payload = fetch(page)
            rows = payload['results']
            pages = int(payload['total_pages'])
            if not isinstance(rows, list) or pages < 0:
                raise ValueError('联邦公报响应结构无效')
            for item in rows:
                day = date.fromisoformat(item['publication_date'])
                if not start <= day <= end:
                    continue
                add_observation(c, source='federal_register', upstream_id=item['document_number'], title=item['title'], summary=item.get('abstract') or '', url=item.get('html_url') or '', published_date=day.isoformat(), time_precision='day', first_seen_at_utc=utcnow(), mode=mode, run_id=run)
                count += 1
            c.commit()
            if page >= pages:
                break
            page += 1
        c.execute('UPDATE collection_runs SET status=?,count=? WHERE id=?', ('success', count, run))
        c.commit()
        return count
    except Exception as exc:
        retained = c.execute('SELECT count(*) FROM observation_runs WHERE run_id=?', (run,)).fetchone()[0]
        c.execute('UPDATE collection_runs SET status=?,count=?,error=? WHERE id=?', ('partial' if retained else 'failed', retained, f'{type(exc).__name__}: {exc}'[:500], run))
        c.commit()
        raise


def collect_sec(c: Any, symbol: str, cik: str, start: date, end: date, mode: str, fetch: Callable[..., dict[str, Any]]) -> int:
    from datetime import datetime, timezone
    from .event_store import add_observation, utcnow
    if not cik.isdecimal() or not symbol.strip() or start > end or mode not in ('backfill', 'prospective'):
        raise ValueError('SEC 参数无效')
    run = c.execute('INSERT INTO collection_runs(source,symbol,start_date,end_date,mode,status,started_at_utc) VALUES (?,?,?,?,?,?,?)', ('sec',symbol.upper(),start.isoformat(),end.isoformat(),mode,'running',utcnow())).lastrowid
    c.commit()
    count = 0
    try:
        submissions = fetch()['filings']
        blocks = [submissions['recent']]
        for archive in submissions.get('files', []):
            if archive['filingTo'] >= start.isoformat() and archive['filingFrom'] <= end.isoformat():
                blocks.append(fetch(archive['name']))
        for data in blocks:
            for i, accession in enumerate(data['accessionNumber']):
                day = date.fromisoformat(data['filingDate'][i])
                if not start <= day <= end:
                    continue
                raw = data['acceptanceDateTime'][i]
                stamp = None
                if raw:
                    dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                    if dt.utcoffset() is not None:
                        stamp = dt.astimezone(timezone.utc).isoformat()
                form = data['form'][i]
                document = data['primaryDocument'][i]
                url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"
                add_observation(c, source='sec', upstream_id=accession, title=f'{symbol.upper()} SEC {form} ({accession})', url=url, published_at_utc=stamp, published_at_raw=raw or None, published_date=stamp[:10] if stamp else day.isoformat(), time_precision='second' if stamp else 'day', first_seen_at_utc=utcnow(), mode=mode, run_id=run)
                count += 1
        c.execute('UPDATE collection_runs SET status=?,count=? WHERE id=?', ('success',count,run))
        c.commit()
        return count
    except Exception as exc:
        retained = c.execute('SELECT count(*) FROM observation_runs WHERE run_id=?', (run,)).fetchone()[0]
        c.execute('UPDATE collection_runs SET status=?,count=?,error=? WHERE id=?', ('partial' if retained else 'failed',retained,f'{type(exc).__name__}: {exc}'[:500],run))
        c.commit()
        raise


def collect_finnhub(c: Any, symbol: str, start: date, end: date, mode: str, fetch: Callable[[date, date], list[dict[str, Any]]]) -> int:
    import json
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from .event_store import add_observation, utcnow
    if not symbol.strip() or start > end or mode not in ('backfill', 'prospective'):
        raise ValueError('新闻采集参数无效')
    cursor = start
    total = 0
    while cursor <= end:
        last = min(cursor + timedelta(days=6), end)
        run = c.execute('INSERT INTO collection_runs(source,symbol,start_date,end_date,mode,status,started_at_utc) VALUES (?,?,?,?,?,?,?)', ('finnhub',symbol.upper(),cursor.isoformat(),last.isoformat(),mode,'running',utcnow())).lastrowid
        c.commit()
        caps: list[dict[str, Any]] = []
        try:
            # 扩展末日 UTC 切片，再根据美东日期过滤。
            rows = fetch_windows(fetch, cursor, last + timedelta(days=1), caps)
            count = 0
            for item in rows:
                stamp = datetime.fromtimestamp(int(item['datetime']), timezone.utc)
                day = stamp.astimezone(ZoneInfo('America/New_York')).date()
                if not cursor <= day <= last or not item.get('headline'):
                    continue
                key = str(item.get('id') or item.get('url') or '')
                if not key:
                    continue
                add_observation(c, source='finnhub', upstream_id=key, title=item['headline'], summary=item.get('summary') or '', url=item.get('url') or '', published_at_utc=stamp.isoformat(), published_date=stamp.date().isoformat(), time_precision='second', first_seen_at_utc=utcnow(), mode=mode, run_id=run)
                count += 1
            c.execute('UPDATE collection_runs SET status=?,count=?,truncation=? WHERE id=?', ('success',count,json.dumps(caps),run))
            c.commit()
            total += count
        except Exception as exc:
            retained = c.execute('SELECT count(*) FROM observation_runs WHERE run_id=?', (run,)).fetchone()[0]
            c.execute('UPDATE collection_runs SET status=?,count=?,error=?,truncation=? WHERE id=?', ('partial' if retained else 'failed',retained,f'{type(exc).__name__}: {exc}'[:500],json.dumps(caps),run))
            c.commit()
            raise
        cursor = last + timedelta(days=1)
    return total


def import_manual(c: Any, rows: list[dict[str, Any]]) -> int:
    from datetime import datetime, timezone
    from urllib.parse import urlparse
    from .event_store import add_observation
    prepared = []
    for item in rows:
        row = dict(item)
        for field in ('source','upstream_id','title','url'):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f'{field} 必须为非空字符串')
        url = urlparse(row['url'])
        if url.scheme not in ('http','https') or not url.netloc:
            raise ValueError('证据 URL 无效')
        precision = row.get('time_precision', 'unknown')
        if precision not in ('unknown','day','second'):
            raise ValueError('发布时间精度无效')
        if row.get('published_date'):
            date.fromisoformat(row['published_date'])
        if precision == 'day' and not row.get('published_date'):
            raise ValueError('日精度必须提供日期')
        if precision == 'unknown' and (row.get('published_date') or row.get('published_at_utc')):
            raise ValueError('未知精度不得提供发布时间')
        if precision == 'day' and row.get('published_at_utc'):
            raise ValueError('日精度不得提供精确时刻')
        if precision == 'second':
            stamp = row.get('published_at_utc')
            if not stamp:
                raise ValueError('秒精度必须提供带时区时间')
            parsed = datetime.fromisoformat(stamp.replace('Z','+00:00'))
            if parsed.utcoffset() is None:
                raise ValueError('秒精度必须提供带时区时间')
            utc = parsed.astimezone(timezone.utc)
            if row.get('published_date') and row['published_date'] != utc.date().isoformat():
                raise ValueError('发布时间日期必须与 UTC 日期一致')
            row['published_at_utc'] = utc.isoformat()
            row['published_date'] = utc.date().isoformat()
        if row.get('first_seen_at_utc'):
            first = datetime.fromisoformat(row['first_seen_at_utc'].replace('Z','+00:00'))
            if first.utcoffset() is None:
                raise ValueError('首次观测时间必须带时区')
            row['first_seen_at_utc'] = first.astimezone(timezone.utc).isoformat()
        prepared.append(row)
    c.execute('SAVEPOINT manual_batch')
    try:
        for row in prepared:
            add_observation(c, source=row['source'], upstream_id=row['upstream_id'], title=row['title'], url=row['url'], summary=row.get('summary',''), published_at_utc=row.get('published_at_utc'), published_date=row.get('published_date'), time_precision=row.get('time_precision','unknown'), first_seen_at_utc=row.get('first_seen_at_utc'), mode='manual')
        c.execute('RELEASE manual_batch')
    except Exception:
        c.execute('ROLLBACK TO manual_batch')
        c.execute('RELEASE manual_batch')
        raise
    return len(rows)
