"""Журнал отправок и уведомлений. Соединения закрываются после каждой операции."""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class PublicationStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    product_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                    complete INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS steps (
                    product_id TEXT NOT NULL, channel_id INTEGER NOT NULL,
                    step INTEGER NOT NULL, state TEXT NOT NULL,
                    messages TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY(product_id, channel_id, step)
                );
                CREATE TABLE IF NOT EXISTS notices (
                    id TEXT PRIMARY KEY, text TEXT NOT NULL,
                    sent INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS notice_deliveries (
                    notice_id TEXT NOT NULL, recipient INTEGER NOT NULL,
                    sent INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(notice_id, recipient)
                );
                CREATE TABLE IF NOT EXISTS publication_history (
                    id INTEGER PRIMARY KEY, product_id TEXT NOT NULL,
                    job TEXT NOT NULL, steps TEXT NOT NULL,
                    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS republish_drafts (
                    token TEXT PRIMARY KEY, payload TEXT NOT NULL,
                    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS publication_link_views (
                    token TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS publication_link_edits (
                    owner_id INTEGER PRIMARY KEY, product_id TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE, expires REAL NOT NULL
                );
            """)
            if "sent_at" not in {row[1] for row in db.execute("PRAGMA table_info(steps)")}:
                db.execute("ALTER TABLE steps ADD COLUMN sent_at TEXT")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def exclusive(self):
        """OS освобождает блокировку после завершения/падения процесса."""
        import os
        handle = open(str(self.path) + ".lock", "a+b")
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                if not handle.read(1):
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise RuntimeError("Публикация уже выполняется другим процессом") from None
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise RuntimeError("Публикация уже выполняется другим процессом") from None
            acquired = True
            yield
        finally:
            if acquired:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def job(self, identifier):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE product_id=?", (identifier,)).fetchone()
            return dict(row, payload=json.loads(row["payload"])) if row else None

    def save_job(self, identifier, payload):
        with self.connect() as db:
            db.execute("INSERT INTO jobs(product_id,payload) VALUES (?,?)",
                       (identifier, json.dumps(payload, ensure_ascii=False)))

    def pending(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT product_id FROM jobs WHERE complete=0 ORDER BY rowid")]

    def create_republish_draft(self, payload):
        token = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("DELETE FROM republish_drafts WHERE expires < ?", (time.time(),))
            db.execute("INSERT INTO republish_drafts(token,payload,expires) VALUES (?,?,?)",
                       (token, json.dumps(payload, ensure_ascii=False), time.time() + 600))
        return token

    def republish_draft(self, token):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM republish_drafts WHERE token=? AND used=0 AND expires>?",
                             (token, time.time())).fetchone()
            if row is None:
                raise ValueError("Подтверждение истекло, отменено или уже использовано. Выполните /republish заново.")
            return json.loads(row[0])

    def select_republish(self, token, selection):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            payload = self.republish_draft(token)
            if selection != "all" and not (selection.isdigit() and int(selection) < len(payload["channels"])):
                raise ValueError("Канал не найден")
            payload["selection"] = selection
            db.execute("UPDATE republish_drafts SET payload=? WHERE token=?",
                       (json.dumps(payload, ensure_ascii=False), token))
            return payload

    def cancel_republish(self, token):
        with self.connect() as db:
            db.execute("UPDATE republish_drafts SET used=1 WHERE token=?", (token,))

    def replace_for_republish(self, identifier, payload, token):
        """Архивирование истории и расходование подтверждения — одна транзакция."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("UPDATE republish_drafts SET used=1 WHERE token=? AND used=0 AND expires>?",
                                 (token, time.time())).rowcount
            if changed != 1:
                raise ValueError("Подтверждение уже использовано или истекло")
            old = db.execute("SELECT * FROM jobs WHERE product_id=?", (identifier,)).fetchone()
            if not old or not old["complete"]:
                raise ValueError("Сначала завершите текущее задание через /publish")
            steps = [dict(row) for row in db.execute("SELECT * FROM steps WHERE product_id=?", (identifier,))]
            db.execute("INSERT INTO publication_history(product_id,job,steps) VALUES (?,?,?)",
                       (identifier, json.dumps(dict(old), ensure_ascii=False), json.dumps(steps)))
            db.execute("DELETE FROM steps WHERE product_id=?", (identifier,))
            db.execute("UPDATE jobs SET payload=?,complete=0,created_at=CURRENT_TIMESTAMP WHERE product_id=?",
                       (json.dumps(payload, ensure_ascii=False), identifier))

    def finish(self, identifier):
        with self.connect() as db:
            db.execute("UPDATE jobs SET complete=1 WHERE product_id=?", (identifier,))

    def update_payload(self, identifier, payload):
        with self.connect() as db:
            db.execute("UPDATE jobs SET payload=? WHERE product_id=?",
                       (json.dumps(payload, ensure_ascii=False), identifier))

    def create_link_view(self, owner, identifier, links):
        token = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("DELETE FROM publication_link_views WHERE expires < ?", (time.time(),))
            db.execute("INSERT INTO publication_link_views VALUES (?,?,?)", (token, json.dumps(
                {"owner": owner, "identifier": identifier, "links": links}, ensure_ascii=False), time.time() + 1800))
        return token

    def link_view(self, token, owner):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM publication_link_views WHERE token=? AND expires>?",
                             (token, time.time())).fetchone()
            if row is None or json.loads(row[0])["owner"] != owner:
                raise ValueError("Список ссылок устарел или принадлежит другому администратору. Откройте его заново.")
            return json.loads(row[0])

    def create_publication_link_edit(self, owner, identifier):
        token = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO publication_link_edits(owner_id,product_id,token,expires) VALUES (?,?,?,?) "
                       "ON CONFLICT(owner_id) DO UPDATE SET product_id=excluded.product_id, "
                       "token=excluded.token, expires=excluded.expires",
                       (owner, identifier, token, time.time() + 900))
        return token

    def publication_link_edit(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT product_id,token FROM publication_link_edits "
                             "WHERE owner_id=? AND expires>?", (owner, time.time())).fetchone()
            return dict(row) if row else None

    def finish_publication_link_edit(self, owner, token):
        with self.connect() as db:
            return db.execute("DELETE FROM publication_link_edits WHERE owner_id=? AND token=?",
                              (owner, token)).rowcount == 1

    def step(self, identifier, channel, index):
        with self.connect() as db:
            row = db.execute("SELECT * FROM steps WHERE product_id=? AND channel_id=? AND step=?",
                             (identifier, channel, index)).fetchone()
            return dict(row, messages=json.loads(row["messages"])) if row else None

    def set_step(self, identifier, channel, index, state, messages=()):
        with self.connect() as db:
            db.execute("INSERT INTO steps(product_id,channel_id,step,state,messages,sent_at) "
                       "VALUES (?,?,?,?,?,?) ON CONFLICT(product_id,channel_id,step) "
                       "DO UPDATE SET state=excluded.state, messages=excluded.messages, "
                       "sent_at=CASE WHEN excluded.state='sending' THEN excluded.sent_at ELSE steps.sent_at END",
                       (identifier, channel, index, state, json.dumps(list(messages)),
                        time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) if state == "sending" else None))

    def notice(self, key, text, recipients=()):
        with self.connect() as db:
            inserted = db.execute("INSERT OR IGNORE INTO notices(id,text) VALUES (?,?)", (key, text)).rowcount
            if inserted:
                db.executemany("INSERT INTO notice_deliveries(notice_id,recipient) VALUES (?,?)",
                               [(key, recipient) for recipient in recipients])

    def pending_recipients(self, key, admins):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            notice = db.execute("SELECT sent FROM notices WHERE id=?", (key,)).fetchone()
            if notice is None or notice[0]:
                return []
            rows = db.execute("SELECT recipient,sent FROM notice_deliveries WHERE notice_id=?", (key,)).fetchall()
            if not rows:
                # Миграция только старых НЕотправленных уведомлений.
                db.executemany("INSERT INTO notice_deliveries(notice_id,recipient) VALUES (?,?)",
                               [(key, recipient) for recipient in admins])
                return list(admins)
            return [row[0] for row in rows if not row[1] and row[0] in admins]

    def recipient_sent(self, key, recipient):
        with self.connect() as db:
            db.execute("UPDATE notice_deliveries SET sent=1 WHERE notice_id=? AND recipient=?", (key, recipient))

    def notices(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM notices WHERE sent=0 ORDER BY rowid")]

    def notice_sent(self, key):
        with self.connect() as db:
            db.execute("UPDATE notices SET sent=1 WHERE id=?", (key,))
