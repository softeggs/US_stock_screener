import json
import sqlite3
from time import time
from typing import Any
from uuid import uuid4
from datetime import UTC, datetime, timedelta
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .schemas import (
    AlertCreate, AlertEvent, AlertItem, DefenseLineEvent, NotificationHistoryItem,
    NotificationSettings, PositionItem, PositionUpsert, QuoteData,
    TradePlanCreate, TradePlanItem, WatchlistItem, WatchRuleEvent,
)
from .watch_rules.base import WatchRuleConfig
from .hsbc_orders import HsbcOrderInput, OrderItem, OrderSummary, classify_status
from .hsbc_profit import ExecutionDetail, calculate_realized
from decimal import Decimal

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
                    ask_feedback INTEGER NOT NULL DEFAULT 0,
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
                CREATE TABLE IF NOT EXISTS hsbc_orders (
                    reference TEXT PRIMARY KEY, symbol TEXT NOT NULL, order_date TEXT NOT NULL,
                    raw_status TEXT NOT NULL, category TEXT NOT NULL CHECK(category IN ('filled','pending','invalid')),
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    order_type TEXT NOT NULL, price REAL, ordered_quantity REAL NOT NULL,
                    executed_quantity REAL NOT NULL, remaining_quantity REAL NOT NULL,
                    currency TEXT NOT NULL, first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS relay_outbox (
                    id TEXT PRIMARY KEY, event TEXT NOT NULL, route TEXT NOT NULL,
                    payload TEXT, created INTEGER NOT NULL, next_at INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'queued',
                    message TEXT,
                    kind TEXT NOT NULL DEFAULT 'price_alert',
                    symbol TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS relay_due ON relay_outbox(state, next_at);
                CREATE TABLE IF NOT EXISTS notification_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS watch_rule_configs (
                    rule_id TEXT PRIMARY KEY, value_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watch_rule_events (
                    event_key TEXT PRIMARY KEY, rule_id TEXT NOT NULL, symbol TEXT NOT NULL,
                    stage TEXT NOT NULL, fired_at INTEGER NOT NULL, value_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS watch_event_cooldown ON watch_rule_events(rule_id,symbol,stage,fired_at);
                CREATE TABLE IF NOT EXISTS defense_alert_state (
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    last_sent_at INTEGER NOT NULL,
                    last_status TEXT NOT NULL,
                    PRIMARY KEY (symbol, interval, event_type)
                );
                CREATE TABLE IF NOT EXISTS relay_alert_replies (
                    request_id TEXT PRIMARY KEY, message_id TEXT NOT NULL, symbol TEXT NOT NULL,
                    created INTEGER NOT NULL, next_at INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'waiting',
                    attempts INTEGER NOT NULL DEFAULT 0, payload TEXT
                );
                CREATE INDEX IF NOT EXISTS relay_alert_replies_due ON relay_alert_replies(state, next_at);
                CREATE TABLE IF NOT EXISTS relay_confirmations (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, relay_id TEXT, created INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hsbc_sync_times (
                    kind TEXT PRIMARY KEY, synced_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hsbc_execution_details (
                    reference TEXT PRIMARY KEY, symbol TEXT NOT NULL, executions TEXT NOT NULL,
                    fee_total TEXT, fees_complete INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hsbc_session_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    client_time INTEGER,
                    source TEXT NOT NULL DEFAULT 'extension',
                    event TEXT NOT NULL,
                    status TEXT,
                    page TEXT,
                    host TEXT,
                    path TEXT,
                    user_tab_count INTEGER,
                    owned_tab_count INTEGER,
                    diagnostic TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_hsbc_session_logs_created ON hsbc_session_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_hsbc_session_logs_event ON hsbc_session_logs(event, created_at DESC);
            ''')
            # 旧预警默认保持普通通知，新增的询问行为由用户逐条开启。
            if 'ask_feedback' not in {row['name'] for row in db.execute('PRAGMA table_info(alerts)')}:
                db.execute('ALTER TABLE alerts ADD COLUMN ask_feedback INTEGER NOT NULL DEFAULT 0')
            # 旧版 relay_outbox 自动补充通用通知元字段，兼容通知中心历史展示。
            outbox_cols = {row['name'] for row in db.execute('PRAGMA table_info(relay_outbox)')}
            if 'kind' not in outbox_cols:
                db.execute("ALTER TABLE relay_outbox ADD COLUMN kind TEXT NOT NULL DEFAULT 'price_alert'")
            if 'symbol' not in outbox_cols:
                db.execute("ALTER TABLE relay_outbox ADD COLUMN symbol TEXT NOT NULL DEFAULT ''")
            if 'summary' not in outbox_cols:
                db.execute("ALTER TABLE relay_outbox ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
            # 用户主动清空自选后不应被下一次启动重新填满。
            if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                db.executemany('INSERT OR IGNORE INTO watchlist VALUES (?)', [(s,) for s in DEFAULT_SYMBOLS])
                db.execute('PRAGMA user_version = 1')

    def watchlist(self) -> list[WatchlistItem]:
        with self.connect() as db:
            return [WatchlistItem(**dict(row)) for row in db.execute('SELECT symbol FROM watchlist ORDER BY rowid')]

    def confirmation(self, request_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute('SELECT * FROM relay_confirmations WHERE id=?', (request_id,)).fetchone()
            return dict(row) if row else None

    def confirmations(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM relay_confirmations ORDER BY created DESC, rowid DESC LIMIT 50')]

    def save_confirmation(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as db:
            # 先固定请求内容再尝试发送，超时或重启后可用原编号重试。
            db.execute('INSERT OR IGNORE INTO relay_confirmations VALUES (?,?,NULL,?)',
                       (request_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), int(time() * 1000)))
            db.execute('DELETE FROM relay_confirmations WHERE created<=? AND id<>?',
                       (int(time() * 1000) - 30 * 86400 * 1000, request_id))
            return dict(db.execute('SELECT * FROM relay_confirmations WHERE id=?', (request_id,)).fetchone())

    def mark_confirmation(self, request_id: str, relay_id: str) -> None:
        with self.connect() as db:
            db.execute('UPDATE relay_confirmations SET relay_id=? WHERE id=?', (relay_id, request_id))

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
            row = db.execute('''INSERT INTO alerts(symbol, condition, target_price, note, ask_feedback)
                             VALUES (:symbol, :condition, :target_price, :note, :ask_feedback) RETURNING *''',
                             alert.model_dump()).fetchone()
            return AlertItem(**dict(row))

    def reset_alert(self, alert_id: int) -> AlertItem | None:
        with self.connect() as db:
            row = db.execute('UPDATE alerts SET triggered = 0 WHERE id = ? RETURNING *', (alert_id,)).fetchone()
            return AlertItem(**dict(row)) if row else None

    def delete_alert(self, alert_id: int) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM alerts WHERE id = ?', (alert_id,)).rowcount > 0

    def trigger(self, quotes: dict[str, QuoteData], allow_mock: bool,
                relay_route: dict[str, Any] | None = None) -> list[AlertEvent]:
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
                        event = AlertEvent(alert=AlertItem(**dict(updated)), quote=quote)
                        events.append(event)
                        # 将触发标记与待发通知一起提交，进程重启不会丢失已触发事件。
                        if relay_route is not None and quote.source != 'mock':
                            stamp = int(time())
                            op = '≥' if event.alert.condition == 'above' else '≤'
                            summary = f'{event.alert.symbol} 价格预警：{quote.price:g} {op} {event.alert.target_price:g} USD'
                            db.execute(
                                'INSERT INTO relay_outbox(id,event,route,created,next_at,kind,symbol,summary) VALUES (?,?,?,?,?,?,?,?)',
                                (f'alert-{uuid4()}', event.model_dump_json(), json.dumps(relay_route),
                                 stamp, stamp, 'price_alert', event.alert.symbol, summary),
                            )
        return events

    def relay_due(self, now: int) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM relay_outbox WHERE state='queued' AND next_at<=? ORDER BY next_at,id LIMIT 10", (now,)
            )]

    def freeze_relay_payload(self, request_id: str, payload: str) -> str:
        with self.connect() as db:
            row = db.execute('UPDATE relay_outbox SET payload=coalesce(payload,?) WHERE id=? RETURNING payload',
                             (payload, request_id)).fetchone()
            return str(row['payload'])

    def finish_relay(self, request_id: str, state: str, message: str, next_at: int = 0,
                     feedback_symbol: str | None = None) -> None:
        with self.connect() as db:
            # 已送达或已放弃的队列项只保留状态，减少图表与正文副本占用。
            updated = db.execute('''UPDATE relay_outbox SET state=?,message=?,next_at=?,attempts=attempts+1,
                          payload=CASE WHEN ?='queued' THEN payload ELSE NULL END,
                          event=CASE WHEN ?='queued' THEN event ELSE '' END WHERE id=? AND state='queued' ''',
                       (state, message, next_at, state, state, request_id))
            if updated.rowcount and state == 'accepted' and feedback_symbol:
                # 与发件结果一起保存，重启后接着查询同一消息。
                db.execute('''INSERT OR IGNORE INTO relay_alert_replies(request_id,message_id,symbol,created,next_at)
                              SELECT id,?,?,created,0 FROM relay_outbox WHERE id=?''',
                           (message, feedback_symbol, request_id))
            db.execute("DELETE FROM relay_outbox WHERE state!='queued' AND created<?", (int(time()) - 30 * 86400,))
            db.execute("DELETE FROM relay_alert_replies WHERE created<?",
                       (int(time()) - 30 * 86400,))

    def relay_alert_replies_due(self, now: int) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT f.*,o.route FROM relay_alert_replies f
                JOIN relay_outbox o ON o.id=f.request_id
                WHERE f.state='waiting' AND f.next_at<=? ORDER BY f.next_at,f.request_id LIMIT 5''', (now,))]

    def freeze_alert_result(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute('''UPDATE relay_alert_replies SET payload=coalesce(payload,?)
                                WHERE request_id=? AND state='waiting' RETURNING payload''',
                             (json.dumps(payload, ensure_ascii=False), request_id)).fetchone()
            if row is None:
                raise ValueError('反馈任务已结束')
            return json.loads(row['payload'])

    def finish_alert_result(self, request_id: str, state: str, next_at: int = 0, attempts: int = 0) -> None:
        with self.connect() as db:
            db.execute('''UPDATE relay_alert_replies SET state=?,next_at=?,attempts=?,
                          payload=CASE WHEN ?='waiting' THEN payload ELSE NULL END
                          WHERE request_id=? AND state='waiting' ''',
                       (state, next_at, attempts, state, request_id))

    def relay_alert_reply_counts(self) -> dict[str, int]:
        with self.connect() as db:
            return {str(row['state']): int(row['total']) for row in db.execute(
                'SELECT state,count(*) AS total FROM relay_alert_replies GROUP BY state'
            )}

    def relay_counts(self) -> dict[str, int]:
        with self.connect() as db:
            return {str(row['state']): int(row['total']) for row in db.execute(
                'SELECT state,count(*) AS total FROM relay_outbox GROUP BY state'
            )}

    def relay_history(self, limit: int = 50) -> list[NotificationHistoryItem]:
        clamped = max(1, min(limit, 200))
        with self.connect() as db:
            rows = db.execute(
                'SELECT id, kind, symbol, summary, state, attempts, message, created, next_at '
                'FROM relay_outbox ORDER BY created DESC, id DESC LIMIT ?',
                (clamped,),
            ).fetchall()
            return [NotificationHistoryItem(**dict(row)) for row in rows]

    def watch_rule_config(self, rule_id: str) -> WatchRuleConfig | None:
        with self.connect() as db:
            row=db.execute('SELECT value_json FROM watch_rule_configs WHERE rule_id=?',(rule_id,)).fetchone()
        return WatchRuleConfig.model_validate_json(row['value_json']) if row else None

    def save_watch_rule_config(self, rule_id: str, config: WatchRuleConfig) -> None:
        with self.connect() as db:
            db.execute('INSERT INTO watch_rule_configs VALUES (?,?) ON CONFLICT(rule_id) DO UPDATE SET value_json=excluded.value_json',
                       (rule_id,config.model_dump_json()))

    def record_watch_rule_event(
        self,
        event: WatchRuleEvent,
        *,
        cooldown_minutes: int,
        relay_route: dict[str, Any] | None = None,
    ) -> bool:
        hit = event.hit
        stamp = int(event.triggered_at.timestamp())
        with self.connect() as db:
            # 单条写语句同时检查冷却条件与主键，避免并发扫描重复记录。
            cur = db.execute('''INSERT OR IGNORE INTO watch_rule_events
                SELECT ?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM watch_rule_events
                WHERE rule_id=? AND symbol=? AND stage=? AND fired_at>?)''',
                (event.event_key, hit.rule_id, hit.symbol, hit.stage, stamp, event.model_dump_json(),
                 hit.rule_id, hit.symbol, hit.stage, stamp - cooldown_minutes * 60))
            if cur.rowcount == 1 and relay_route is not None and hit.source != 'mock':
                ref = hit.details.get('reference_price')
                ref_part = f' · 参考价 {ref:g} USD' if isinstance(ref, (int, float)) and not isinstance(ref, bool) else ''
                summary = f'{hit.symbol} ({hit.interval}) {hit.title}{ref_part}'
                db.execute(
                    'INSERT INTO relay_outbox(id,event,route,created,next_at,kind,symbol,summary) VALUES (?,?,?,?,?,?,?,?)',
                    (f'rule-{uuid4()}', event.model_dump_json(), json.dumps(relay_route),
                     stamp, stamp, 'watch_rule', hit.symbol, summary),
                )
            return cur.rowcount == 1

    def watch_rule_events(self, limit: int=50, rule_id: str|None=None) -> list[WatchRuleEvent]:
        with self.connect() as db:
            rows=db.execute('SELECT value_json FROM watch_rule_events WHERE (? IS NULL OR rule_id=?) ORDER BY fired_at DESC,rowid DESC LIMIT ?',
                            (rule_id,rule_id,limit)).fetchall()
        return [WatchRuleEvent.model_validate_json(row['value_json']) for row in rows]

    def notification_settings(self) -> NotificationSettings:
        with self.connect() as db:
            row = db.execute("SELECT value_json FROM notification_settings WHERE key = 'global'").fetchone()
            if not row:
                return NotificationSettings()
            try:
                return NotificationSettings.model_validate_json(row['value_json'])
            except Exception:
                return NotificationSettings()

    def save_notification_settings(self, config: NotificationSettings) -> NotificationSettings:
        now_iso = datetime.now(UTC).isoformat().replace('+00:00', 'Z')
        payload = config.model_dump_json()
        with self.connect() as db:
            db.execute(
                '''INSERT INTO notification_settings(key, value_json, updated_at) VALUES ('global', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at''',
                (payload, now_iso),
            )
        return config

    def last_hsbc_midnight_check_date(self) -> str | None:
        """读取最近一次执行北京时间 00:00 汇丰登录检查的日期（YYYY-MM-DD）。"""
        with self.connect() as db:
            row = db.execute("SELECT value_json FROM notification_settings WHERE key = 'hsbc_midnight_check_date'").fetchone()
            if not row:
                return None
            return str(row['value_json']).strip() or None

    def mark_hsbc_midnight_check_date(self, bjt_date: str) -> None:
        """持久化标记某北京日期已执行 00:00 汇丰登录检查，避免重启重复发送。"""
        now_iso = datetime.now(UTC).isoformat().replace('+00:00', 'Z')
        with self.connect() as db:
            db.execute(
                '''INSERT INTO notification_settings(key, value_json, updated_at) VALUES ('hsbc_midnight_check_date', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at''',
                (bjt_date, now_iso),
            )

    def record_hsbc_session_alert(
        self,
        *,
        event_id: str,
        event_type: str,
        summary: str,
        payload_dict: dict[str, Any],
        relay_route: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """将汇丰登录过期或 00:00 未登录提醒写入 relay_outbox（按 event_id 幂等去重）。"""
        if relay_route is None:
            return False
        stamp = int(time()) if now_ts is None else int(now_ts)
        body = {**payload_dict, 'event_type': event_type}
        with self.connect() as db:
            cur = db.execute(
                '''INSERT OR IGNORE INTO relay_outbox(id, event, route, created, next_at, kind, symbol, summary)
                   VALUES (?, ?, ?, ?, ?, 'hsbc_session', 'HSBC', ?)''',
                (
                    event_id,
                    json.dumps(body, ensure_ascii=False),
                    json.dumps(relay_route),
                    stamp,
                    stamp,
                    summary,
                ),
            )
            return cur.rowcount == 1

    def record_defense_event(
        self,
        event: DefenseLineEvent,
        *,
        cooldown_minutes: int,
        relay_route: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """按冷却窗口去重记录防线预警/报警，并在具备非模拟行情与通道时写入 relay_outbox。"""
        stamp = int(time()) if now_ts is None else int(now_ts)
        cooldown_sec = max(60, cooldown_minutes * 60)
        ev = event.evaluation
        labels = {
            'PRE_BREAK_WHITE': '白线边界预警',
            'BROKEN_WHITE': '跌破白线警戒',
            'PRE_BREAK_YELLOW': '黄线边界预警',
            'BROKEN_YELLOW': '跌破黄线走弱',
        }
        summary = f'{ev.symbol} ({ev.interval}) {labels[event.event_type]} · 现价 {ev.current_price:g} USD'
        with self.connect() as db:
            prev = db.execute(
                'SELECT last_sent_at FROM defense_alert_state WHERE symbol=? AND interval=? AND event_type=?',
                (ev.symbol, ev.interval, event.event_type),
            ).fetchone()
            if prev is not None and stamp - int(prev['last_sent_at']) < cooldown_sec:
                return False
            db.execute(
                '''INSERT INTO defense_alert_state(symbol, interval, event_type, last_sent_at, last_status)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(symbol, interval, event_type) DO UPDATE SET
                       last_sent_at = excluded.last_sent_at,
                       last_status = excluded.last_status''',
                (ev.symbol, ev.interval, event.event_type, stamp, ev.status),
            )
            # 模拟报价绝不触发公网推送，避免演示数据误报。
            if relay_route is not None and ev.source != 'mock':
                db.execute(
                    'INSERT INTO relay_outbox(id,event,route,created,next_at,kind,symbol,summary) VALUES (?,?,?,?,?,?,?,?)',
                    (f'defense-{uuid4()}', event.model_dump_json(), json.dumps(relay_route),
                     stamp, stamp, 'defense_line', ev.symbol, summary),
                )
        return True

    def record_sim_signal_event(
        self,
        *,
        symbol: str,
        side: str,
        summary: str,
        payload_dict: dict[str, Any],
        relay_route: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """记录实时模型模拟盘信号并在配置通知通道且非模拟行情时写入 relay_outbox。"""
        if relay_route is None or payload_dict.get('source') == 'mock':
            return False
        stamp = int(time()) if now_ts is None else int(now_ts)
        with self.connect() as db:
            db.execute(
                'INSERT INTO relay_outbox(id,event,route,created,next_at,kind,symbol,summary) VALUES (?,?,?,?,?,?,?,?)',
                (
                    f'sim-{uuid4()}',
                    json.dumps(payload_dict, ensure_ascii=False),
                    json.dumps(relay_route),
                    stamp,
                    stamp,
                    'sim_signal',
                    symbol,
                    summary,
                ),
            )
        return True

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

    @staticmethod
    def _parse_utc(value: str) -> datetime:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)

    def _reconcile_cleared_hsbc_positions(
        self,
        db: sqlite3.Connection,
        *,
        seen_symbols: set[str] | None = None,
        latest_positions_sync: str | None = None,
    ) -> list[str]:
        """结合持仓缺席与成交订单归零双证据，将已清仓的 hsbc_sync 仓位归零并保留记录。"""
        rows = db.execute(
            "SELECT symbol, updated_at FROM positions WHERE source = 'hsbc_sync' AND shares > 0"
        ).fetchall()
        if not rows:
            return []
        sync_cutoff = self._parse_utc(latest_positions_sync) if latest_positions_sync else None
        cleared_at = datetime.now(UTC).isoformat().replace('+00:00', 'Z')
        cleared: list[str] = []
        for row in rows:
            symbol = str(row['symbol'])
            if seen_symbols is not None:
                if symbol in seen_symbols:
                    continue
            elif sync_cutoff is not None:
                if self._parse_utc(str(row['updated_at'])) >= sync_cutoff:
                    continue
            else:
                continue

            orders = db.execute(
                'SELECT side, executed_quantity FROM hsbc_orders WHERE symbol = ? AND executed_quantity > 0',
                (symbol,),
            ).fetchall()
            if not orders or not any(order['side'] == 'SELL' for order in orders):
                continue
            net = sum(
                Decimal(str(order['executed_quantity'])) if order['side'] == 'BUY'
                else -Decimal(str(order['executed_quantity']))
                for order in orders
            )
            if abs(net) <= Decimal('0.000001'):
                db.execute(
                    'UPDATE positions SET shares = 0, available_shares = 0, updated_at = ? WHERE symbol = ?',
                    (cleared_at, symbol),
                )
                cleared.append(symbol)
        return cleared

    def sync_positions(self, items: list[PositionUpsert], replace_all: bool = True) -> list[PositionItem]:
        with self.connect() as db:
            now_dt = datetime.now(UTC)
            prev_row = db.execute("SELECT synced_at FROM hsbc_sync_times WHERE kind = 'positions'").fetchone()
            if prev_row and prev_row['synced_at']:
                prev_dt = self._parse_utc(str(prev_row['synced_at']))
                if now_dt <= prev_dt:
                    now_dt = prev_dt + timedelta(microseconds=1)
            now_str = now_dt.isoformat().replace('+00:00', 'Z')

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
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol) DO UPDATE SET
                        shares = excluded.shares,
                        available_shares = excluded.available_shares,
                        avg_cost = excluded.avg_cost,
                        source = excluded.source,
                        note = excluded.note,
                        updated_at = excluded.updated_at
                ''', (item.symbol, item.shares, available, item.avg_cost, item.source, item.note, now_str))
            # 同步时间与数据写入同一事务，失败或手工编辑不会伪装为成功同步。
            if items and all(item.source == 'hsbc_sync' for item in items):
                db.execute(
                    "INSERT INTO hsbc_sync_times(kind, synced_at) VALUES ('positions', ?) ON CONFLICT(kind) DO UPDATE SET synced_at=excluded.synced_at",
                    (now_str,),
                )
                if not replace_all:
                    self._reconcile_cleared_hsbc_positions(db, seen_symbols={item.symbol for item in items})
            return [PositionItem(**dict(row)) for row in db.execute('SELECT * FROM positions ORDER BY symbol ASC')]

    def upsert_orders(self, orders: list[HsbcOrderInput]) -> dict[str, int]:
        inserted = updated = unchanged = 0
        now = datetime.now(UTC).isoformat()
        with self.connect() as db:
            # 整批在同一事务内写入；任何单条异常都会回滚，避免统计出现半批数据。
            for order in orders:
                payload = order.model_dump(mode='json')
                payload['category'] = order.get_category()
                row = db.execute('SELECT * FROM hsbc_orders WHERE reference = ?', (order.reference,)).fetchone()
                if row is None:
                    db.execute('''INSERT INTO hsbc_orders(
                        reference,symbol,order_date,raw_status,category,side,order_type,price,
                        ordered_quantity,executed_quantity,remaining_quantity,currency,first_seen_at,updated_at
                    ) VALUES (:reference,:symbol,:order_date,:raw_status,:category,:side,:order_type,:price,
                        :ordered_quantity,:executed_quantity,:remaining_quantity,:currency,:now,:now)''', {**payload, 'now': now})
                    inserted += 1
                elif any(row[key] != payload[key] for key in payload if key != 'order_date') or row['order_date'] != payload['order_date']:
                    db.execute('''UPDATE hsbc_orders SET symbol=:symbol,order_date=:order_date,raw_status=:raw_status,
                        category=:category,side=:side,order_type=:order_type,price=:price,
                        ordered_quantity=:ordered_quantity,executed_quantity=:executed_quantity,
                        remaining_quantity=:remaining_quantity,currency=:currency,updated_at=:now
                        WHERE reference=:reference''', {**payload, 'now': now})
                    updated += 1
                else:
                    unchanged += 1
            db.execute("INSERT INTO hsbc_sync_times(kind, synced_at) VALUES ('orders', ?) ON CONFLICT(kind) DO UPDATE SET synced_at=excluded.synced_at", (now,))
            pos_sync_row = db.execute("SELECT synced_at FROM hsbc_sync_times WHERE kind = 'positions'").fetchone()
            if pos_sync_row and pos_sync_row['synced_at']:
                self._reconcile_cleared_hsbc_positions(db, latest_positions_sync=str(pos_sync_row['synced_at']))
        return {'inserted': inserted, 'updated': updated, 'unchanged': unchanged, 'total': len(orders)}

    def hsbc_sync_times(self) -> dict[str, str | None]:
        with self.connect() as db:
            rows = db.execute('SELECT kind, synced_at FROM hsbc_sync_times').fetchall()
        result: dict[str, str | None] = {'positions': None, 'orders': None}
        result.update({row['kind']: row['synced_at'] for row in rows})
        return result

    def save_execution_detail(self, detail: ExecutionDetail) -> None:
        with self.connect() as db:
            row = db.execute('SELECT symbol,executed_quantity FROM hsbc_orders WHERE reference=?', (detail.reference,)).fetchone()
            if not row or row['symbol'] != detail.symbol or sum((item.quantity for item in detail.executions), Decimal(0)) != Decimal(str(row['executed_quantity'])):
                raise ValueError('成交详情与已同步订单不匹配')
            db.execute('''INSERT INTO hsbc_execution_details(reference,symbol,executions,fee_total,fees_complete,updated_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT(reference) DO UPDATE SET symbol=excluded.symbol,
                executions=excluded.executions,fee_total=excluded.fee_total,fees_complete=excluded.fees_complete,updated_at=excluded.updated_at''',
                (detail.reference, detail.symbol, json.dumps([item.model_dump(mode='json') for item in detail.executions]),
                 str(detail.fee_total) if detail.fee_total is not None else None, int(detail.fees_complete), datetime.now(UTC).isoformat()))

    def realized_profit(self) -> dict[str, Any]:
        with self.connect() as db:
            rows = db.execute('''SELECT o.symbol,o.side,o.currency,o.order_date,o.order_type,o.price,
                o.executed_quantity,d.executions,d.fee_total,d.fees_complete
                FROM hsbc_orders o LEFT JOIN hsbc_execution_details d ON o.reference=d.reference AND o.symbol=d.symbol
                WHERE o.executed_quantity > 0''').fetchall()
            orders = [{**dict(row), 'executions': json.loads(row['executions']) if row['executions'] else None,
                       'fee_total': row['fee_total'] if row['fees_complete'] else None} for row in rows]
            positions = {row['symbol']: Decimal(str(row['shares'])) for row in db.execute('SELECT symbol,shares FROM positions')}
        return calculate_realized(orders, positions)

    def missing_execution_references(self) -> list[str]:
        with self.connect() as db:
            rows = db.execute('''SELECT o.reference,o.executed_quantity,d.symbol,d.executions,o.symbol AS order_symbol
                FROM hsbc_orders o LEFT JOIN hsbc_execution_details d ON o.reference=d.reference
                WHERE o.executed_quantity > 0''').fetchall()
        return [row['reference'] for row in rows if not row['executions'] or row['symbol'] != row['order_symbol'] or
                sum((Decimal(str(item['quantity'])) for item in json.loads(row['executions'])), Decimal(0)) != Decimal(str(row['executed_quantity']))]

    def orders(self, category: str | None = None, symbol: str | None = None, side: str | None = None,
               date_from: str | None = None, date_to: str | None = None) -> list[OrderItem]:
        clauses: list[str] = []
        params: list[str] = []
        for column, value in (('category', category), ('symbol', symbol.upper() if symbol else None), ('side', side),
                              ('order_date >=', date_from), ('order_date <=', date_to)):
            if value is not None:
                if column.startswith('order_date'):
                    clauses.append(f'{column} ?')
                else:
                    clauses.append(f'{column} = ?')
                params.append(value)
        query = 'SELECT * FROM hsbc_orders' + (' WHERE ' + ' AND '.join(clauses) if clauses else '') + ' ORDER BY order_date DESC, updated_at DESC'
        with self.connect() as db:
            return [OrderItem(**dict(row)) for row in db.execute(query, params)]

    def order_summary(self, category: str | None = None, symbol: str | None = None, side: str | None = None) -> list[OrderSummary]:
        clauses: list[str] = []
        params: list[str] = []
        if category is not None:
            clauses.append('category = ?'); params.append(category)
        if symbol is not None:
            clauses.append('symbol = ?'); params.append(symbol.upper())
        if side is not None:
            clauses.append('side = ?'); params.append(side)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.connect() as db:
            rows = db.execute(f'''SELECT symbol,side,COUNT(*) order_count,
                CASE WHEN SUM(CASE WHEN price IS NULL THEN 1 ELSE 0 END)=0 THEN SUM(price*ordered_quantity) END ordered_amount,
                CASE WHEN SUM(CASE WHEN price IS NULL THEN 1 ELSE 0 END)=0 THEN SUM(price*executed_quantity) END executed_amount,
                SUM(remaining_quantity) remaining_quantity
                FROM hsbc_orders{where} GROUP BY symbol,side ORDER BY symbol,side''', params).fetchall()
            return [OrderSummary(**dict(row)) for row in rows]

    def delete_position(self, symbol: str) -> bool:
        with self.connect() as db:
            return db.execute('DELETE FROM positions WHERE symbol = ?', (symbol.strip().upper(),)).rowcount > 0

    def append_hsbc_session_log(self, source: str, payload: dict[str, Any], max_rows: int = 5000) -> dict[str, Any]:
        """写入汇丰会话/掉线日志并滚动保留最近 max_rows 条，便于关联排查掉线成因。"""
        details: dict[str, Any] = {}
        for key in ('dashboard', 'delayMs', 'promptKind', 'countdownSec', 'tabs', 'durationMs'):
            value = payload.get(key)
            if value is not None and value != []:
                details[key] = value
        created_at = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        with self.connect() as db:
            row = db.execute(
                '''INSERT INTO hsbc_session_logs(
                    created_at, client_time, source, event, status, page, host, path,
                    user_tab_count, owned_tab_count, diagnostic, reason, details_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *''',
                (
                    created_at,
                    payload.get('time'),
                    source,
                    payload['event'],
                    payload.get('status'),
                    payload.get('page'),
                    payload.get('host'),
                    payload.get('path'),
                    payload.get('userTabCount'),
                    payload.get('ownedTabCount'),
                    payload.get('diagnostic') or '',
                    payload.get('reason') or '',
                    json.dumps(details, ensure_ascii=False),
                ),
            ).fetchone()
            if max_rows > 0:
                db.execute(
                    'DELETE FROM hsbc_session_logs WHERE id <= (SELECT MAX(id) - ? FROM hsbc_session_logs)',
                    (max_rows,),
                )
        return self._session_log_row(row)

    @staticmethod
    def _session_log_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        raw_details = item.pop('details_json', '{}')
        try:
            item['details'] = json.loads(raw_details) if raw_details else {}
        except ValueError:
            item['details'] = {}
        return item

    def list_hsbc_session_logs(
        self, limit: int = 200, event: str | None = None, since: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if event:
            clauses.append('event = ?')
            params.append(event)
        if since:
            clauses.append('created_at >= ?')
            params.append(since)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        params.append(max(1, min(1000, limit)))
        with self.connect() as db:
            rows = db.execute(
                f'SELECT * FROM hsbc_session_logs{where} ORDER BY id DESC LIMIT ?',
                params,
            ).fetchall()
        return [self._session_log_row(row) for row in rows]

    def summarize_hsbc_session_logs(self, since: str | None = None) -> dict[str, Any]:
        """汇总掉线事件分布及每次掉线前 5 分钟内的页面/续签/查询关联上下文。"""
        disconnect_set = {
            'session_expired', 'session_redirect_detected',
            'background_check_failed', 'backend_extension_offline',
        }
        clauses: list[str] = []
        params: list[Any] = []
        if since:
            clauses.append('created_at >= ?')
            params.append(since)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.connect() as db:
            rows = db.execute(
                f'SELECT * FROM hsbc_session_logs{where} ORDER BY id ASC',
                params,
            ).fetchall()
        items = [self._session_log_row(row) for row in rows]
        event_counts: dict[str, int] = {}
        disconnect_by_reason: dict[str, int] = {}
        disconnect_by_user_tab_count: dict[str, int] = {}
        disconnect_indices: list[int] = []
        for idx, item in enumerate(items):
            ev = item['event']
            event_counts[ev] = event_counts.get(ev, 0) + 1
            if ev in disconnect_set:
                disconnect_indices.append(idx)
                reason_key = item['reason'] or item['diagnostic'] or ev
                disconnect_by_reason[reason_key] = disconnect_by_reason.get(reason_key, 0) + 1
                tab_key = 'unknown' if item['user_tab_count'] is None else str(item['user_tab_count'])
                disconnect_by_user_tab_count[tab_key] = disconnect_by_user_tab_count.get(tab_key, 0) + 1

        recent_disconnects: list[dict[str, Any]] = []
        for idx in reversed(disconnect_indices[-20:]):
            cur = items[idx]
            cur_ts = datetime.fromisoformat(cur['created_at'].replace('Z', '+00:00')).timestamp()
            preceding: list[dict[str, Any]] = []
            for prev in items[max(0, idx - 50):idx]:
                prev_ts = datetime.fromisoformat(prev['created_at'].replace('Z', '+00:00')).timestamp()
                if 0 <= cur_ts - prev_ts <= 300:
                    preceding.append({
                        'event': prev['event'],
                        'created_at': prev['created_at'],
                        'source': prev['source'],
                        'status': prev['status'],
                        'page': prev['page'],
                        'path': prev['path'],
                        'user_tab_count': prev['user_tab_count'],
                        'owned_tab_count': prev['owned_tab_count'],
                        'diagnostic': prev['diagnostic'],
                        'reason': prev['reason'],
                    })
            recent_disconnects.append({
                'id': cur['id'],
                'created_at': cur['created_at'],
                'source': cur['source'],
                'event': cur['event'],
                'status': cur['status'],
                'page': cur['page'],
                'host': cur['host'],
                'path': cur['path'],
                'user_tab_count': cur['user_tab_count'],
                'owned_tab_count': cur['owned_tab_count'],
                'diagnostic': cur['diagnostic'],
                'reason': cur['reason'],
                'details': cur['details'],
                'preceding_events': preceding[-10:],
            })

        return {
            'total_events': len(items),
            'event_counts': event_counts,
            'disconnect_events': len(disconnect_indices),
            'disconnect_by_reason': disconnect_by_reason,
            'disconnect_by_user_tab_count': disconnect_by_user_tab_count,
            'recent_disconnects': recent_disconnects,
        }
