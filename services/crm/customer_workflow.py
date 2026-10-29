"""Сохраняемый сценарий клиента. Все изменения черновика проходят CAS revision."""
import asyncio
from uuid import uuid4

from .customer_fields import CustomerError, FIELDS, LABELS, REQUIRED, format_date, normalize_field
from .customer_parser import MAX_TEXT, ParsedCustomer, parse_customer
from .customer_edit import MAX_EDIT_TEXT, parse_customer_edit
from .customer_status import BLACKLIST, NEW, status_after_unblacklist
from .drafts import DraftError
from .repository import Operation
from .schema import ConflictError

KINDS = frozenset(("create_customer", "edit_customer"))


class CustomerWorkflow:
    def __init__(self, customers, coordinator, *, parser=parse_customer):
        if not callable(parser):
            raise TypeError("Для сценария клиента требуется AI parser")
        self.customers, self.coordinator = customers, coordinator
        self.store = coordinator.store
        self.parser = parser

    def current(self, owner, chat_id, token, revision=None, *, replay=False):
        draft = self.store.get(owner, chat_id, token)
        if self.store.session(owner, chat_id)["mode"] != "admin" or draft["kind"] not in KINDS:
            raise DraftError("Сначала откройте раздел «Клиенты» в админке.")
        if replay and draft["stage"] == "complete":
            return draft
        if draft["stage"] in ("complete", "cancelled") or revision is not None and draft["revision"] != revision:
            raise DraftError("Эта кнопка устарела. Продолжите актуальный черновик через меню админки.")
        active = self.coordinator.active(owner, chat_id)
        if len(active) != 1 or active[0].token != token:
            raise DraftError("Сначала завершите другую незавершённую операцию.")
        return draft

    def save(self, draft, payload, stage):
        return self.store.save(draft["owner"], draft["chat_id"], draft["token"], draft["revision"], payload, stage=stage)

    @staticmethod
    def values(payload):
        if payload.get("original") is None:
            return dict(payload.get("values", {}))
        return dict(payload["original"], **payload.get("changes", {}))

    async def start(self, owner, chat_id, actor_name, *, identifier=None, status_target=None):
        snapshot = await asyncio.to_thread(self.customers.snapshot)
        original = self.customers.get(snapshot, identifier) if identifier else None
        if status_target and original is None:
            raise CustomerError("Сначала выберите клиента.")
        payload = {"actor_name": actor_name, "customer_id": identifier, "original": original,
                   "values": {}, "changes": {}, "input_version": 3, "messages": [],
                   "status_target": status_target, "review_revision": snapshot.revision}
        if status_target:
            payload["preview_status"] = self.preview_status(snapshot, identifier, status_target)
        elif original is not None:
            payload.update(edit_messages=[], edit_return_stage="card", ai_parsed=True)
        return self.coordinator.begin(owner, chat_id, "edit_customer" if original else "create_customer", payload,
                                      stage="review" if status_target else "editing" if original else "collecting")

    def migrate(self, draft):
        """Сохраняет старый ввод; уже разобранные данные редактируются локально."""
        payload = draft["payload"]
        if (payload.get("status_target") or draft["stage"] in ("saving", "complete", "cancelled")):
            return draft
        version = payload.get("input_version", 0)
        if version >= 3:
            if draft["stage"] == "collecting" and (payload.get("ai_parsed") or payload.get("last_text") or payload.get("original") is not None):
                payload = dict(payload, edit_messages=list(payload.get("messages", [])), messages=[],
                               edit_return_stage="card" if payload.get("original") else "text_review")
                return self.save(draft, payload, "editing")
            return draft
        payload = dict(payload, input_version=3)
        payload.pop("wizard", None)
        if version == 2:
            payload["ai_parsed"] = bool(payload.get("last_text") or payload.get("original") is not None
                                        or draft["stage"] != "collecting")
            if draft["stage"] == "collecting" and payload["ai_parsed"]:
                payload.update(edit_messages=list(payload.get("messages", [])), messages=[],
                               edit_return_stage="card" if payload.get("original") else "text_review")
                return self.save(draft, payload, "editing")
            return self.save(draft, payload, draft["stage"])
        if payload.get("original") is not None or draft["stage"] in ("review", "text_review"):
            payload.update(ai_parsed=True, edit_messages=[], edit_return_stage="text_review")
            return self.save(draft, payload, "editing")
        entered = payload.get("values", {}) if payload.get("original") is None else payload.get("changes", {})
        lines = [f"{LABELS[key]}: {format_date(value) if key == 'birth_date' else value}"
                 for key, value in entered.items() if key in FIELDS and value]
        if lines:
            payload["messages"] = [{"id": "legacy", "text": "\n".join(lines)}]
        else:
            payload["messages"] = []
        payload.pop("operation", None)
        return self.save(draft, payload, "collecting")

    def edit_text(self, draft):
        if (draft["stage"] not in ("review", "text_review", "collecting", "edit_fields", "field", "guarantor_results")
                or draft["payload"].get("status_target")):
            raise DraftError("Изменение текста сейчас недоступно.")
        payload = dict(draft["payload"], input_version=3, edit_messages=[])
        payload["edit_return_stage"] = (draft["stage"] if draft["stage"] in ("review", "text_review", "guarantor_results")
                                        else payload.get("edit_return_stage", "text_review"))
        payload.pop("validation_error", None)
        return self.save(draft, payload, "editing")

    def collect_edit(self, draft, message_id, text):
        if draft["stage"] != "editing":
            raise DraftError("Сначала нажмите «Изменить данные».")
        if not isinstance(text, str) or not text.strip():
            raise CustomerError("Пришлите исправленную форму клиента текстом.")
        payload = dict(draft["payload"])
        messages = list(payload.get("edit_messages", []))
        if any(item["id"] == message_id for item in messages):
            return draft
        # Полная новая форма заменяет прошлую попытку, как при правке товара.
        if text.lstrip().casefold().startswith("фио:"):
            messages = []
        if len(text) + sum(len(item["text"]) + 1 for item in messages) > MAX_EDIT_TEXT:
            raise CustomerError("Слишком длинный текст правок клиента.")
        messages.append({"id": message_id, "text": text})
        payload["edit_messages"] = messages
        return self.save(draft, payload, "editing")

    async def apply_edit(self, draft):
        if draft["stage"] != "editing":
            raise DraftError("Нет активного редактирования клиента.")
        payload = dict(draft["payload"])
        text = "\n".join(item["text"] for item in payload.get("edit_messages", []))
        values = parse_customer_edit(text, today=self.customers.today())
        before = self.values(payload)
        query = values["guarantor_id"]
        if query and query != before.get("guarantor_id", ""):
            payload["pending_guarantor"] = query
            values["guarantor_id"] = before.get("guarantor_id", "")
        else:
            payload.pop("pending_guarantor", None)
        if payload.get("original") is None:
            payload["values"] = values
        else:
            changes = dict(payload.get("changes", {}))
            for key, value in values.items():
                if value != before.get(key, None if key == "birth_date" else ""):
                    changes[key] = value
            payload["changes"] = changes
        payload.update(ai_parsed=True, manually_edited=True, parse_warnings=[])
        for key in ("edit_messages", "edit_return_stage", "validation_error", "candidates"):
            payload.pop(key, None)
        draft = self.save(draft, payload, "text_review")
        return await self.check_text(draft)

    def discard_edit(self, draft):
        if draft["stage"] != "editing":
            raise DraftError("Нет активного редактирования клиента.")
        payload = dict(draft["payload"])
        stage = payload.pop("edit_return_stage", "text_review")
        payload.pop("edit_messages", None)
        if stage == "card":
            return self.save(draft, payload, "cancelled")
        return self.save(draft, payload, stage)

    def collect_text(self, draft, message_id, text):
        if (draft["payload"].get("status_target") or draft["payload"].get("ai_parsed") or draft["payload"].get("last_text")
                or draft["payload"].get("original") is not None):
            raise DraftError("Сначала откройте ввод данных клиента.")
        if draft["stage"] != "collecting":
            raise DraftError("Сначала завершите выбор поручителя или используйте кнопки черновика.")
        if not isinstance(text, str) or not text.strip():
            raise CustomerError("Пришлите данные клиента текстом.")
        payload = dict(draft["payload"])
        messages = list(payload.get("messages", []))
        if any(item["id"] == message_id for item in messages):
            return draft
        if sum(len(item["text"]) + 1 for item in messages) + len(text) > MAX_TEXT:
            raise CustomerError("Текст клиента длиннее 12 000 символов. Сократите ввод.")
        messages.append({"id": message_id, "text": text})
        payload["messages"] = messages
        return self.save(draft, payload, "collecting")

    async def prepare_text(self, draft):
        if (draft["stage"] != "collecting" or draft["payload"].get("ai_parsed") or draft["payload"].get("last_text")
                or draft["payload"].get("original") is not None):
            raise DraftError("Сначала отправьте текст с данными клиента.")
        text = "\n".join(item["text"] for item in draft["payload"].get("messages", []))
        if not text.strip():
            raise CustomerError("Сначала пришлите данные или исправления текстом, затем нажмите «Готово».")
        parsed = await asyncio.to_thread(self.parser, text, today=self.customers.today())
        if not isinstance(parsed, ParsedCustomer):
            raise CustomerError("Не удалось проверить ответ AI. Текст сохранён; повторите разбор.")
        payload = dict(draft["payload"], parse_warnings=list(parsed.warnings))
        destination = "values" if payload.get("original") is None else "changes"
        payload[destination] = dict(payload.get(destination, {}), **parsed.fields)
        payload.update(messages=[], last_text=text, ai_parsed=True)
        payload.pop("validation_error", None)
        if "guarantor_id" in parsed.fields:
            payload.pop("pending_guarantor", None)
        if parsed.guarantor_query:
            payload["pending_guarantor"] = parsed.guarantor_query
        # Распознанное фиксируется до сетевых проверок, повтор AI не требуется.
        draft = self.save(draft, payload, "text_review")
        return await self.check_text(draft)

    async def check_text(self, draft, *, refresh=False):
        if draft["stage"] == "editing":
            raise DraftError("Сначала нажмите «Применить изменения» или «Назад без изменений».")
        payload = dict(draft["payload"])
        if payload.get("pending_guarantor"):
            snapshot = await asyncio.to_thread(self.customers.snapshot)
            candidates = self.customers.search(payload["pending_guarantor"], snapshot=snapshot)
            candidates = [c for c in candidates if c["customer_id"] != payload.get("customer_id")]
            payload["candidates"] = [c["customer_id"] for c in candidates]
            if candidates:
                return self.save(draft, payload, "guarantor_results")
            payload["validation_error"] = "Поручитель не найден. Исправьте поле «Поручитель» в форме данных клиента."
            return self.save(draft, payload, "text_review")
        try:
            return await self.review(draft, refresh=refresh)
        except CustomerError as error:
            return self.save(draft, dict(draft["payload"], validation_error=str(error)), "text_review")

    def preview_status(self, snapshot, identifier, target):
        record = self.customers.get(snapshot, identifier)
        if target == "blacklist" and record["status"] != BLACKLIST:
            return BLACKLIST
        if target == "unblacklist" and record["status"] == BLACKLIST:
            return status_after_unblacklist(snapshot, identifier, today=self.customers.today())
        raise CustomerError("Откройте актуальную карточку статуса клиента.")

    async def review(self, draft, *, refresh=False):
        if draft["stage"] in ("saving", "complete", "cancelled"):
            raise DraftError("Сначала проверьте результат сохранения.")
        payload = dict(draft["payload"])
        if draft["stage"] == "editing":
            raise DraftError("Сначала нажмите «Применить изменения» или «Назад без изменений».")
        if draft["stage"] == "collecting" and payload.get("messages"):
            raise DraftError("Сначала разберите новый текст кнопкой «Готово».")
        if payload.get("pending_guarantor"):
            raise CustomerError("Выберите найденного поручителя или уточните данные поручителя текстом.")
        missing = [LABELS[key] for key in FIELDS if key in REQUIRED and not self.values(payload).get(key)]
        if missing:
            raise CustomerError("Дополните данные клиента: " + ", ".join(missing) + ".")
        snapshot = await asyncio.to_thread(self.customers.snapshot)
        if payload.get("original") is not None:
            current = self.customers.get(snapshot, payload["customer_id"])
            if current != payload["original"] and not refresh:
                raise ConflictError("Данные клиента изменены другим сотрудником. Нажмите «Обновить проверку».")
            if refresh:
                payload["original"] = current
        self.customers.validate(self.values(payload), snapshot, payload.get("customer_id"))
        if payload.get("status_target"):
            payload["preview_status"] = self.preview_status(snapshot, payload["customer_id"], payload["status_target"])
        payload["review_revision"] = snapshot.revision
        payload.pop("operation", None)
        payload.pop("validation_error", None)
        return self.save(draft, payload, "review")

    async def choose_field(self, draft, key):
        if draft["stage"] not in ("review", "text_review", "collecting", "editing", "edit_fields") or draft["payload"].get("status_target") or key not in FIELDS:
            raise DraftError("Это поле сейчас нельзя изменить.")
        payload = dict(draft["payload"], field=key)
        return self.save(draft, payload, "field")

    async def fields(self, draft):
        return self.edit_text(draft)

    async def input(self, draft, value, *, skip=False):
        if draft["stage"] != "field":
            raise DraftError("Используйте кнопки текущего черновика.")
        payload = dict(draft["payload"])
        key = payload["field"]
        if skip and key in REQUIRED:
            raise CustomerError("Обязательное поле нельзя пропустить.")
        if key == "guarantor_id" and not skip:
            snapshot = await asyncio.to_thread(self.customers.snapshot)
            candidates = self.customers.search(value, snapshot=snapshot)
            candidates = [c for c in candidates if c["customer_id"] != payload.get("customer_id")]
            if not candidates:
                raise CustomerError("Другой клиент не найден. Измените запрос или пропустите поручителя.")
            payload["candidates"] = [c["customer_id"] for c in candidates]
            return self.save(draft, payload, "guarantor_results")
        result = normalize_field(key, None if key == "birth_date" and skip else "" if skip else value,
                                 today=self.customers.today())
        if key == "phone":
            snapshot = await asyncio.to_thread(self.customers.snapshot)
            proposed = dict(self.values(payload), phone=result)
            self.customers.validate(proposed, snapshot, payload.get("customer_id"))
        return await self.accept(draft, key, result)

    async def guarantor(self, draft, index):
        if draft["stage"] != "guarantor_results" or not 0 <= index < len(draft["payload"].get("candidates", [])):
            raise DraftError("Выберите поручителя из актуального списка.")
        identifier = draft["payload"]["candidates"][index]
        snapshot = await asyncio.to_thread(self.customers.snapshot)
        self.customers.get(snapshot, identifier)
        if identifier == draft["payload"].get("customer_id"):
            raise CustomerError("Клиент не может быть поручителем самому себе.")
        return await self.accept(draft, "guarantor_id", identifier)

    async def accept(self, draft, key, value):
        payload = dict(draft["payload"])
        destination = "values" if payload.get("original") is None else "changes"
        payload[destination] = dict(payload[destination], **{key: value})
        payload.pop("candidates", None)
        if key == "guarantor_id":
            payload.pop("pending_guarantor", None)
        draft = self.save(draft, payload, "text_review")
        return await self.check_text(draft)

    async def commit(self, draft):
        if draft["stage"] == "complete":
            return draft
        if draft["stage"] not in ("review", "saving"):
            raise DraftError("Сначала проверьте клиента и подтвердите сохранение.")
        if draft["stage"] == "review":
            payload = dict(draft["payload"])
            identifier = payload.get("customer_id") or self.customers.repository.identifier("customers", draft["token"])
            operation, identifier = await asyncio.to_thread(self.customers.prepare,
                values=self.values(payload), original=payload.get("original"), identifier=identifier,
                token=uuid4().hex, actor_id=draft["owner"], actor_name=payload["actor_name"],
                revision=payload["review_revision"], status_target=payload.get("status_target"))
            payload.update(customer_id=identifier, operation=operation.payload())
            draft = self.save(draft, payload, "saving")
        payload = dict(draft["payload"])
        operation = Operation.restore(payload["operation"])
        try:
            await asyncio.to_thread(self.customers.repository.commit, operation)
        except Exception:
            # До dispatch операцию безопасно вернуть на повторную проверку.
            # После dispatch сохраняем неизменяемый token/payload для сверки квитанции.
            state = self.customers.repository.operation_state(operation.token)
            if state is None or state["requests"] is None:
                payload.pop("operation", None)
                self.save(draft, payload, "review")
            raise
        payload.pop("operation", None)
        return self.save(draft, payload, "complete")

    def status(self, draft):
        payload = draft["payload"]
        return payload.get("preview_status") or (payload.get("original") or {}).get("status", NEW)
