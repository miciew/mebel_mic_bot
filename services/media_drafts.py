"""Черновики добавления медиа в той же БД и с той же OS-блокировкой, что и товары."""
import json
import uuid
from pathlib import Path

from services.product_drafts import ProductDrafts


class MediaDrafts:
    connect = ProductDrafts.connect
    exclusive = ProductDrafts.exclusive

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS media_drafts (
                    owner INTEGER PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS media_draft_history (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, payload TEXT NOT NULL
                );
            """)

    def get(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM media_drafts WHERE owner=?", (owner,)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, owner, draft):
        with self.connect() as db:
            db.execute("INSERT INTO media_drafts VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload",
                       (owner, json.dumps(draft, ensure_ascii=False)))

    def create(self, owner, chat, identifier, catalog, product, *, mode="append"):
        previous = self.get(owner)
        if previous and previous["stage"] not in ("complete", "cancelled"):
            raise ValueError("Сначала завершите добавление медиа или отправьте /cancel.")
        draft = {"token": uuid.uuid4().hex[:16], "chat": chat, "identifier": identifier,
                 "catalog": catalog, "product": product, "stage": "collecting", "revision": 0, "media": [],
                 "mode": mode}
        with self.connect() as db:
            if previous:
                db.execute("INSERT OR IGNORE INTO media_draft_history VALUES (?,?,?)",
                           (previous["token"], owner, json.dumps(previous, ensure_ascii=False)))
            db.execute("INSERT INTO media_drafts VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload",
                       (owner, json.dumps(draft, ensure_ascii=False)))
        return draft
