"""SQLite 数据契约。"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    symbol TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
    adj_close REAL, volume INTEGER, PRIMARY KEY(symbol, trade_date)
);
CREATE TABLE IF NOT EXISTS raw_news (
    id TEXT PRIMARY KEY, source_tier TEXT, provider TEXT, source_name TEXT,
    published_ts_utc INTEGER, published_et TEXT, headline TEXT, summary TEXT,
    url TEXT, dedup_hash TEXT
);
CREATE TABLE IF NOT EXISTS event_clusters (
    cluster_id TEXT PRIMARY KEY, trade_session_date TEXT, session_bucket TEXT,
    source_tier TEXT, published_ts_utc INTEGER, published_et TEXT, buzz_count INTEGER,
    representative_headline TEXT, representative_summary TEXT, source_list TEXT,
    member_ids_json TEXT
);
CREATE TABLE IF NOT EXISTS llm_scores (
    cluster_id TEXT, model_name TEXT, sentiment REAL, novelty REAL, impact_horizon TEXT,
    category TEXT, is_retrospective INTEGER, rationale TEXT, scored_at TEXT,
    PRIMARY KEY(cluster_id, model_name)
);
"""


@contextmanager
def connect(path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


if __name__ == "__main__":
    with connect():
        pass
