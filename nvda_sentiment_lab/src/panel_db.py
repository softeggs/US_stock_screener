"""独立面板 SQLite 契约与 NVDA 只读迁移。"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DATA_DIR, DB_PATH as NVDA_DB_PATH

DB_PATH = DATA_DIR / "panel_research.db"
SHARDS_DIR = DATA_DIR / "panel_shards"
SCORES_DIR = DATA_DIR / "panel_scores"
SYMBOLS = ("NVDA", "AMD", "AVGO", "TSM", "MRVL", "SMCI")
NEW_SYMBOLS = SYMBOLS[1:]
SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    symbol TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
    adj_close REAL, volume INTEGER, PRIMARY KEY(symbol, trade_date)
);
CREATE TABLE IF NOT EXISTS raw_news (
    symbol TEXT, id TEXT, source_tier TEXT, provider TEXT, source_name TEXT,
    published_ts_utc INTEGER, published_et TEXT, headline TEXT, summary TEXT,
    url TEXT, dedup_hash TEXT, PRIMARY KEY(symbol, id)
);
CREATE TABLE IF NOT EXISTS event_clusters (
    cluster_id TEXT PRIMARY KEY, symbol TEXT, trade_session_date TEXT, session_bucket TEXT,
    source_tier TEXT, published_ts_utc INTEGER, published_et TEXT, buzz_count INTEGER,
    representative_headline TEXT, representative_summary TEXT, source_list TEXT,
    member_ids_json TEXT
);
CREATE TABLE IF NOT EXISTS llm_scores (
    cluster_id TEXT, symbol TEXT, model_name TEXT, sentiment REAL, novelty REAL,
    impact_horizon TEXT, category TEXT, is_retrospective INTEGER, rationale TEXT,
    scored_at TEXT, PRIMARY KEY(cluster_id, model_name)
);
CREATE INDEX IF NOT EXISTS panel_news_time ON raw_news(symbol, published_ts_utc);
CREATE INDEX IF NOT EXISTS panel_clusters_session ON event_clusters(symbol, trade_session_date);
"""


@contextmanager
def connect(path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


def migrate(source: Path = NVDA_DB_PATH, destination: Path = DB_PATH) -> dict[str, int]:
    # SQLite URI 明确只读，避免因路径错误造出空的单股库，也避免触碰源数据。
    if not source.is_file() or source.resolve() == destination.resolve():
        raise ValueError("单股数据库不存在或与面板数据库是同一文件")
    with connect(destination) as conn:
        conn.execute("ATTACH DATABASE ? AS legacy", (source.resolve().as_uri() + "?mode=ro",))
        projections = {
            "prices": "SELECT * FROM legacy.prices WHERE symbol IN ('NVDA','SMH','QQQ')",
            "raw_news": "SELECT 'NVDA', id, source_tier, provider, source_name, published_ts_utc, "
                        "published_et, headline, summary, url, dedup_hash FROM legacy.raw_news",
            "event_clusters": "SELECT cluster_id, 'NVDA', trade_session_date, session_bucket, source_tier, "
                              "published_ts_utc, published_et, buzz_count, representative_headline, "
                              "representative_summary, source_list, member_ids_json FROM legacy.event_clusters",
            "llm_scores": "SELECT cluster_id, 'NVDA', model_name, sentiment, novelty, impact_horizon, "
                          "category, is_retrospective, rationale, scored_at FROM legacy.llm_scores",
        }
        counts: dict[str, int] = {}
        for table, query in projections.items():
            counts[table] = conn.execute(f"SELECT count(*) FROM ({query})").fetchone()[0]
            conn.execute(f"INSERT OR REPLACE INTO {table} {query}")
            if conn.execute(f"{query} EXCEPT SELECT * FROM main.{table} LIMIT 1").fetchone():
                raise ValueError(f"{table} 迁移内容与源库不一致")
    return counts


def main() -> None:
    print("NVDA 迁移:", migrate(), flush=True)


if __name__ == "__main__":
    main()
