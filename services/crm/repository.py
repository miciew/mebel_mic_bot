"""Контракт CRM и Google Sheets backend. Здесь нет правил оплаты или Telegram UX."""
import copy
import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Protocol

from .journal import OperationJournal, dumps, loads, validate_token
from .mapping import encode, read_rows, number_format
from .migrations import cell_request
from .schema import (BY_KEY, TABLES, CRMError, IntegrityError, ConflictError, PendingOperationError,
                     header_map, schema_version, validate_structure)
from .sheets import SheetsTransport, read_workbook


@dataclass(frozen=True)
class Mutation:
    table: str
    identifier: str
    changes: dict
    # None означает создание; изменение требует исходного полного снимка записи.
    expected: dict | None = None


@dataclass(frozen=True)
class AuditEntry:
    at: datetime
    actor_id: int
    actor_name: str
    object_type: str
    object_id: str
    action: str
    field: str = ""
    old_value: str = ""
    new_value: str = ""
    comment: str = ""

    def record(self, identifier):
        if (type(self.actor_id) is not int or self.actor_id <= 0 or not self.actor_name.strip()
                or not self.object_type or not self.object_id or not self.action):
            raise IntegrityError("Неполная идентичность или действие аудита CRM")
        value = asdict(self)
        value["event_id"] = identifier
        if self.field in ("Серия паспорта", "Номер паспорта", "passport_series", "passport_number"):
            value.update(old_value="изменено", new_value="изменено")
        return value


@dataclass(frozen=True)
class Operation:
    token: str
    mutations: tuple[Mutation, ...]
    audit: tuple[AuditEntry, ...]
    base_revision: str | None = None

    def payload(self):
        return asdict(self)

    @classmethod
    def restore(cls, payload):
        return cls(payload["token"], tuple(Mutation(**m) for m in payload["mutations"]),
                   tuple(AuditEntry(**a) for a in payload["audit"]), payload.get("base_revision"))


@dataclass
class CRMHealth:
    available: bool = False
    schema_version: int | None = None
    last_read: datetime | None = None
    last_write: datetime | None = None
    last_error: str | None = None


@dataclass
class Snapshot:
    records: dict[str, dict[str, dict]]
    revision: str = ""
    # Физические координаты принадлежат только адаптеру, services получают records.
    positions: dict = field(default_factory=dict, repr=False)
    structure: dict = field(default_factory=dict, repr=False)
    values: dict = field(default_factory=dict, repr=False)


class CRMRepository(Protocol):
    health: CRMHealth

    def check(self) -> bool: ...
    def read(self) -> Snapshot: ...
    def identifier(self, table: str, token: str, slot: str = "0") -> str: ...
    def commit(self, operation: Operation) -> dict: ...
    def retry(self, token: str) -> dict: ...
    def operation_state(self, token: str) -> dict | None: ...
    def close(self) -> None: ...


def check_integrity(records, product_ids=None):
    customers, orders = records["customers"], records["orders"]
    phones = set()
    for customer in customers.values():
        phone = customer.get("phone")
        if phone:
            if phone in phones:
                raise IntegrityError("Основной телефон клиента должен быть уникален")
            phones.add(phone)
        guarantor = customer["guarantor_id"]
        if guarantor and (guarantor == customer["customer_id"] or guarantor not in customers):
            raise IntegrityError("Некорректная связь поручителя")
    for order in orders.values():
        if order["customer_id"] not in customers:
            raise IntegrityError("Клиент заказа не существует")
    for table in ("items", "schedule", "payments"):
        for record in records[table].values():
            if record["order_id"] not in orders:
                raise IntegrityError("Заказ связанной записи не существует")
    for item in records["items"].values():
        product = item["product_id"]
        if item["item_type"] == "Ручная":
            if product:
                raise IntegrityError("У ручной позиции не должно быть product_id")
        elif not product or item["item_type"] != "Каталожная":
            raise IntegrityError("Некорректная связь позиции с каталогом")
        elif product_ids is not None and product not in product_ids:
            raise IntegrityError("Товар позиции отсутствует в каталоге")


