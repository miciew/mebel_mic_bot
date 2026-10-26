"""Подписки, наблюдаемые значения и очередь уведомлений в той же БД, что избранное."""
from decimal import Decimal
import sqlite3
import time


def initialize_notifications(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS favorite_notification_settings (
            user_id INTEGER PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            next_send_at REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS favorite_notification_watch (
            user_id INTEGER NOT NULL,
            product_key TEXT NOT NULL,
            price TEXT,
            in_stock INTEGER,
            PRIMARY KEY (user_id, product_key)
        );
        CREATE TABLE IF NOT EXISTS favorite_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            product_key TEXT NOT NULL,
            product_id TEXT NOT NULL,
            name TEXT NOT NULL,
            old_price TEXT,
            new_price TEXT,
            restocked INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            created_at REAL NOT NULL,
            retry_at REAL NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS favorite_notification_pending
            ON favorite_notifications(user_id, product_key) WHERE state='pending';
        CREATE INDEX IF NOT EXISTS favorite_notification_due
            ON favorite_notifications(state, retry_at, created_at);
    """)


class FavoriteNotificationStore:
    def __init__(self, favorites, clock=time.time):
        self.favorites = favorites
        self.clock = clock

    def enabled(self, owner):
        with self.favorites.connect() as db:
            row = db.execute("SELECT enabled FROM favorite_notification_settings WHERE user_id=?", (owner,)).fetchone()
            return bool(row and row[0])

    @staticmethod
    def _watch(db, owner, key, current):
        db.execute("""INSERT INTO favorite_notification_watch VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, product_key) DO UPDATE SET price=excluded.price, in_stock=excluded.in_stock""",
                   (owner, key, current.get("price"), current.get("in_stock")))

    def set_enabled(self, owner, enabled, observations=None):
        if type(owner) is not int or owner <= 0:
            raise ValueError("Нужен Telegram ID клиента")
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT enabled FROM favorite_notification_settings WHERE user_id=?", (owner,)).fetchone()
            if old and bool(old[0]) == enabled:
                return
            db.execute("""INSERT INTO favorite_notification_settings VALUES (?, ?, 0)
                ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled, next_send_at=0""", (owner, int(enabled)))
            db.execute("DELETE FROM favorite_notification_watch WHERE user_id=?", (owner,))
            db.execute("DELETE FROM favorite_notifications WHERE user_id=? AND state='pending'", (owner,))
            if enabled:
                for (key,) in db.execute("SELECT product_key FROM favorites WHERE user_id=?", (owner,)).fetchall():
                    self._watch(db, owner, key, (observations or {}).get(key, {}))

    def seed(self, owner, identifier, observations):
        key = identifier.strip().casefold()
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("""SELECT 1 FROM favorites f JOIN favorite_notification_settings s
                ON s.user_id=f.user_id WHERE f.user_id=? AND f.product_key=? AND s.enabled=1""", (owner, key)).fetchone()
            if active:
                self._watch(db, owner, key, (observations or {}).get(key, {}))

    def sync(self, observations):
        now = self.clock()
        with self.favorites.connect() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            favorites = db.execute("""SELECT f.*, w.product_key AS watched, w.price, w.in_stock
                FROM favorites f JOIN favorite_notification_settings s ON s.user_id=f.user_id AND s.enabled=1
                LEFT JOIN favorite_notification_watch w ON w.user_id=f.user_id AND w.product_key=f.product_key""").fetchall()
            for favorite in favorites:
                owner, key = favorite["user_id"], favorite["product_key"]
                current = observations.get(key, {})
                price, stock = current.get("price"), current.get("in_stock")
                old_price, old_stock = favorite["price"], favorite["in_stock"]
                dropped = bool(old_price is not None and price is not None and Decimal(price) < Decimal(old_price))
                restocked = old_stock == 0 and stock == 1
                pending = db.execute("""SELECT * FROM favorite_notifications
                    WHERE user_id=? AND product_key=? AND state='pending'""", (owner, key)).fetchone()
                if pending:
                    original = pending["old_price"] if pending["old_price"] is not None else old_price if dropped else None
                    dropped = bool(original is not None and price is not None and Decimal(price) < Decimal(original))
                    restocked = bool((pending["restocked"] or restocked) and stock == 1)
                    if not current or not (dropped or restocked):
                        db.execute("UPDATE favorite_notifications SET state='cancelled' WHERE id=?", (pending["id"],))
                    else:
                        db.execute("""UPDATE favorite_notifications SET old_price=?, new_price=?, restocked=?,
                            name=?, product_id=? WHERE id=?""",
                                   (original if dropped else None, price if dropped else None, int(restocked),
                                    current["name"], current["product_id"], pending["id"]))
                elif current and favorite["watched"] is not None and (dropped or restocked):
                    db.execute("""INSERT INTO favorite_notifications
                        (user_id, product_key, product_id, name, old_price, new_price, restocked, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                               (owner, key, current["product_id"], current["name"], old_price if dropped else None,
                                price if dropped else None, int(restocked), now))
                self._watch(db, owner, key, current)
            db.execute("DELETE FROM favorite_notifications WHERE state!='pending' AND created_at<?", (now - 30 * 86400,))

    def claim(self, batch_size=5):
        now = self.clock()
        with self.favorites.connect() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            owner = db.execute("""SELECT n.user_id FROM favorite_notifications n
                JOIN favorite_notification_settings s ON s.user_id=n.user_id AND s.enabled=1
                JOIN favorites f ON f.user_id=n.user_id AND f.product_key=n.product_key
                WHERE n.state='pending' AND n.retry_at<=? AND s.next_send_at<=?
                ORDER BY n.created_at, n.id LIMIT 1""", (now, now)).fetchone()
            if owner is None:
                return []
            rows = db.execute("""SELECT n.* FROM favorite_notifications n JOIN favorites f
                ON f.user_id=n.user_id AND f.product_key=n.product_key
                WHERE n.user_id=? AND n.state='pending' AND n.retry_at<=? ORDER BY n.created_at, n.id LIMIT ?""",
                              (owner[0], now, batch_size)).fetchall()
            for row in rows:
                db.execute("UPDATE favorite_notifications SET state='sending' WHERE id=?", (row["id"],))
            db.execute("UPDATE favorite_notification_settings SET next_send_at=? WHERE user_id=?", (now + 60, owner[0]))
            return [dict(row) for row in rows]

    def active(self, event):
        with self.favorites.connect() as db:
            return db.execute("""SELECT 1 FROM favorites f JOIN favorite_notification_settings s
                ON s.user_id=f.user_id AND s.enabled=1 JOIN favorite_notifications n
                ON n.user_id=f.user_id AND n.product_key=f.product_key
                WHERE n.id=? AND n.state='sending'""", (event["id"],)).fetchone() is not None

    def finish(self, events, state):
        if state not in ("sent", "uncertain", "cancelled", "failed"):
            raise ValueError("Неизвестное состояние уведомления")
        with self.favorites.connect() as db:
            db.executemany("UPDATE favorite_notifications SET state=? WHERE id=? AND state='sending'",
                           [(state, event["id"]) for event in events])

    def retry(self, events, delay):
        due = self.clock() + max(1, delay)
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for event in events:
                # Другой процесс мог уже поставить более свежую версию товара в очередь.
                pending = db.execute("""SELECT 1 FROM favorite_notifications WHERE user_id=?
                    AND product_key=? AND state='pending'""", (event["user_id"], event["product_key"])).fetchone()
                if pending:
                    db.execute("UPDATE favorite_notifications SET state='cancelled' WHERE id=? AND state='sending'",
                               (event["id"],))
                else:
                    db.execute("UPDATE favorite_notifications SET state='pending', retry_at=? WHERE id=? AND state='sending'",
                               (due, event["id"]))
            if events:
                db.execute("""UPDATE favorite_notification_settings SET next_send_at=MAX(next_send_at, ?)
                    WHERE user_id=?""", (due, events[0]["user_id"]))
