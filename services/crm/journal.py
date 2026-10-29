"""Постоянный журнал операций и резервирование ID; один writer на файл SQLite."""
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager, closing
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from .schema import BY_KEY, ConflictError


def _default(value):
    if isinstance(value, datetime):
        return {"__crm_datetime__": value.isoformat()}
    if isinstance(value, date):
        return {"__crm_date__": value.isoformat()}
    raise TypeError("Неподдерживаемый тип CRM")


def _object(value):
    if set(value) == {"__crm_datetime__"}:
        return datetime.fromisoformat(value["__crm_datetime__"])
    if set(value) == {"__crm_date__"}:
        return date.fromisoformat(value["__crm_date__"])
    return value


def dumps(value):
    return json.dumps(value, default=_default, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def loads(value):
    return json.loads(value, object_hook=_object)


def validate_token(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        raise ValueError("Некорректный ключ операции CRM")


class OperationJournal:
    def __init__(self, path, spreadsheet_id):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.spreadsheet_id = spreadsheet_id
        with self.writer() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS crm_operations (
                spreadsheet TEXT NOT NULL, token TEXT NOT NULL, digest TEXT NOT NULL,
                payload TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL, completed_at TEXT,
                PRIMARY KEY (spreadsheet, token))""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(crm_operations)")}
            for column in ("requests", "dispatched_at"):
                if column not in columns:
                    db.execute(f"ALTER TABLE crm_operations ADD COLUMN {column} TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS crm_identifiers (
                spreadsheet TEXT NOT NULL, token TEXT NOT NULL, entity TEXT NOT NULL, slot TEXT NOT NULL,
                identifier TEXT NOT NULL UNIQUE, PRIMARY KEY (spreadsheet, token, entity, slot))""")

    @contextmanager
    def writer(self):
        # Короткие транзакции журнала отдельно от межпроцессной блокировки API.
        with closing(sqlite3.connect(self.path, timeout=55)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def exclusive(self):
        # Отдельный lock-файл позволяет зафиксировать dispatch ДО HTTP, сохраняя
        # межпроцессную блокировку на всё время чтения/записи/проверки.
        with closing(sqlite3.connect(str(self.path) + ".writer", timeout=55)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield
            finally:
                db.rollback()

    def identifier(self, table, token, slot="0"):
        validate_token(token)
        spec = BY_KEY[table]
        if table == "history":
            raise ValueError("ID истории создаёт repository")
        with self.writer() as db:
            row = db.execute("SELECT identifier FROM crm_identifiers WHERE spreadsheet=? AND token=? AND entity=? AND slot=?",
                             (self.spreadsheet_id, token, table, str(slot))).fetchone()
            if row:
                return row[0]
            # UUID не зависит ни от номера строки, ни от локального счётчика.
            year = f"-{datetime.now(timezone.utc).year}" if table == "orders" else ""
            identifier = f"{spec.prefix}{year}-{uuid4().hex.upper()}"
            db.execute("INSERT INTO crm_identifiers VALUES (?, ?, ?, ?, ?)",
                       (self.spreadsheet_id, token, table, str(slot), identifier))
            return identifier

    def prepare(self, token, payload):
        validate_token(token)
        packed = dumps(payload)
        digest = hashlib.sha256(packed.encode("utf-8")).hexdigest()
        with self.writer() as db:
            previous = self.find(db, token)
            if previous:
                if previous["digest"] != digest:
                    raise ConflictError("Ключ CRM уже использован для другой операции")
                return
            db.execute("INSERT INTO crm_operations (spreadsheet, token, digest, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                       (self.spreadsheet_id, token, digest, packed, datetime.now(timezone.utc).isoformat()))

    def find(self, db, token):
        return db.execute("SELECT * FROM crm_operations WHERE spreadsheet=? AND token=?",
                          (self.spreadsheet_id, token)).fetchone()

    def payload(self, token):
        validate_token(token)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = self.find(db, token)
            if row is None:
                raise ConflictError("Операция CRM не найдена")
            return loads(row["payload"])

    def complete(self, db, token, result):
        db.execute("UPDATE crm_operations SET result=?, completed_at=? WHERE spreadsheet=? AND token=?",
                   (dumps(result), datetime.now(timezone.utc).isoformat(), self.spreadsheet_id, token))

    def dispatched(self, token, requests, at):
        with self.writer() as db:
            db.execute("UPDATE crm_operations SET requests=?, dispatched_at=? WHERE spreadsheet=? AND token=?",
                       (dumps(requests), at.isoformat(), self.spreadsheet_id, token))

    def state(self, token):
        validate_token(token)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = self.find(db, token)
            return dict(row) if row else None

    def other_pending(self, token):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("""SELECT 1 FROM crm_operations WHERE spreadsheet=? AND token<>?
                AND requests IS NOT NULL AND result IS NULL LIMIT 1""", (self.spreadsheet_id, token)).fetchone() is not None

    def finish(self, token, result):
        with self.writer() as db:
            self.complete(db, token, result)
