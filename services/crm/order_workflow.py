"""Persistent OrderDraft: единая операция, вложенный клиент и корзина без оплаты."""
import asyncio
from uuid import uuid4
from decimal import Decimal, InvalidOperation

from services.colors import normalize_colors

from .customer_edit import parse_customer_edit
from .customer_fields import CustomerError, normalize_phone
from .customer_parser import ParsedCustomer, parse_customer
from .drafts import DraftError
from .order_fields import ITEM_LABELS, MAX_ITEMS, extract_detail_fields, normalize_item, parse_details, parse_form, validate_details
from .order_parser import parse_items
from .repository import Operation


class OrderWorkflow:
    def __init__(self, orders, coordinator, *, item_parser=parse_items, customer_parser=parse_customer):
        self.orders, self.coordinator, self.store = orders, coordinator, coordinator.store
        self.item_parser, self.customer_parser = item_parser, customer_parser

    def current(self, owner, chat_id, token, revision=None, *, replay=False):
        draft = self.store.get(owner, chat_id, token)
        if self.store.session(owner, chat_id)["mode"] != "admin" or draft["kind"] != "create_order":
            raise DraftError("Сначала откройте создание заказа в админке.")
        if replay and draft["stage"] == "complete":
            return draft
        if draft["stage"] in ("complete", "cancelled") or revision is not None and draft["revision"] != revision:
            raise DraftError("Эта кнопка устарела. Продолжите актуальный черновик через админку.")
        active = self.coordinator.active(owner, chat_id)
        if len(active) != 1 or active[0].token != token:
            raise DraftError("Сначала завершите другую операцию.")
        return draft

    def save(self, draft, payload, stage):
        return self.store.save(draft["owner"], draft["chat_id"], draft["token"], draft["revision"], payload, stage=stage)

    @staticmethod
    def require(draft, *stages):
        if draft["stage"] not in stages:
            raise DraftError("Используйте кнопки текущего экрана заказа.")

    async def start(self, owner, chat_id, actor_name, *, customer_id=None):
        snapshot = await asyncio.to_thread(self.orders.snapshot)
        customer = self.orders.customers.get(snapshot, customer_id) if customer_id else None
        return self.coordinator.begin(owner, chat_id, "create_order", {"actor_name": actor_name, "items": [],
            "customer_id": customer_id, "customer": customer,
            "selected_customer_query": customer["phone"] if customer else None,
            "customer_match": "explicit_customer" if customer else None, "data_messages": [], "details": {
                "customer_query": customer["phone"] if customer else "", "notebook": "", "extra_phones": "", "comment": ""}}, stage="data")

    async def details(self, draft, text):
        self.require(draft, "data")
        values = parse_details(text, original=draft["payload"]["details"])
        return await self.finish_details(draft, values)

    def collect_details(self, draft, message_id, text):
        self.require(draft, "data")
        payload = dict(draft["payload"])
        messages = list(payload.get("data_messages", []))
        if any(message["id"] == message_id for message in messages):
            return draft
        if not isinstance(text, str) or len(text) + sum(len(message["text"]) + 1 for message in messages) > 60000:
            raise CustomerError("Текст данных заказа длиннее 60 000 символов. Сократите ввод.")
        patch = extract_detail_fields(text)
        # Сохраняем привязку старых черновиков до первого частичного обновления.
        payload.setdefault("selected_customer_query", payload["details"].get("customer_query") if payload.get("customer") else None)
        payload["details"] = dict(payload["details"], **patch)
        messages.append({"id": message_id, "text": text})
        payload.update(data_messages=messages, last_detail_fields=list(patch))
        payload.pop("data_error", None)
        return self.save(draft, payload, "data")

    async def finish_details(self, draft, values):
        self.require(draft, "data")
        payload = dict(draft["payload"], details=values)
        payload.pop("data_error", None)
        selected = draft["payload"].get("selected_customer_query", draft["payload"]["details"].get("customer_query"))
        if (payload.get("customer") and values["customer_query"] == selected
                and (payload.get("customer_match") or not payload.get("customer_id"))):
            return self.save(draft, payload, "data_result")
        payload.update(customer_id=None, customer=None, selected_customer_query=None, customer_match=None)
        payload.pop("new_customer", None)
        # Ввод сохраняется до обращения к Sheets; при сбое поиск можно повторить.
        draft = self.save(draft, payload, "data")
        return await self.find_customer(draft)

    async def find_customer(self, draft):
        self.require(draft, "data", "data_result", "customer_candidates")
        candidates, match = await asyncio.to_thread(self.orders.customers.search_for_order, draft["payload"]["details"]["customer_query"])
        return self.customer_matches(draft, candidates, match)

    def customer_matches(self, draft, candidates, match):
        payload = dict(draft["payload"], customer_match=match)
        payload["candidates"] = [customer["customer_id"] for customer in candidates]
        if len(candidates) == 1:
            payload.update(customer_id=candidates[0]["customer_id"], customer=candidates[0],
                           selected_customer_query=payload["details"]["customer_query"])
            return self.save(draft, payload, "data_result")
        payload.update(customer_id=None, customer=None, selected_customer_query=None)
        return self.save(draft, payload, "customer_candidates")

    async def choose_customer(self, draft, index):
        self.require(draft, "customer_candidates")
        payload = dict(draft["payload"])
        if not 0 <= index < len(payload.get("candidates", [])):
            raise DraftError("Выберите клиента из актуального списка.")
        snapshot = await asyncio.to_thread(self.orders.snapshot)
        candidates, match = self.orders.customers.search_for_order(payload["details"]["customer_query"], snapshot=snapshot)
        if [customer["customer_id"] for customer in candidates] != payload["candidates"] or match != payload.get("customer_match"):
            # Старый список или новый основной номер: применяем актуальное правило,
            # вместо выбора клиента из уже неподходящего списка.
            return self.customer_matches(draft, candidates, match)
        customer = self.orders.customers.get(snapshot, payload["candidates"][index])
        payload.update(customer_id=customer["customer_id"], customer=customer,
                       selected_customer_query=payload["details"]["customer_query"])
        return self.save(draft, payload, "data_result")

    def begin_customer(self, draft):
        self.require(draft, "customer_candidates")
        payload = dict(draft["payload"], new_customer={}, customer_messages=[])
        try:
            payload["new_customer"]["phone"] = normalize_phone(payload["details"]["customer_query"])
        except CustomerError:
            pass
        return self.save(draft, payload, "customer_input")

    def collect(self, draft, message_id, text):
        self.require(draft, "manual", "customer_input", "customer_edit", "item_edit")
        if not isinstance(text, str) or not text.strip():
            raise CustomerError("Пришлите данные текстом.")
        key = "customer_messages" if draft["stage"] == "customer_input" else "manual_messages" if draft["stage"] == "manual" else "edit_messages"
        payload = dict(draft["payload"])
        messages = list(payload.get(key, []))
        if any(message["id"] == message_id for message in messages):
            return draft
        if draft["stage"] in ("customer_edit", "item_edit") and text.lstrip().casefold().startswith(("фио:", "название:")):
            messages = []
        limit = 180000 if draft["stage"] == "customer_edit" else 60000 if draft["stage"] == "item_edit" else 12000
        if len(text) + sum(len(message["text"]) + 1 for message in messages) > limit:
            raise CustomerError("Слишком длинный текст. Сократите описание.")
        messages.append({"id": message_id, "text": text})
        payload[key] = messages
        return self.save(draft, payload, draft["stage"])

    @staticmethod
    def collected(payload, key):
        return "\n".join(message["text"] for message in payload.get(key, []))

    async def ready(self, draft):
        payload = dict(draft["payload"])
        if draft["stage"] == "data":
            try:
                values = validate_details(payload["details"])
            except CustomerError as error:
                self.save(draft, dict(payload, data_error=str(error)), "data")
                raise
            return await self.finish_details(draft, values)
        if draft["stage"] == "manual":
            text = self.collected(payload, "manual_messages")
            parsed = await asyncio.to_thread(self.item_parser, text)
            if not isinstance(parsed, list) or not 1 <= len(parsed) <= 20:
                raise CustomerError("Не удалось проверить позиции AI. Повторите разбор.")
            payload["pending_items"] = [normalize_item(item, complete=False) for item in parsed]
            payload["manual_messages"] = []
            return self.save(draft, payload, "manual_preview")
        if draft["stage"] == "customer_input":
            text = self.collected(payload, "customer_messages")
            parsed = await asyncio.to_thread(self.customer_parser, text, today=self.orders.customers.today())
            if not isinstance(parsed, ParsedCustomer):
                raise CustomerError("Не удалось проверить ответ AI. Текст клиента сохранён.")
            payload["new_customer"] = dict(payload.get("new_customer", {}), **parsed.fields)
            payload.update(customer_messages=[], customer_warnings=list(parsed.warnings), pending_guarantor=parsed.guarantor_query)
            draft = self.save(draft, payload, "customer_preview")
            return await self.resolve_guarantor(draft)
        if draft["stage"] == "customer_edit":
            payload["new_customer"] = parse_customer_edit(self.collected(payload, "edit_messages"), today=self.orders.customers.today())
            payload["pending_guarantor"] = payload["new_customer"].pop("guarantor_id", "")
            payload["edit_messages"] = []
            draft = self.save(draft, payload, "customer_preview")
            return await self.resolve_guarantor(draft)
        if draft["stage"] == "item_edit":
            group, index = payload["edit_target"]
            current = payload[group][index]
            fields = parse_form(self.collected(payload, "edit_messages"), ITEM_LABELS)
            updated = normalize_item(dict(current, **fields))
            payload[group] = list(payload[group])
            payload[group][index] = updated
            payload.pop("edit_messages", None)
            return self.save(draft, payload, "manual_preview" if group == "pending_items" else "cart")
        raise DraftError("Сейчас нечего разбирать или применять.")

    async def resolve_guarantor(self, draft):
        payload = dict(draft["payload"])
        payload.pop("customer_error", None)
        if payload.get("pending_guarantor"):
            candidates = await asyncio.to_thread(self.orders.customers.search, payload["pending_guarantor"])
            payload["guarantors"] = [customer["customer_id"] for customer in candidates]
            if candidates:
                return self.save(draft, payload, "customer_guarantor")
            payload["customer_error"] = "Поручитель не найден. Исправьте поле «Поручитель»."
        return self.save(draft, payload, "customer_preview")

    async def choose_guarantor(self, draft, index):
        self.require(draft, "customer_guarantor")
        payload = dict(draft["payload"])
        if not 0 <= index < len(payload.get("guarantors", [])):
            raise DraftError("Выберите поручителя из списка.")
        payload["new_customer"] = dict(payload["new_customer"], guarantor_id=payload["guarantors"][index])
        payload.pop("pending_guarantor", None)
        payload.pop("customer_error", None)
        return self.save(draft, payload, "customer_preview")

    async def accept_customer(self, draft):
        self.require(draft, "customer_preview")
        payload = dict(draft["payload"])
        if payload.get("pending_guarantor"):
            raise CustomerError("Выберите поручителя или исправьте его данные.")
        snapshot = await asyncio.to_thread(self.orders.snapshot)
        values = self.orders.customers.validate(payload["new_customer"], snapshot)
        payload.update(new_customer=values, customer_id=None, customer=values, customer_match="new_customer",
                       selected_customer_query=payload["details"]["customer_query"])
        return self.save(draft, payload, "data_result")

    def edit_customer(self, draft):
        self.require(draft, "customer_preview", "customer_guarantor", "data_result")
        if draft["payload"].get("customer_id"):
            raise DraftError("Существующий клиент редактируется в разделе «Клиенты».")
        return self.save(draft, dict(draft["payload"], edit_messages=[]), "customer_edit")

    async def cart(self, draft):
        self.require(draft, "data_result", "cart", "review")
        if not draft["payload"].get("customer"):
            raise CustomerError("Сначала выберите или создайте клиента.")
        if draft["payload"].get("customer_id"):
            snapshot = await asyncio.to_thread(self.orders.snapshot)
            customer = self.orders.customers.get(snapshot, draft["payload"]["customer_id"])
            from .customer_status import BLACKLIST
            if customer["status"] == BLACKLIST:
                raise CustomerError("🔴 Клиент в чёрном списке. Новый заказ запрещён до снятия статуса.")
        return self.save(draft, draft["payload"], "cart")

    def change_details(self, draft):
        self.require(draft, "data_result", "customer_candidates", "cart", "review")
        return self.save(draft, draft["payload"], "data")

    def begin_add(self, draft, mode):
        self.require(draft, "cart")
        if len(draft["payload"]["items"]) >= MAX_ITEMS:
            raise CustomerError("В заказе уже максимальное количество позиций.")
        if mode not in ("manual", "catalog"):
            raise DraftError("Выберите способ добавления товара.")
        return self.save(draft, dict(draft["payload"], manual_messages=[]), mode)

    async def catalog_search(self, draft, query):
        self.require(draft, "catalog", "catalog_results")
        results = await asyncio.to_thread(self.orders.catalog.search_many, query)
        products, groups, positions, selected = [], [], {}, []
        for result in results:
            indexes = []
            for product in result["products"]:
                identifier = str(product["ID"]).strip()
                if identifier not in positions:
                    positions[identifier] = len(products)
                    raw_price = product.get("Цена")
                    try:
                        price = Decimal(str(raw_price))
                        price = int(price) if price.is_finite() and price == price.to_integral_value() else None
                    except (ValueError, InvalidOperation, OverflowError):
                        price = None
                    size = str(product.get("Размер") or "").strip()
                    products.append({"id": identifier, "name": str(product.get("Название") or ""), "price": price,
                        "color": normalize_colors(product.get("Цвет")).split(",", 1)[0].strip(),
                        "size": "" if size.casefold() in ("nan", "none", "<na>") else size})
                index = positions[identifier]
                if index not in indexes:
                    indexes.append(index)
            groups.append({"query": result["query"], "indexes": indexes})
            if len(indexes) == 1 and indexes[0] not in selected:
                selected.append(indexes[0])
        payload = dict(draft["payload"], products=products, catalog_groups=groups, selected_products=selected, catalog_query=query)
        return self.save(draft, payload, "catalog_results")

    def toggle_product(self, draft, index):
        self.require(draft, "catalog_results")
        if not 0 <= index < len(draft["payload"].get("products", [])) or "catalog_groups" not in draft["payload"]:
            raise DraftError("Выберите товар из актуального списка.")
        selected = list(draft["payload"].get("selected_products", []))
        if index in selected:
            selected.remove(index)
        else:
            if len(selected) + len(draft["payload"]["items"]) >= MAX_ITEMS:
                raise CustomerError("В заказе может быть не более 100 позиций.")
            selected.append(index)
        return self.save(draft, dict(draft["payload"], selected_products=selected), "catalog_results")

    async def add_selected(self, draft):
        self.require(draft, "catalog_results")
        selected = sorted(set(draft["payload"].get("selected_products", [])))
        products = draft["payload"].get("products", [])
        if not selected or any(type(index) is not int or not 0 <= index < len(products) for index in selected):
            raise CustomerError("Отметьте хотя бы один товар из результатов поиска.")
        if len(selected) + len(draft["payload"]["items"]) > MAX_ITEMS:
            raise CustomerError("В заказе может быть не более 100 позиций. Уменьшите выбор.")
        # Получаем все снимки до изменения черновика: удалённый/дублированный ID
        # не должен приводить к частичному добавлению группы.
        identifiers = list(dict.fromkeys(products[index]["id"] for index in selected))
        items = await asyncio.to_thread(self.orders.catalog.items, identifiers)
        return self.save(draft, dict(draft["payload"], items=[*draft["payload"]["items"], *items], selected_products=[]), "cart")

    async def add_catalog(self, draft, index):
        self.require(draft, "catalog_results")
        if not 0 <= index < len(draft["payload"].get("products", [])):
            raise DraftError("Выберите товар из результатов поиска.")
        item = await asyncio.to_thread(self.orders.catalog.item, draft["payload"]["products"][index]["id"])
        payload = dict(draft["payload"], items=[*draft["payload"]["items"], item])
        if len(payload["items"]) > MAX_ITEMS:
            raise CustomerError("Слишком много позиций заказа.")
        return self.save(draft, payload, "cart")

    def edit_item(self, draft, group, index):
        self.require(draft, "cart" if group == "items" else "manual_preview")
        if group not in ("items", "pending_items") or not 0 <= index < len(draft["payload"].get(group, [])):
            raise DraftError("Выберите позицию из списка.")
        return self.save(draft, dict(draft["payload"], edit_target=[group, index], edit_messages=[]), "item_edit")

    def remove_item(self, draft, group, index):
        self.require(draft, "cart" if group == "items" else "manual_preview")
        if group not in ("items", "pending_items") or not 0 <= index < len(draft["payload"].get(group, [])):
            raise DraftError("Выберите позицию из списка.")
        payload = dict(draft["payload"])
        payload[group] = [item for number, item in enumerate(payload[group]) if number != index]
        return self.save(draft, payload, draft["stage"])

    def accept_items(self, draft):
        self.require(draft, "manual_preview")
        payload = dict(draft["payload"])
        items = [normalize_item(item) for item in payload.get("pending_items", [])]
        if not items or len(items) + len(payload["items"]) > MAX_ITEMS:
            raise CustomerError("Проверьте количество позиций заказа.")
        payload["items"] = [*payload["items"], *items]
        payload.pop("pending_items", None)
        return self.save(draft, payload, "cart")

    def back(self, draft):
        self.require(draft, "manual", "manual_preview", "catalog", "catalog_results", "item_edit", "customer_edit",
                     "customer_input", "customer_preview", "customer_guarantor")
        payload = dict(draft["payload"])
        if draft["stage"] == "customer_edit":
            stage = "customer_preview"
        elif draft["stage"] in ("customer_input", "customer_preview", "customer_guarantor"):
            payload.pop("new_customer", None)
            stage = "customer_candidates"
        elif draft["stage"] == "item_edit":
            stage = "cart" if payload["edit_target"][0] == "items" else "manual_preview"
        else:
            payload.pop("pending_items", None)
            payload.pop("manual_messages", None)
            stage = "cart"
        return self.save(draft, payload, stage)

    async def review(self, draft):
        self.require(draft, "cart", "review")
        snapshot = await asyncio.to_thread(self.orders.snapshot)
        _, amounts = self.orders.validate(draft["payload"], snapshot)
        payload = dict(draft["payload"], amounts=amounts, review_revision=snapshot.revision)
        if payload.get("customer_id"):
            payload["customer"] = self.orders.customers.get(snapshot, payload["customer_id"])
        return self.save(draft, payload, "review")

    async def commit(self, draft):
        if draft["stage"] == "complete":
            return draft
        self.require(draft, "review", "saving")
        if draft["stage"] == "review":
            payload = dict(draft["payload"])
            operation, order_id, customer_id = await asyncio.to_thread(self.orders.prepare, payload=payload,
                draft_token=draft["token"], token=uuid4().hex, owner=draft["owner"], revision=payload["review_revision"])
            payload.update(operation=operation.payload(), order_id=order_id, result_customer_id=customer_id)
            draft = self.save(draft, payload, "saving")
        payload = dict(draft["payload"])
        operation = Operation.restore(payload["operation"])
        try:
            await asyncio.to_thread(self.orders.repository.commit, operation)
        except Exception:
            state = self.orders.repository.operation_state(operation.token)
            if state is None or state["requests"] is None:
                payload.pop("operation", None)
                self.save(draft, payload, "review")
            raise
        payload.pop("operation", None)
        return self.save(draft, payload, "complete")
