"""Клиенты: правила, поиск и операции repository без зависимости от Telegram."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .customer_fields import CustomerError, LABELS, format_date, normalize_customer, normalize_phone, normalize_phones, search_customers
from .customer_status import BLACKLIST, NEW, status_after_unblacklist
from .repository import AuditEntry, Mutation, Operation, CRMRepository
from .schema import CANCELLED_ORDERS, ConflictError


class CustomerService:
    def __init__(self, repository: CRMRepository, *, clock=None):
        self.repository = repository
        self.clock = clock or (lambda: datetime.now(timezone.utc).replace(microsecond=0))

    def snapshot(self):
        return self.repository.read()

    def today(self):
        return self.clock().astimezone(ZoneInfo("Europe/Moscow")).date()

    @staticmethod
    def get(snapshot, identifier):
        record = snapshot.records["customers"].get(identifier)
        if record is None:
            raise CustomerError("Клиент не найден. Повторите поиск.")
        return record

    def search(self, query, *, snapshot=None):
        snapshot = snapshot or self.snapshot()
        return search_customers(list(snapshot.records["customers"].values()), query)

    def search_for_order(self, query, *, snapshot=None):
        """Основной номер исключает дополнительные совпадения только при выборе клиента заказа."""
        snapshot = snapshot or self.snapshot()
        try:
            phone = normalize_phone(query)
        except CustomerError:
            return self.search(query, snapshot=snapshot), "query"
        customers = list(snapshot.records["customers"].values())
        primary = [customer for customer in customers if customer.get("phone") and normalize_phone(customer["phone"]) == phone]
        if len(primary) > 1:
            raise CustomerError("Основной телефон повторяется у нескольких клиентов. Проверьте данные CRM.")
        if primary:
            return primary, "primary_phone"
        additional = [customer for customer in customers
                      if phone in normalize_phones(customer.get("extra_phones", "")).splitlines()]
        additional.sort(key=lambda customer: (customer["name"].casefold().replace("ё", "е"), customer["customer_id"]))
        return additional, "additional_phone"

    def validate(self, values, snapshot, identifier=None):
        result = normalize_customer(values, today=self.today())
        for customer in snapshot.records["customers"].values():
            if customer["customer_id"] != identifier and customer.get("phone") and normalize_phone(customer["phone"]) == result["phone"]:
                raise CustomerError("Клиент с таким основным телефоном уже существует. Найдите его через поиск.")
        guarantor = result["guarantor_id"]
        if guarantor and (guarantor == identifier or guarantor not in snapshot.records["customers"]):
            raise CustomerError("Поручитель должен быть другим существующим клиентом.")
        return result

    def prepare(self, *, values, original, identifier, token, actor_id, actor_name, revision, status_target=None):
        snapshot = self.snapshot()
        if original is not None and self.get(snapshot, identifier) != original:
            raise ConflictError("Данные клиента изменены другим сотрудником. Обновите проверку перед сохранением.")
        values = self.validate(values, snapshot, identifier)
        now = self.clock()
        who = f"{actor_name} ({actor_id})"
        if original is None:
            if status_target is not None:
                raise CustomerError("Статус нового клиента определяется автоматически.")
            identifier = identifier or self.repository.identifier("customers", token)
            changes = dict(values, status=NEW, created_at=now, created_by=who, updated_at=now, updated_by=who)
            events = [AuditEntry(now, actor_id, actor_name, "Клиент", identifier, "Создание клиента")]
        else:
            if status_target is not None:
                target = BLACKLIST if status_target == "blacklist" else status_after_unblacklist(snapshot, identifier, today=self.today())
                if status_target not in ("blacklist", "unblacklist") or (status_target == "unblacklist" and original["status"] != BLACKLIST):
                    raise CustomerError("Откройте актуальную карточку статуса клиента.")
                if target == original["status"]:
                    raise CustomerError("Этот статус уже установлен.")
                changes = {"status": target}
            else:
                changes = {key: value for key, value in values.items() if value != original.get(key)}
            if not changes:
                raise CustomerError("Нет изменений для сохранения.")
            events = []
            for key, value in changes.items():
                title = LABELS.get(key, "Статус")
                old = original.get(key)
                render = lambda v: format_date(v) if key == "birth_date" else str(v or "")
                # Полные паспортные значения не попадают даже в payload аудита.
                before, after = ("изменено", "изменено") if key.startswith("passport_") else (render(old), render(value))
                events.append(AuditEntry(now, actor_id, actor_name, "Клиент", identifier,
                    "Ручная смена статуса клиента" if key == "status" else "Изменение клиента",
                    title, before, after))
            changes.update(updated_at=now, updated_by=who)
        operation = Operation(token, (Mutation("customers", identifier, changes, original),), tuple(events), revision)
        return operation, identifier

    def card(self, identifier):
        snapshot = self.snapshot()
        customer = self.get(snapshot, identifier)
        orders = [o for o in snapshot.records["orders"].values() if o["customer_id"] == identifier]
        active = [o for o in orders if o["status"] not in CANCELLED_ORDERS
                  and (o["status"] != "Выполнен" or (o.get("balance") or 0) > 0)]
        # Остатки здесь только читаются; финансовый пересчёт принадлежит PaymentEngine.
        balances = [o.get("balance") for o in active]
        balance = sum(balances) if all(type(v) is int for v in balances) else None
        guarantor = self.get(snapshot, customer["guarantor_id"]) if customer["guarantor_id"] else None
        return {"customer": customer, "guarantor": guarantor, "orders": orders, "active_count": len(active), "balance": balance,
                "history": sorted((e for e in snapshot.records["history"].values() if e["object_id"] == identifier
                                    and e["object_type"] == "Клиент"), key=lambda e: (e["at"], e["event_id"]), reverse=True)}
