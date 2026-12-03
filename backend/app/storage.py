import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .schemas import AlertCreate, AlertEvent, AlertItem, QuoteData, TradePlanCreate, TradePlanItem, WatchlistItem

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
