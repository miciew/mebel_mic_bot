"""Повторное использование Telegram file_id без хранения внешних URL."""
from contextlib import closing
import hashlib
import logging
import sqlite3
import time
from pathlib import Path

from services.publication_media import photo_urls

logger = logging.getLogger(__name__)


def normalized_media_urls(links):
    result = set()
    for value in links:
        for link in str(value or "").splitlines():
            try:
                result.update(photo_urls({"Фото": link}))
            except ValueError:
                continue
    return result


class TelegramMediaCache:
    def __init__(self, path, *, ttl=120 * 60 * 60, clock=time.time):
        self.path, self.ttl, self.clock = Path(path), ttl, clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_media (
                bot INTEGER NOT NULL, source TEXT NOT NULL, file_id TEXT NOT NULL,
                video INTEGER NOT NULL, expires REAL NOT NULL, PRIMARY KEY(bot, source))""")
            db.execute("CREATE TABLE IF NOT EXISTS telegram_catalog_media (source TEXT PRIMARY KEY)")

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

    def forget_sources(self, urls):
        """Ссылка удалена/заменена в каталоге — сбрасываем её для всех bot_id."""
        with closing(self.connect()) as db, db:
            db.executemany("DELETE FROM telegram_media WHERE source=?",
                           [(self.key(url),) for url in urls])

    def sync_catalog(self, catalog):
        """Список хешей переживает рестарт; порядок ссылок на кеш не влияет."""
        if catalog is None or "Фото" not in catalog:
            return
        sources = {self.key(url) for url in normalized_media_urls(catalog["Фото"].fillna(""))}
        with closing(self.connect()) as db, db:
            previous = {row[0] for row in db.execute("SELECT source FROM telegram_catalog_media")}
            removed = [(key,) for key in previous - sources]
            db.executemany("DELETE FROM telegram_media WHERE source=?", removed)
            db.executemany("DELETE FROM telegram_catalog_media WHERE source=?", removed)
            db.executemany("INSERT INTO telegram_catalog_media VALUES (?)",
                           [(key,) for key in sources - previous])


class MediaCacheSession:
    """Общие чтение, запись и адресный сброс кеша для карточки и «Подробнее»."""
    def __init__(self, cache, bot_id, urls):
        self.cache = cache if isinstance(bot_id, int) else None
        self.bot_id, self.cached = bot_id, {}
        if self.cache:
            try:
                self.cached = self.cache.get(bot_id, list(urls))
            except sqlite3.Error:
                logger.warning("Кеш Telegram недоступен; используем исходные медиа")

    def remember(self, urls, messages):
        if not self.cache or not isinstance(messages, (list, tuple)):
            return
        entries = []
        for url, message in zip(urls, messages):
            if url in self.cached:
                continue  # Просмотр не продлевает TTL уже сохранённого файла.
            video = getattr(message, "video", None)
            photos = getattr(message, "photo", None)
            file_id = getattr(video or (photos[-1] if photos else None), "file_id", None)
            if isinstance(file_id, str) and file_id:
                entries.append((url, file_id, bool(video)))
        if entries:
            try:
                self.cache.remember(self.bot_id, entries)
                self.cached.update({url: (file_id, video) for url, file_id, video in entries})
            except sqlite3.Error:
                logger.warning("Не удалось обновить кеш Telegram; медиа отправлены")

    def forget(self, url):
        self.cached.pop(url, None)
        if self.cache:
            try:
                self.cache.forget(self.bot_id, [url])
            except sqlite3.Error:
                logger.warning("Не удалось очистить недействительный file_id")


def invalidate_removed_media(before, after, *, identifier=None):
    cache = get_media_cache()
    if cache:
        removed = normalized_media_urls(before) - normalized_media_urls(after)
        if removed and identifier is not None:
            from services.catalog import CATALOG_CACHE
            if CATALOG_CACHE is not None and "ID" in CATALOG_CACHE and "Фото" in CATALOG_CACHE:
                others = CATALOG_CACHE.loc[CATALOG_CACHE["ID"].astype(str).str.strip().str.casefold()
                                           != str(identifier).strip().casefold()]
                removed -= normalized_media_urls(others["Фото"].fillna(""))
        if removed:
            try:
                cache.forget_sources(removed)
            except sqlite3.Error:
                logger.warning("Не удалось очистить кеш удалённых медиа")


_cache = None


def configure_media_cache(path):
    global _cache
    _cache = TelegramMediaCache(path)
    return _cache


def get_media_cache():
    return _cache
