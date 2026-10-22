"""Устойчивые черновики и резервирование подготовленных ID."""
import json
import sqlite3
import uuid
from pathlib import Path
from contextlib import contextmanager

from services.publication_store import PublicationStore


class ProductDrafts:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS product_drafts (
                    owner INTEGER PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS product_reservations (
                    catalog TEXT NOT NULL, identifier TEXT NOT NULL, token TEXT NOT NULL,
                    PRIMARY KEY(catalog, identifier)
                );
                CREATE TABLE IF NOT EXISTS product_draft_history (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, payload TEXT NOT NULL
                );
            """)

    connect = PublicationStore.connect

    @contextmanager
    def exclusive(self):
        try:
            with PublicationStore.exclusive(self):
                yield
        except RuntimeError as error:
            if "другим процессом" in str(error):
                raise ValueError("Добавление товара уже выполняется другим процессом") from None
            raise

    def get(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM product_drafts WHERE owner=?", (owner,)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, owner, draft):
        with self.connect() as db:
            db.execute("INSERT INTO product_drafts VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload",
                       (owner, json.dumps(draft, ensure_ascii=False)))

    def create(self, owner, chat):
        previous = self.get(owner)
        if previous:
            if previous["stage"] not in ("complete", "cancelled"):
                raise ValueError("Сначала завершите текущий черновик")
            with self.connect() as db:
                db.execute("INSERT OR IGNORE INTO product_draft_history VALUES (?,?,?)",
                           (previous["token"], owner, json.dumps(previous, ensure_ascii=False)))
        draft = {"token": uuid.uuid4().hex[:16], "chat": chat, "stage": "collecting",
                 "revision": 0, "messages": [], "media": [], "product": {}, "duplicates": []}
        self.put(owner, draft)
        return draft

    def reservations(self, catalog):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT identifier FROM product_reservations WHERE catalog=?", (catalog,))]

    def reserve(self, owner, draft, catalog, identifier):
        # Резерв и состояние черновика фиксируются одной транзакцией.
        draft.update(identifier=identifier, catalog=catalog, stage="saving")
        with self.connect() as db:
            db.execute("INSERT INTO product_reservations VALUES (?,?,?)", (catalog, identifier, draft["token"]))
            db.execute("UPDATE product_drafts SET payload=? WHERE owner=?",
                       (json.dumps(draft, ensure_ascii=False), owner))
