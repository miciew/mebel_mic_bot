"""Повторное использование Telegram file_id без хранения внешних URL."""
from contextlib import closing
import hashlib
import sqlite3
import time
from pathlib import Path


class TelegramMediaCache:
    def __init__(self, path, *, ttl=86400, clock=time.time):
        self.path, self.ttl, self.clock = Path(path), ttl, clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_media (
                bot INTEGER NOT NULL, source TEXT NOT NULL, file_id TEXT NOT NULL,
                video INTEGER NOT NULL, expires REAL NOT NULL, PRIMARY KEY(bot, source))""")

    def connect(self):
        return sqlite3.connect(self.path, timeout=0.2)

    @staticmethod
    def key(url):
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def get(self, bot, urls):
        keys = [self.key(url) for url in urls]
        if not keys:
            return {}
        with closing(self.connect()) as db:
            placeholders = ",".join("?" for _ in keys)
            rows = db.execute("SELECT source,file_id,video FROM telegram_media WHERE bot=? AND expires>? "
                              f"AND source IN ({placeholders})", (bot, self.clock(), *keys)).fetchall()
        found = {key: (file_id, bool(video)) for key, file_id, video in rows}
        return {url: found[self.key(url)] for url in urls if self.key(url) in found}

    def remember(self, bot, entries):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM telegram_media WHERE expires<=?", (self.clock(),))
            db.executemany("""INSERT INTO telegram_media VALUES (?,?,?,?,?)
                ON CONFLICT(bot,source) DO UPDATE SET file_id=excluded.file_id,
                video=excluded.video, expires=excluded.expires""",
                [(bot, self.key(url), file_id, int(video), self.clock() + self.ttl)
                 for url, file_id, video in entries])

    def forget(self, bot, urls):
        with closing(self.connect()) as db, db:
            db.executemany("DELETE FROM telegram_media WHERE bot=? AND source=?",
                           [(bot, self.key(url)) for url in urls])


_cache = None


def configure_media_cache(path):
    global _cache
    _cache = TelegramMediaCache(path)
    return _cache


def get_media_cache():
    return _cache
