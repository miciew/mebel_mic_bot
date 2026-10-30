"""Создание заказа и поиск через repository. Оплата подключается на этапе 5."""
from .customer_fields import CustomerError, normalize_phone, normalize_phones
from .customer_status import BLACKLIST
from .order_fields import normalize_item, totals
from .repository import AuditEntry, Mutation, Operation, check_integrity
from .schema import ConflictError


class OrderService:
    def __init__(self, customers, catalog):
        self.customers, self.catalog = customers, catalog
        self.repository = customers.repository

    def snapshot(self):
        return self.repository.read()

    def validate(self, payload, snapshot):
        values = payload.get("details", {})
        if not str(values.get("comment", "")).strip():
            raise CustomerError("Комментарий менеджера обязателен.")
        normalize_phones(values.get("extra_phones", ""))
        customer_id = payload.get("customer_id")
        if customer_id:
            customer = self.customers.get(snapshot, customer_id)
            if customer["status"] == BLACKLIST:
                raise CustomerError("🔴 Клиент находится в чёрном списке. Сначала снимите этот статус в карточке клиента.")
        else:
            self.customers.validate(payload.get("new_customer", {}), snapshot)
        items = [normalize_item(item) for item in payload.get("items", [])]
        amounts = totals(items)
        if any(item["product_id"] for item in items):
            identifiers = self.catalog.identifiers()
            if any(item["product_id"] and item["product_id"] not in identifiers for item in items):
                raise CustomerError("Товар удалён из каталога. Уберите позицию и добавьте её вручную с комментарием.")
        return items, amounts

    def prepare(self, *, payload, draft_token, token, owner, revision):
        snapshot = self.snapshot()
        if snapshot.revision != revision:
            raise ConflictError("Данные CRM изменились. Обновите проверку заказа перед оформлением.")
        items, amounts = self.validate(payload, snapshot)
        now = self.customers.clock()
        actor = payload["actor_name"]
        who = f"{actor} ({owner})"
        order_id = self.repository.identifier("orders", draft_token)
        customer_id = payload.get("customer_id")
        mutations, audit = [], []
        if not customer_id:
            customer_id = self.repository.identifier("customers", draft_token, "new_customer")
            operation, _ = self.customers.prepare(values=payload["new_customer"], original=None,
                identifier=customer_id, token=token, actor_id=owner, actor_name=actor, revision=revision)
            mutations.extend(operation.mutations)
            audit.extend(operation.audit)
        details = payload["details"]
        order = dict(customer_id=customer_id, notebook=details.get("notebook", ""),
            extra_phones=normalize_phones(details.get("extra_phones", "")), status="Новый", comment=details["comment"].strip(),
            **amounts, paid=0, refunded=0, net_paid=0, payment_type="", payment_status="",
            created_at=now, created_by=who, updated_at=now, updated_by=who)
        mutations.append(Mutation("orders", order_id, order))
        audit.append(AuditEntry(now, owner, actor, "Заказ", order_id, "Создание заказа"))
        for index, item in enumerate(items):
            identifier = self.repository.identifier("items", draft_token, str(index))
            record = dict(item, order_id=order_id, total=item["quantity"] * item["unit_price"] - item["discount"],
                          delivery_status="Не доставлено 🟧")
            mutations.append(Mutation("items", identifier, record))
            audit.append(AuditEntry(now, owner, actor, "Заказ", order_id, "Добавление позиции",
                                   "Позиция", "", identifier))
        # Проверяем все связи объединённого создания до dispatch, без зависимости UI от Sheets.
        records = {key: dict(value) for key, value in snapshot.records.items()}
        for mutation in mutations:
            records[mutation.table][mutation.identifier] = dict(mutation.changes,
                **{self._id_key(mutation.table): mutation.identifier})
        check_integrity(records)
        return Operation(token, tuple(mutations), tuple(audit), revision), order_id, customer_id

    @staticmethod
    def _id_key(table):
        return {"customers": "customer_id", "orders": "order_id", "items": "order_item_id"}[table]

    def card(self, identifier):
        snapshot = self.snapshot()
        order = snapshot.records["orders"].get(identifier)
        if order is None:
            raise CustomerError("Заказ не найден. Откройте поиск заново.")
        return {"order": order, "customer": self.customers.get(snapshot, order["customer_id"]),
                "items": [item for item in snapshot.records["items"].values() if item["order_id"] == identifier],
                "history": sorted((event for event in snapshot.records["history"].values()
                    if event["object_type"] == "Заказ" and event["object_id"] == identifier),
                    key=lambda event: (event["at"], event["event_id"]), reverse=True)}

    def search(self, query="", *, customer_id=None):
        snapshot = self.snapshot()
        orders = list(snapshot.records["orders"].values())
        if customer_id:
            self.customers.get(snapshot, customer_id)
            orders = [order for order in orders if order["customer_id"] == customer_id]
        query = str(query).strip()
        if query:
            exact = [order for order in orders if order["order_id"].casefold() == query.casefold()]
            if exact:
                orders = exact
            else:
                try:
                    candidates = {c["customer_id"] for c in self.customers.search(query, snapshot=snapshot)}
                except CustomerError:
                    candidates = set()
                try:
                    phone = normalize_phone(query)
                except CustomerError:
                    phone = None
                orders = [order for order in orders if query.casefold() in order["notebook"].casefold()
                          or order["customer_id"] in candidates
                          or phone and phone in normalize_phones(order["extra_phones"]).splitlines()]
        return sorted(orders, key=lambda order: (str(order["created_at"] or ""), order["order_id"]), reverse=True)