class GoogleSheetsCRMRepository:
    def operation_state(self, token):
        return self.journal.state(token)

    def __init__(self, transport: SheetsTransport, journal: OperationJournal, *, clock=None):
        if transport.spreadsheet_id != journal.spreadsheet_id:
            raise ValueError("Журнал CRM принадлежит другой таблице")
        self.transport, self.journal = transport, journal
        self.health = CRMHealth()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _failed(self, error):
        self.health.available = False
        self.health.last_error = type(error).__name__

    def check(self):
        try:
            self.read()
            return True
        except Exception as error:
            self._failed(error)
            return False

    def read(self):
        try:
            structure, values = read_workbook(self.transport)
            self.health.schema_version = schema_version(structure)
            validate_structure(structure, values)
            zone = structure.get("properties", {}).get("timeZone", "Europe/Moscow")
            records, positions = {}, {}
            for table in TABLES:
                records[table.key], positions[table.key] = read_rows(table, values[table.title], zone)
            check_integrity(records)
            self.health.available, self.health.last_read = True, datetime.now(timezone.utc)
            self.health.last_error = None
            revision = hashlib.sha256(dumps(records).encode("utf-8")).hexdigest()
            return Snapshot(records, revision, positions, structure, values)
        except Exception as error:
            self._failed(error)
            raise

    def identifier(self, table, token, slot="0"):
        return self.journal.identifier(table, token, slot)

    def retry(self, token):
        return self.commit(Operation.restore(self.journal.payload(token)))

    @staticmethod
    def _events(operation):
        if not operation.audit:
            raise IntegrityError("Запись CRM без аудита запрещена")
        return [entry.record("EVT-" + hashlib.sha256(f"{operation.token}:{index}".encode()).hexdigest().upper())
                for index, entry in enumerate(operation.audit)]

    def commit(self, operation):
        validate_token(operation.token)
        # Замораживаем входные dict до ожиданий/сетевых запросов.
        operation = copy.deepcopy(operation)
        events = self._events(operation)
        self.journal.prepare(operation.token, operation.payload())
        try:
            with self.journal.exclusive():
                if self.journal.other_pending(operation.token):
                    raise PendingOperationError("Сначала завершите проверку предыдущей записи CRM")
                # Даже повтор завершённой операции проверяет актуальную структуру.
                snapshot = self.read()
                prior = self.journal.state(operation.token)
                receipts = [event["event_id"] in snapshot.records["history"] for event in events]
                if any(receipts):
                    if not all(receipts):
                        raise IntegrityError("Частично повреждён аудит операции CRM")
                    if any(m.identifier not in snapshot.records.get(m.table, {}) for m in operation.mutations):
                        raise IntegrityError("Отсутствует объект завершённой операции CRM")
                    zone = snapshot.structure.get("properties", {}).get("timeZone", "Europe/Moscow")
                    for event in events:
                        actual = snapshot.records["history"][event["event_id"]]
                        if any(encode(c, actual[c.key], zone) != encode(c, event[c.key], zone)
                               for c in BY_KEY["history"].columns):
                            raise IntegrityError("Изменён аудит операции CRM")
                    result = {"identifiers": [m.identifier for m in operation.mutations]}
                    self.journal.finish(operation.token, result)
                    self.health.last_write = datetime.now(timezone.utc)
                    return result
                if prior["result"] is not None:
                    raise IntegrityError("Исчез аудит завершённой операции CRM")
                requests = self._requests(snapshot, operation, events)
                if prior["requests"] is not None:
                    if dumps(requests) != prior["requests"]:
                        raise IntegrityError("Изменились координаты незавершённой записи CRM")
                    # Google ограничивает обработку запросов 180 секундами. После
                    # неопределённого исхода ждём 240 секунд до повторного POST.
                    # Проверять receipt можно сразу; обработчик не делает sleep.
                    sent_at = datetime.fromisoformat(prior["dispatched_at"])
                    if self.clock() < sent_at + timedelta(seconds=240):
                        raise PendingOperationError("Результат записи CRM ещё проверяется; повторите позже")
                    requests = loads(prior["requests"])
                self.journal.dispatched(operation.token, requests, self.clock())
                # Все строки + аудит применяются одним атомарным batchUpdate.
                # При потерянном ответе journal остаётся prepared; retry проверит receipt.
                self.transport.batch_update(requests)
                verified = self.read()
                if not all(e["event_id"] in verified.records["history"] for e in events):
                    raise CRMError("Не подтверждена запись CRM; необходим безопасный повтор")
                result = {"identifiers": [m.identifier for m in operation.mutations]}
                self.journal.finish(operation.token, result)
                self.health.last_write = datetime.now(timezone.utc)
                return result
        except Exception as error:
            self._failed(error)
            raise

    def _requests(self, snapshot, operation, events):
        if not operation.mutations:
            raise IntegrityError("Пустая операция CRM")
        if operation.base_revision is not None and operation.base_revision != snapshot.revision:
            raise ConflictError("Данные CRM изменились после расчёта; обновите карточку")
        next_records = copy.deepcopy(snapshot.records)
        updates, seen = [], set()
        zone = snapshot.structure.get("properties", {}).get("timeZone", "Europe/Moscow")
        for mutation in operation.mutations:
            if mutation.table not in BY_KEY or mutation.table == "history":
                raise IntegrityError("Некорректный объект изменения CRM")
            table = BY_KEY[mutation.table]
            pair = (table.key, mutation.identifier)
            if (pair in seen or not isinstance(mutation.identifier, str) or not mutation.identifier
                    or mutation.identifier.strip() != mutation.identifier):
                raise IntegrityError("Повтор или пустой ID операции CRM")
            seen.add(pair)
            current = snapshot.records[table.key].get(mutation.identifier)
            if current != mutation.expected:
                raise ConflictError("Запись CRM изменена другим сотрудником; обновите карточку")
            if not mutation.changes or set(mutation.changes) - set(table.by_key):
                raise IntegrityError("Неизвестные или пустые поля CRM")
            if table.id_key in mutation.changes and mutation.changes[table.id_key] != mutation.identifier:
                raise IntegrityError("Изменение ID CRM запрещено")
            if table.key == "payments" and current is not None:
                if set(mutation.changes) != {"status"} or mutation.changes["status"] != "Аннулирован":
                    raise IntegrityError("Финансовую запись можно только аннулировать")
            record = dict(current) if current is not None else {
                c.key: None if c.kind != "text" else "" for c in table.columns}
            record.update(mutation.changes)
            record[table.id_key] = mutation.identifier
            # Валидация полного результата до первой записи.
            for column in table.columns:
                encode(column, record[column.key], zone)
            next_records[table.key][mutation.identifier] = record
            updates.append((table, mutation.identifier, mutation.changes if current else record))
        check_integrity(next_records)
        for event in events:
            for column in BY_KEY["history"].columns:
                encode(column, event[column.key], zone)
            updates.append((BY_KEY["history"], event["event_id"], event))
        sheets = {s["properties"]["title"]: s["properties"] for s in snapshot.structure["sheets"]}
        positions = copy.deepcopy(snapshot.positions)
        next_row = {t.key: max(1, len(snapshot.values[t.title])) for t in TABLES}
        requests = []
        required_rows = {}
        for table, identifier, fields in updates:
            row = positions[table.key].get(identifier)
            if row is None:
                row = next_row[table.key]
                next_row[table.key] += 1
                positions[table.key][identifier] = row
            properties = sheets[table.title]
            sheet_id = properties["sheetId"]
            required_rows[sheet_id] = max(required_rows.get(sheet_id, 0), row + 1)
            mapping = header_map(table, snapshot.values[table.title])
            for key, value in fields.items():
                column = table.by_key[key]
                requests.append(cell_request(sheet_id, row, mapping[key], encode(column, value, zone), number_format(column)))
        growth = []
        for properties in sheets.values():
            needed = required_rows.get(properties["sheetId"], 0)
            if needed > properties.get("gridProperties", {}).get("rowCount", 0):
                growth.append({"updateSheetProperties": {"properties": {"sheetId": properties["sheetId"],
                    "gridProperties": {"rowCount": needed + 100}}, "fields": "gridProperties.rowCount"}})
        return growth + requests

    def close(self):
        self.transport.close()
