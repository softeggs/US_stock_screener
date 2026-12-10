import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .schemas import (
    AlertCreate, AlertEvent, AlertItem, PositionItem, PositionUpsert, QuoteData,
    TradePlanCreate, TradePlanItem, WatchlistItem,
)

DEFAULT_SYMBOLS = ('AAPL', 'NVDA', 'MSFT', 'TSLA', 'QQQ', 'SPY')


class Storage:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS watchlist (symbol TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                    condition TEXT NOT NULL CHECK(condition IN ('above','below')),
                    target_price REAL NOT NULL, note TEXT NOT NULL, triggered INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS trade_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    order_type TEXT NOT NULL CHECK(order_type IN ('LIMIT','MARKET')),
                    price REAL NOT NULL, shares INTEGER NOT NULL, stop_loss REAL, take_profit REAL,
                    note TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS positions (
                    symbol TEXT PRIMARY KEY,
                    shares REAL NOT NULL,
                    available_shares REAL NOT NULL,
                    avg_cost REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'manual',
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
            ''')
            # 用户主动清空自选后不应被下一次启动重新填满。
            if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                db.executemany('INSERT OR IGNORE INTO watchlist VALUES (?)', [(s,) for s in DEFAULT_SYMBOLS])
                db.execute('PRAGMA user_version = 1')

    def watchlist(self) -> list[WatchlistItem]:
        with self.connect() as db:
            return [WatchlistItem(**dict(row)) for row in db.execute('SELECT symbol FROM watchlist ORDER BY rowid')]

    def add_symbol(self, item: WatchlistItem) -> WatchlistItem:
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO watchlist VALUES (?)', (item.symbol,))
        return item

    def delete_symbol(self, symbol: str) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM watchlist WHERE symbol = ?', (symbol,)).rowcount > 0

    def alerts(self) -> list[AlertItem]:
        with self.connect() as db:
            return [AlertItem(**dict(row)) for row in db.execute('SELECT * FROM alerts ORDER BY id DESC')]

    def add_alert(self, alert: AlertCreate) -> AlertItem:
        with self.connect() as db:
            row = db.execute('INSERT INTO alerts(symbol, condition, target_price, note) VALUES (:symbol, :condition, :target_price, :note) RETURNING *', alert.model_dump()).fetchone()
            return AlertItem(**dict(row))

    def reset_alert(self, alert_id: int) -> AlertItem | None:
        with self.connect() as db:
            row = db.execute('UPDATE alerts SET triggered = 0 WHERE id = ? RETURNING *', (alert_id,)).fetchone()
            return AlertItem(**dict(row)) if row else None

    def delete_alert(self, alert_id: int) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM alerts WHERE id = ?', (alert_id,)).rowcount > 0

    def trigger(self, quotes: dict[str, QuoteData], allow_mock: bool) -> list[AlertEvent]:
        events: list[AlertEvent] = []
        with self.connect() as db:
            for row in db.execute('SELECT * FROM alerts WHERE triggered = 0').fetchall():
                quote = quotes.get(row['symbol'])
                # 自动回退时不让模拟价格消耗真实预警；显式演示模式则允许触发。
                if not quote or (quote.source == 'mock' and not allow_mock):
                    continue
                hit = quote.price >= row['target_price'] if row['condition'] == 'above' else quote.price <= row['target_price']
                if hit:
                    updated = db.execute('UPDATE alerts SET triggered = 1 WHERE id = ? AND triggered = 0 RETURNING *', (row['id'],)).fetchone()
                    if updated:
                        events.append(AlertEvent(alert=AlertItem(**dict(updated)), quote=quote))
        return events

    def plans(self) -> list[TradePlanItem]:
        with self.connect() as db:
            return [TradePlanItem(**dict(row)) for row in db.execute('SELECT * FROM trade_plans ORDER BY id DESC')]

    def add_plan(self, plan: TradePlanCreate) -> TradePlanItem:
        with self.connect() as db:
            row = db.execute('''INSERT INTO trade_plans(symbol, side, order_type, price, shares, stop_loss, take_profit, note)
                 VALUES (:symbol, :side, :order_type, :price, :shares, :stop_loss, :take_profit, :note) RETURNING *''', plan.model_dump()).fetchone()
            return TradePlanItem(**dict(row))

    def delete_plan(self, plan_id: int) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM trade_plans WHERE id = ?', (plan_id,)).rowcount > 0

    def positions(self) -> list[PositionItem]:
        with self.connect() as db:
            return [PositionItem(**dict(row)) for row in db.execute('SELECT * FROM positions ORDER BY symbol ASC')]

    def position(self, symbol: str) -> PositionItem | None:
        with self.connect() as db:
            row = db.execute('SELECT * FROM positions WHERE symbol = ?', (symbol.strip().upper(),)).fetchone()
            return PositionItem(**dict(row)) if row else None

    def upsert_position(self, item: PositionUpsert) -> PositionItem:
        available = item.shares if item.available_shares is None else item.available_shares
        payload = {
            'symbol': item.symbol,
            'shares': item.shares,
            'available_shares': available,
            'avg_cost': item.avg_cost,
            'source': item.source,
            'note': item.note,
        }
        with self.connect() as db:
            row = db.execute('''
                INSERT INTO positions(symbol, shares, available_shares, avg_cost, source, note, updated_at)
                VALUES (:symbol, :shares, :available_shares, :avg_cost, :source, :note, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                ON CONFLICT(symbol) DO UPDATE SET
                    shares = excluded.shares,
                    available_shares = excluded.available_shares,
                    avg_cost = excluded.avg_cost,
                    source = excluded.source,
                    note = excluded.note,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                RETURNING *
            ''', payload).fetchone()
            return PositionItem(**dict(row))

    def sync_positions(self, items: list[PositionUpsert], replace_all: bool = True) -> list[PositionItem]:
        with self.connect() as db:
            if replace_all:
                keep = [item.symbol for item in items]
                if keep:
                    placeholders = ','.join('?' for _ in keep)
                    db.execute(f'DELETE FROM positions WHERE symbol NOT IN ({placeholders})', keep)
                else:
                    db.execute('DELETE FROM positions')
            for item in items:
                available = item.shares if item.available_shares is None else item.available_shares
                db.execute('''
                    INSERT INTO positions(symbol, shares, available_shares, avg_cost, source, note, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                    ON CONFLICT(symbol) DO UPDATE SET
                        shares = excluded.shares,
                        available_shares = excluded.available_shares,
                        avg_cost = excluded.avg_cost,
                        source = excluded.source,
                        note = excluded.note,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                ''', (item.symbol, item.shares, available, item.avg_cost, item.source, item.note))
            return [PositionItem(**dict(row)) for row in db.execute('SELECT * FROM positions ORDER BY symbol ASC')]

    def delete_position(self, symbol: str) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM positions WHERE symbol = ?', (symbol.strip().upper(),)).rowcount > 0
