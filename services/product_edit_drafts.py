"""Устойчивые черновики и история изменения параметров товара."""
import json
import uuid
from pathlib import Path

from services.product_drafts import ProductDrafts


class ProductEditDrafts:
    connect = ProductDrafts.connect
    exclusive = ProductDrafts.exclusive

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS product_edit_drafts (
                    owner INTEGER PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS product_edit_history (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, payload TEXT NOT NULL
                );
            """)

    def get(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM product_edit_drafts WHERE owner=?", (owner,)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, owner, draft):
        with self.connect() as db:
            db.execute("INSERT INTO product_edit_drafts VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload",
                       (owner, json.dumps(draft, ensure_ascii=False)))

    def create(self, owner, chat, identifier, catalog, product, *, price_field=None):
        previous = self.get(owner)
        if previous and previous["stage"] not in ("complete", "cancelled"):
            raise ValueError("Сначала завершите редактирование товара или отправьте /cancel.")
        draft = {"token": uuid.uuid4().hex[:16], "chat": chat, "identifier": identifier,
                 "catalog": catalog, "product": product, "stage": "editing", "revision": 0,
                 "changes": {}, "messages": []}
        if price_field is not None:
            draft["price_field"] = price_field
        with self.connect() as db:
            if previous:
                db.execute("INSERT OR IGNORE INTO product_edit_history VALUES (?,?,?)",
                           (previous["token"], owner, json.dumps(previous, ensure_ascii=False)))
            db.execute("INSERT INTO product_edit_drafts VALUES (?,?) ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload",
                       (owner, json.dumps(draft, ensure_ascii=False)))
        return draft
