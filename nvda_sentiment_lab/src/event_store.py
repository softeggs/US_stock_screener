"""独立事件库：证据、观测、关联和可追溯的历史评分。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / 'data' / 'tech_event_research.db'
ARTICLE_BY_URL_SQL = "SELECT id FROM articles WHERE canonical_url=? AND canonical_url<>''"
SCHEMA = '''
CREATE TABLE IF NOT EXISTS articles(id TEXT PRIMARY KEY,title TEXT NOT NULL,summary TEXT,canonical_url TEXT,content_hash TEXT,body_status TEXT NOT NULL DEFAULT 'unavailable');
CREATE UNIQUE INDEX IF NOT EXISTS articles_url ON articles(canonical_url) WHERE canonical_url IS NOT NULL AND canonical_url <> '';
CREATE TABLE IF NOT EXISTS collection_runs(id INTEGER PRIMARY KEY,source TEXT NOT NULL,symbol TEXT,start_date TEXT,end_date TEXT,mode TEXT,status TEXT,count INTEGER,error TEXT,truncation TEXT,started_at_utc TEXT);
CREATE TABLE IF NOT EXISTS source_observations(id INTEGER PRIMARY KEY,article_id TEXT NOT NULL REFERENCES articles(id),source TEXT NOT NULL,upstream_id TEXT NOT NULL,published_at_utc TEXT,published_at_raw TEXT,published_date TEXT,time_precision TEXT NOT NULL,first_seen_at_utc TEXT,mode TEXT,run_id INTEGER REFERENCES collection_runs(id),UNIQUE(source,upstream_id));
CREATE TABLE IF NOT EXISTS observation_runs(observation_id INTEGER NOT NULL REFERENCES source_observations(id),run_id INTEGER NOT NULL REFERENCES collection_runs(id),PRIMARY KEY(observation_id,run_id));
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,title TEXT,legacy_id TEXT);
CREATE TABLE IF NOT EXISTS event_articles(event_id TEXT REFERENCES events(id),article_id TEXT REFERENCES articles(id),PRIMARY KEY(event_id,article_id));
CREATE TABLE IF NOT EXISTS event_topics(event_id TEXT REFERENCES events(id),topic TEXT,PRIMARY KEY(event_id,topic));
CREATE TABLE IF NOT EXISTS event_symbols(event_id TEXT REFERENCES events(id),symbol TEXT NOT NULL,relation TEXT NOT NULL CHECK(relation IN ('DIRECT','INDIRECT','UNCERTAIN')),reason TEXT NOT NULL,evidence_article_id TEXT NOT NULL REFERENCES articles(id),linked_at_utc TEXT,PRIMARY KEY(event_id,symbol),FOREIGN KEY(event_id,evidence_article_id) REFERENCES event_articles(event_id,article_id));
CREATE TABLE IF NOT EXISTS impact_scores(event_id TEXT,symbol TEXT,model_id TEXT,legacy_model_slot TEXT,prompt_version TEXT,scored_at_utc TEXT,sentiment REAL,novelty REAL,category TEXT,impact_horizon TEXT,rationale TEXT,is_retrospective INTEGER CHECK(is_retrospective IN (0,1) OR is_retrospective IS NULL),legacy_scored_at_raw TEXT,FOREIGN KEY(event_id,symbol) REFERENCES event_symbols(event_id,symbol));
CREATE UNIQUE INDEX IF NOT EXISTS score_identity ON impact_scores(event_id,symbol,COALESCE(model_id,''),COALESCE(legacy_model_slot,''),COALESCE(prompt_version,''));
'''


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


APPLICATION_ID = 0x45565253
SCHEMA_VERSION = 2


def _schema_objects(c: sqlite3.Connection) -> list[tuple]:
    return [tuple(row) for row in c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")]


def _expected_schema() -> list[tuple]:
    with sqlite3.connect(':memory:') as template:
        template.executescript(SCHEMA)
        return _schema_objects(template)


@contextmanager
def connect(path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    try:
        objects = _schema_objects(c)
        app_id = c.execute('PRAGMA application_id').fetchone()[0]
        version = c.execute('PRAGMA user_version').fetchone()[0]
        # 只初始化真正的空库；已存在的未标识原型库不能推断身份或自动迁移。
        if not objects and app_id == 0 and version == 0:
            c.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + f'\nPRAGMA application_id={APPLICATION_ID}; PRAGMA user_version={SCHEMA_VERSION}; COMMIT;')
        elif app_id != APPLICATION_ID or version != SCHEMA_VERSION or objects != _expected_schema():
            raise ValueError('数据库身份、版本或完整结构不匹配；拒绝修改')
        c.execute('PRAGMA foreign_keys=ON')
        with c:
            yield c
    finally:
        c.close()


def add_observation(c: sqlite3.Connection, *, source: str, upstream_id: str, title: str, url: str = '', summary: str = '', published_at_utc: str | None = None, published_at_raw: str | None = None, published_date: str | None = None, time_precision: str = 'unknown', first_seen_at_utc: str | None = None, mode: str | None = None, run_id: int | None = None) -> str:
    if time_precision not in ('second', 'day', 'unknown') or (time_precision != 'second' and published_at_utc):
        raise ValueError('发布时间精度不一致')
    existing = c.execute('SELECT id,article_id FROM source_observations WHERE source=? AND upstream_id=?', (source, upstream_id)).fetchone()
    if existing:
        if run_id is not None:
            c.execute('INSERT OR IGNORE INTO observation_runs VALUES (?,?)', (existing[0],run_id))
        return str(existing[1])
    found = c.execute(ARTICLE_BY_URL_SQL, (url,)).fetchone() if url else None
    article_id = str(found[0]) if found else hashlib.sha256((url or f'{source}:{upstream_id}').encode()).hexdigest()
    digest = hashlib.sha256((title + '\n' + summary).encode()).hexdigest()
    c.execute('INSERT OR IGNORE INTO articles(id,title,summary,canonical_url,content_hash) VALUES (?,?,?,?,?)', (article_id, title, summary, url or None, digest))
    obs_id = c.execute('INSERT INTO source_observations(article_id,source,upstream_id,published_at_utc,published_at_raw,published_date,time_precision,first_seen_at_utc,mode,run_id) VALUES (?,?,?,?,?,?,?,?,?,?)', (article_id, source, upstream_id, published_at_utc, published_at_raw, published_date, time_precision, first_seen_at_utc, mode, run_id)).lastrowid
    if run_id is not None:
        c.execute('INSERT INTO observation_runs VALUES (?,?)', (obs_id,run_id))
    return article_id


def link_event(c: sqlite3.Connection, event_id: str, article_id: str, symbol: str, relation: str, reason: str, *, linked_at_utc: str | None = None) -> None:
    if not symbol.strip() or not reason.strip():
        raise ValueError('股票和理由不能为空')
    c.execute('INSERT OR IGNORE INTO events(id,title) SELECT ?,title FROM articles WHERE id=?', (event_id, article_id))
    c.execute('INSERT OR IGNORE INTO event_articles VALUES (?,?)', (event_id, article_id))
    c.execute('INSERT OR IGNORE INTO event_symbols VALUES (?,?,?,?,?,?)', (event_id, symbol.upper(), relation, reason, article_id, linked_at_utc or utcnow()))


def import_legacy(source: Path, destination: Path = DB_PATH) -> dict[str, int]:
    source, destination = Path(source), Path(destination)
    if not source.is_file() or source.resolve() == destination.resolve():
        raise ValueError('旧库不存在或与新库相同')
    old = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)
    old.row_factory = sqlite3.Row
    counts = {'articles': 0, 'events': 0, 'scores': 0}
    try:
        with connect(destination) as c:
            mapping: dict[str, str] = {}
            for r in old.execute("SELECT * FROM raw_news WHERE symbol='NVDA'"):
                ts = datetime.fromtimestamp(r['published_ts_utc'], timezone.utc).isoformat() if r['published_ts_utc'] is not None else None
                mapping[r['id']] = add_observation(c, source='legacy:' + str(r['provider']), upstream_id=str(r['id']), title=r['headline'] or '', summary=r['summary'] or '', url=r['url'] or '', published_at_utc=ts, published_date=ts[:10] if ts else None, time_precision='second' if ts else 'unknown', mode='legacy')
                counts['articles'] += 1
            for r in old.execute("SELECT * FROM event_clusters WHERE symbol='NVDA'"):
                members = json.loads(r['member_ids_json'] or '[]')
                valid = [mapping[x] for x in members if x in mapping]
                if not valid:
                    continue
                eid = 'legacy:' + r['cluster_id']
                link_event(c, eid, valid[0], 'NVDA', 'UNCERTAIN', '旧库股票归属；影响关系待复核')
                c.execute('UPDATE events SET legacy_id=? WHERE id=?', (r['cluster_id'], eid))
                c.executemany('INSERT OR IGNORE INTO event_articles VALUES (?,?)', ((eid, x) for x in valid))
                counts['events'] += 1
            for r in old.execute("SELECT * FROM llm_scores WHERE symbol='NVDA'"):
                eid = 'legacy:' + r['cluster_id']
                if not c.execute('SELECT 1 FROM event_symbols WHERE event_id=? AND symbol=?', (eid, 'NVDA')).fetchone():
                    continue
                raw = r['scored_at']
                stamp = None
                if raw:
                    try:
                        parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                        if parsed.utcoffset() is not None:
                            stamp = parsed.astimezone(timezone.utc).isoformat()
                    except (ValueError, TypeError):
                        pass
                # 无时区或不可解析的历史时间保留原文，不推断 UTC 或前瞻可用性。
                c.execute('INSERT OR IGNORE INTO impact_scores VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (eid,'NVDA',None,r['model_name'],None,stamp,r['sentiment'],r['novelty'],r['category'],r['impact_horizon'],r['rationale'],r['is_retrospective'],raw))
                counts['scores'] += 1
    finally:
        old.close()
    return counts
