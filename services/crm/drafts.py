"""Постоянные черновики CRM, режим админки и подтверждения выхода/отмены."""
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path
from uuid import uuid4

from services.publication_store import PublicationStore
from .journal import dumps, loads

FINISHED = ("complete", "cancelled")
KINDS = frozenset(("create_customer", "edit_customer", "create_order", "edit_order",
                   "add_payment", "refund", "edit_schedule", "delivery"))


class DraftError(ValueError):
    pass


class WorkflowBusy(DraftError):
    pass


class _OwnerLock:
    exclusive = PublicationStore.exclusive

    def __init__(self, path):
        self.path = path


class CRMDrafts:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS crm_drafts (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    kind TEXT NOT NULL, stage TEXT NOT NULL, revision INTEGER NOT NULL,
                    payload TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS crm_one_active_draft ON crm_drafts(owner)
                    WHERE stage NOT IN ('complete', 'cancelled');
                CREATE TABLE IF NOT EXISTS admin_sessions (
                    owner INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, mode TEXT NOT NULL,
                    token TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_prompts (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    session_token TEXT NOT NULL, purpose TEXT NOT NULL, target TEXT NOT NULL,
                    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS admin_views (
                    token TEXT PRIMARY KEY, owner INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    session_token TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL,
                    expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_inputs (
                    owner INTEGER PRIMARY KEY, token TEXT NOT NULL);
            """)

    @staticmethod
    def identity(owner, chat_id):
        if type(owner) is not int or owner <= 0 or type(chat_id) is not int or owner != chat_id:
            raise DraftError("Операция доступна только в личном чате владельца")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @contextmanager
    def owner_lock(self, owner):
        self.identity(owner, owner)
        lock = _OwnerLock(str(self.path) + f".owner-{owner}").exclusive()
        try:
            lock.__enter__()
        except (RuntimeError, OSError):
            raise WorkflowBusy("Операция уже выполняется. Дождитесь завершения.") from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    def known(self, owner):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM admin_sessions WHERE owner=? UNION ALL SELECT 1 FROM crm_drafts WHERE owner=? LIMIT 1",
                              (owner, owner)).fetchone() is not None

    def session(self, owner, chat_id):
        self.identity(owner, chat_id)
        with self.connect() as db:
            row = db.execute("SELECT * FROM admin_sessions WHERE owner=?", (owner,)).fetchone()
            if row and (row["chat_id"] != chat_id or row["mode"] not in ("client", "admin")):
                raise DraftError("Состояние административного режима требует проверки")
            return dict(row) if row else {"owner": owner, "chat_id": chat_id, "mode": "client", "token": ""}

    def set_mode(self, owner, chat_id, mode):
        self.identity(owner, chat_id)
        if mode not in ("client", "admin"):
            raise DraftError("Неизвестный режим")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM admin_sessions WHERE owner=?", (owner,)).fetchone()
            if row and row["mode"] == mode and row["chat_id"] == chat_id:
                return dict(row)
            token = uuid4().hex[:16]
            db.execute("INSERT INTO admin_sessions VALUES (?, ?, ?, ?) ON CONFLICT(owner) DO UPDATE SET chat_id=excluded.chat_id, mode=excluded.mode, token=excluded.token",
                       (owner, chat_id, mode, token))
            return {"owner": owner, "chat_id": chat_id, "mode": mode, "token": token}

    @staticmethod
    def _draft(row):
        return dict(row, payload=loads(row["payload"])) if row else None

    def active(self, owner, chat_id):
        self.identity(owner, chat_id)
        with self.connect() as db:
            row = db.execute("SELECT * FROM crm_drafts WHERE owner=? AND stage NOT IN ('complete','cancelled')", (owner,)).fetchone()
            if row and row["chat_id"] != chat_id:
                raise DraftError("Черновик связан с другим чатом. Требуется проверка администратора.")
            return self._draft(row)

    def get(self, owner, chat_id, token):
        self.identity(owner, chat_id)
        with self.connect() as db:
            row = db.execute("SELECT * FROM crm_drafts WHERE token=? AND owner=? AND chat_id=?", (token, owner, chat_id)).fetchone()
            if row is None:
                raise DraftError("Черновик недоступен или устарел")
            return self._draft(row)

    def create(self, owner, chat_id, kind, payload=None, *, stage="editing"):
        self.identity(owner, chat_id)
        if kind not in KINDS or not stage or stage in FINISHED:
            raise DraftError("Неизвестный сценарий или этап")
        now, token = self.clock(), uuid4().hex[:16]
        with self.connect() as db:
            try:
                db.execute("INSERT INTO crm_drafts VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
                           (token, owner, chat_id, kind, stage, dumps(payload or {}), now, now))
            except sqlite3.IntegrityError:
                raise DraftError("У вас уже есть незавершённая операция") from None
        return self.get(owner, chat_id, token)

    def save(self, owner, chat_id, token, revision, payload, *, stage):
        self.identity(owner, chat_id)
        if type(revision) is not int or revision < 0 or not isinstance(stage, str) or not stage:
            raise DraftError("Некорректная версия черновика")
        with self.connect() as db:
            changed = db.execute("""UPDATE crm_drafts SET payload=?, stage=?, revision=revision+1, updated_at=?
                WHERE token=? AND owner=? AND chat_id=? AND revision=? AND stage NOT IN ('complete','cancelled')""",
                (dumps(payload), stage, self.clock(), token, owner, chat_id, revision)).rowcount
            if changed != 1:
                raise DraftError("Черновик изменился или уже завершён. Продолжите актуальную операцию.")
        return self.get(owner, chat_id, token)

    def cancel(self, owner, chat_id, token, revision):
        draft = self.get(owner, chat_id, token)
        if draft["stage"] in ("saving", "committing", "recovering"):
            raise DraftError("Сначала проверьте результат сохранения. Черновик остаётся доступен.")
        return self.save(owner, chat_id, token, revision, draft["payload"], stage="cancelled")

    def prompt(self, owner, chat_id, purpose, target, *, lifetime=900):
        session = self.session(owner, chat_id)
        if session["mode"] != "admin" or purpose not in ("guard", "exit"):
            raise DraftError("Откройте административное меню заново")
        token = uuid4().hex[:16]
        with self.connect() as db:
            db.execute("DELETE FROM admin_prompts WHERE expires<=? OR used=1", (self.clock(),))
            db.execute("INSERT INTO admin_prompts VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                       (token, owner, chat_id, session["token"], purpose, dumps(target), self.clock() + lifetime))
        return token

    def get_prompt(self, owner, chat_id, token):
        session = self.session(owner, chat_id)
        with self.connect() as db:
            row = db.execute("""SELECT * FROM admin_prompts WHERE token=? AND owner=? AND chat_id=?
                AND session_token=? AND used=0 AND expires>?""", (token, owner, chat_id, session["token"], self.clock())).fetchone()
            if row is None or session["mode"] != "admin":
                raise DraftError("Эта кнопка устарела. Откройте админку заново.")
            return dict(row, target=loads(row["target"]))

    def consume_prompt(self, owner, chat_id, token):
        prompt = self.get_prompt(owner, chat_id, token)
        with self.connect() as db:
            if db.execute("UPDATE admin_prompts SET used=1 WHERE token=? AND owner=? AND used=0", (token, owner)).rowcount != 1:
                raise DraftError("Эта кнопка уже использована")
        return prompt

    def view(self, owner, chat_id, action, payload=None, *, input_mode=False, lifetime=3600):
        session = self.session(owner, chat_id)
        if session["mode"] != "admin":
            raise DraftError("Сначала откройте админку")
        token = uuid4().hex[:16]
        with self.connect() as db:
            db.execute("DELETE FROM admin_views WHERE expires<=?", (self.clock(),))
            db.execute("INSERT INTO admin_views VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (token, owner, chat_id, session["token"], action, dumps(payload or {}), self.clock() + lifetime))
            if input_mode:
                db.execute("INSERT INTO admin_inputs VALUES (?, ?) ON CONFLICT(owner) DO UPDATE SET token=excluded.token", (owner, token))
        return token

    def get_view(self, owner, chat_id, token):
        session = self.session(owner, chat_id)
        with self.connect() as db:
            row = db.execute("""SELECT * FROM admin_views WHERE token=? AND owner=? AND chat_id=?
                AND session_token=? AND expires>?""", (token, owner, chat_id, session["token"], self.clock())).fetchone()
        if row is None or session["mode"] != "admin":
            raise DraftError("Эта кнопка устарела. Откройте раздел «Клиенты» заново.")
        return dict(row, payload=loads(row["payload"]))

    def input(self, owner, chat_id):
        self.identity(owner, chat_id)
        with self.connect() as db:
            row = db.execute("SELECT token FROM admin_inputs WHERE owner=?", (owner,)).fetchone()
        if row:
            try:
                return self.get_view(owner, chat_id, row["token"])
            except DraftError:
                self.clear_input(owner, chat_id)
        return None

    def clear_input(self, owner, chat_id):
        self.identity(owner, chat_id)
        with self.connect() as db:
            db.execute("DELETE FROM admin_inputs WHERE owner=?", (owner,))
