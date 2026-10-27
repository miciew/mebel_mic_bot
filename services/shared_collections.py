"""Постоянные публичные подборки по случайной ссылке, без данных владельца."""
import json
import secrets
import time


DEFAULT_TITLE = "Подборка мебели"


def title_text(value):
    value = " ".join(str(value or "").split())
    if not value or len(value) > 80:
        raise ValueError("Название должно содержать от 1 до 80 символов.")
    return value


class SharedCollectionStore:
    def __init__(self, favorites):
        self.favorites = favorites
        with favorites.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS shared_collections (
                    token TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, title TEXT NOT NULL,
                    created_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
                    draft_token TEXT NOT NULL, UNIQUE(owner_id, draft_token)
                );
                CREATE INDEX IF NOT EXISTS shared_collections_owner
                    ON shared_collections(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS shared_collection_items (
                    token TEXT NOT NULL, position INTEGER NOT NULL, product_id TEXT NOT NULL,
                    product_key TEXT NOT NULL, PRIMARY KEY(token, position), UNIQUE(token, product_key)
                );
                CREATE TABLE IF NOT EXISTS collection_drafts (
                    owner_id INTEGER PRIMARY KEY, token TEXT NOT NULL, identifiers TEXT NOT NULL,
                    selected TEXT NOT NULL, title TEXT NOT NULL, completed_token TEXT
                );
                CREATE TABLE IF NOT EXISTS collection_prompts (
                    owner_id INTEGER NOT NULL, message_id INTEGER NOT NULL, kind TEXT NOT NULL,
                    target TEXT NOT NULL, active INTEGER NOT NULL, created_at INTEGER NOT NULL,
                    PRIMARY KEY(owner_id, message_id)
                );
            """)

    @staticmethod
    def _draft(db, owner, token=None):
        row = db.execute("""SELECT token, identifiers, selected, title, completed_token
            FROM collection_drafts WHERE owner_id=?""", (owner,)).fetchone()
        if row is None or token is not None and row[0] != token:
            raise ValueError("Выбор товаров устарел. Откройте «Поделиться подборкой» заново.")
        return {"token": row[0], "identifiers": json.loads(row[1]), "selected": json.loads(row[2]),
                "title": row[3], "completed_token": row[4]}

    @staticmethod
    def _owned(db, owner, token):
        row = db.execute("""SELECT token, title, revoked FROM shared_collections
            WHERE owner_id=? AND token=?""", (owner, token)).fetchone()
        if row is None:
            raise ValueError("Подборка не найдена в вашем списке.")
        return {"token": row[0], "title": row[1], "revoked": bool(row[2])}

    def begin(self, owner):
        if type(owner) is not int or owner <= 0:
            raise ValueError("Нужен Telegram ID клиента")
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            identifiers = [row[0] for row in db.execute("""SELECT product_id FROM favorites
                WHERE user_id=? ORDER BY added_at DESC, product_key""", (owner,))]
            if not identifiers:
                raise ValueError("Сначала добавьте товары в избранное, затем выберите их для подборки.")
            token = secrets.token_urlsafe(9)
            db.execute("""INSERT INTO collection_drafts VALUES (?, ?, ?, '[]', ?, NULL)
                ON CONFLICT(owner_id) DO UPDATE SET token=excluded.token, identifiers=excluded.identifiers,
                    selected='[]', title=excluded.title, completed_token=NULL""",
                       (owner, token, json.dumps(identifiers, ensure_ascii=False), DEFAULT_TITLE))
            db.execute("UPDATE collection_prompts SET active=0 WHERE owner_id=?", (owner,))
            return self._draft(db, owner, token)

    def draft(self, owner, token):
        with self.favorites.connect() as db:
            return self._draft(db, owner, token)

    def select(self, owner, token, index=None, selected=True):
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = self._draft(db, owner, token)
            if draft["completed_token"]:
                raise ValueError("Подборка уже создана. Начните новый выбор товаров.")
            if index is None:
                keys = [identifier.casefold() for identifier in draft["identifiers"]] if selected else []
            else:
                if not 0 <= index < len(draft["identifiers"]):
                    raise ValueError("Товар отсутствует в этом списке.")
                key = draft["identifiers"][index].casefold()
                keys = [value for value in draft["selected"] if value != key]
                if selected:
                    keys.append(key)
            db.execute("UPDATE collection_drafts SET selected=? WHERE owner_id=? AND token=?",
                       (json.dumps(keys, ensure_ascii=False), owner, token))
            return self._draft(db, owner, token)

    def publish(self, owner, token):
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            draft = self._draft(db, owner, token)
            if draft["completed_token"]:
                return self._owned(db, owner, draft["completed_token"])
            selected = set(draft["selected"])
            if not selected:
                raise ValueError("Выберите хотя бы один товар.")
            available = {row[0] for row in db.execute("SELECT product_key FROM favorites WHERE user_id=?", (owner,))}
            if not selected.issubset(available):
                raise ValueError("Избранное изменилось. Начните выбор товаров заново.")
            identifiers = [identifier for identifier in draft["identifiers"] if identifier.casefold() in selected]
            shared_token = secrets.token_urlsafe(18)
            db.execute("""INSERT INTO shared_collections
                (token, owner_id, title, created_at, draft_token) VALUES (?, ?, ?, ?, ?)""",
                       (shared_token, owner, draft["title"], time.time_ns(), token))
            db.executemany("INSERT INTO shared_collection_items VALUES (?, ?, ?, ?)",
                           [(shared_token, index, identifier, identifier.casefold())
                            for index, identifier in enumerate(identifiers)])
            db.execute("UPDATE collection_drafts SET completed_token=? WHERE owner_id=? AND token=?",
                       (shared_token, owner, token))
            db.execute("UPDATE collection_prompts SET active=0 WHERE owner_id=?", (owner,))
            return self._owned(db, owner, shared_token)

    def public(self, token):
        with self.favorites.connect() as db:
            row = db.execute("SELECT title FROM shared_collections WHERE token=? AND revoked=0", (token,)).fetchone()
            if row is None:
                raise ValueError("Подборка недоступна: ссылка неверна или отключена владельцем.")
            identifiers = [item[0] for item in db.execute("""SELECT product_id FROM shared_collection_items
                WHERE token=? ORDER BY position""", (token,))]
            return {"token": token, "title": row[0], "identifiers": identifiers}

    def owned(self, owner, token):
        with self.favorites.connect() as db:
            return self._owned(db, owner, token)

    def list_owned(self, owner, page=0, page_size=8):
        with self.favorites.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM shared_collections WHERE owner_id=?", (owner,)).fetchone()[0]
            page = min(max(page, 0), max(0, (total - 1) // page_size))
            rows = db.execute("""SELECT token, title, revoked FROM shared_collections WHERE owner_id=?
                ORDER BY created_at DESC, token LIMIT ? OFFSET ?""", (owner, page_size, page * page_size)).fetchall()
            return [{"token": row[0], "title": row[1], "revoked": bool(row[2])} for row in rows], total, page

    def revoke(self, owner, token):
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._owned(db, owner, token)
            db.execute("UPDATE shared_collections SET revoked=1 WHERE owner_id=? AND token=?", (owner, token))

    def enable(self, owner, token):
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._owned(db, owner, token)
            db.execute("UPDATE shared_collections SET revoked=0 WHERE owner_id=? AND token=?", (owner, token))

    def delete(self, owner, token):
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._owned(db, owner, token)
            db.execute("DELETE FROM shared_collection_items WHERE token=?", (token,))
            db.execute("DELETE FROM collection_drafts WHERE owner_id=? AND completed_token=?", (owner, token))
            db.execute("""UPDATE collection_prompts SET active=0
                WHERE owner_id=? AND kind='rename' AND target=?""", (owner, token))
            db.execute("DELETE FROM shared_collections WHERE owner_id=? AND token=?", (owner, token))

    def register_prompt(self, owner, message_id, kind, target):
        if kind not in ("draft", "rename"):
            raise ValueError("Неизвестное действие с названием.")
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if kind == "draft":
                draft = self._draft(db, owner, target)
                if draft["completed_token"]:
                    raise ValueError("Подборка уже создана; переименуйте её в «Моих подборках».")
            else:
                self._owned(db, owner, target)
            db.execute("UPDATE collection_prompts SET active=0 WHERE owner_id=?", (owner,))
            db.execute("INSERT INTO collection_prompts VALUES (?, ?, ?, ?, 1, ?)",
                       (owner, message_id, kind, target, time.time()))
            db.execute("DELETE FROM collection_prompts WHERE created_at<?", (time.time() - 30 * 86400,))

    def prompt(self, owner, message_id):
        with self.favorites.connect() as db:
            row = db.execute("SELECT kind, target, active FROM collection_prompts WHERE owner_id=? AND message_id=?",
                             (owner, message_id)).fetchone()
            return {"kind": row[0], "target": row[1], "active": bool(row[2])} if row else None

    def apply_title(self, owner, message_id, value):
        title = title_text(value)
        with self.favorites.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT kind, target, active FROM collection_prompts WHERE owner_id=? AND message_id=?",
                             (owner, message_id)).fetchone()
            if not row or not row[2]:
                raise ValueError("Запрос названия устарел. Откройте подборку заново.")
            kind, target = row[:2]
            if kind == "draft":
                draft = self._draft(db, owner, target)
                if draft["completed_token"]:
                    raise ValueError("Подборка уже создана. Переименуйте её в «Моих подборках».")
                db.execute("UPDATE collection_drafts SET title=? WHERE owner_id=? AND token=?", (title, owner, target))
            else:
                self._owned(db, owner, target)
                db.execute("UPDATE shared_collections SET title=? WHERE owner_id=? AND token=?", (title, owner, target))
            db.execute("UPDATE collection_prompts SET active=0 WHERE owner_id=? AND message_id=?", (owner, message_id))
            return kind, target

    def cancel(self, owner):
        with self.favorites.connect() as db:
            db.execute("DELETE FROM collection_drafts WHERE owner_id=?", (owner,))
            db.execute("UPDATE collection_prompts SET active=0 WHERE owner_id=?", (owner,))
