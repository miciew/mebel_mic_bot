"""Личное избранное на постоянном диске, независимо от поисковых сессий."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
from services.favorite_notification_store import initialize_notifications


class FavoritesStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS favorites (
                    user_id INTEGER NOT NULL,
                    product_key TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    added_at INTEGER NOT NULL,
                    PRIMARY KEY (user_id, product_key)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS favorites_order ON favorites(user_id, added_at DESC)")
            initialize_notifications(db)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, user_id, product_id):
        identifier = str(product_id).strip()
        if type(user_id) is not int or user_id <= 0 or not identifier:
            raise ValueError("Нужны Telegram ID клиента и ID товара")
        with self.connect() as db:
            result = db.execute("INSERT OR IGNORE INTO favorites VALUES (?, ?, ?, ?)",
                                (user_id, identifier.casefold(), identifier, time.time_ns()))
            return bool(result.rowcount)

    def remove(self, user_id, product_id):
        with self.connect() as db:
            db.execute("DELETE FROM favorites WHERE user_id=? AND product_key=?",
                       (user_id, str(product_id).strip().casefold()))
            db.execute("DELETE FROM favorite_notification_watch WHERE user_id=? AND product_key=?",
                       (user_id, str(product_id).strip().casefold()))
            db.execute("DELETE FROM favorite_notifications WHERE user_id=? AND product_key=?",
                       (user_id, str(product_id).strip().casefold()))

    def clear(self, user_id):
        with self.connect() as db:
            db.execute("DELETE FROM favorites WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM favorite_notification_watch WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM favorite_notifications WHERE user_id=?", (user_id,))

    def contains(self, user_id, product_id):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM favorites WHERE user_id=? AND product_key=?",
                              (user_id, str(product_id).strip().casefold())).fetchone() is not None

    def identifiers(self, user_id):
        with self.connect() as db:
            return [row[0] for row in db.execute(
                "SELECT product_id FROM favorites WHERE user_id=? ORDER BY added_at DESC, product_key",
                (user_id,))]


_store = None


def configure_favorites(path):
    global _store
    _store = FavoritesStore(path)
    return _store


def get_favorites_store():
    # Только main() открывает рабочую БД; импорт API/тестов не создаёт файлы.
    return _store
