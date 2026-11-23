"""Редактирование существующего товара: частичные правки и проверка конфликтов."""
import asyncio
import time

from services.catalog import reload_catalog_async
from services.product_creation import ProductCreation
from services.product_edit import parse_product_patch, normalize_product_patch
from services.product_errors import STAGE
from services.product_parser import apply_markup, numeric_price
from services.product_pricing import wholesale_changed


class ProductEditing:
    reason = staticmethod(ProductCreation.reason)

    def __init__(self, sheets, store, lock=None, refresh=reload_catalog_async, publisher=None):
        self.sheets, self.store = sheets, store
        self.lock = lock if lock is not None else asyncio.Lock()
        self.refresh = refresh
        self.publisher = publisher

    @property
    def catalog(self):
        return f"{self.sheets.base}?gid={self.sheets.gid}"

    def current(self, owner, token=None, revision=None):
        draft = self.store.get(owner)
        if not draft or draft["stage"] in ("complete", "cancelled"):
            raise ValueError("Нет активного редактирования. Начните /edit_product ID.")
        if token is not None and (draft["token"] != token or draft["revision"] != revision):
            raise ValueError("Кнопка устарела. Откройте текущие правки командой /edit_product.")
        if draft["catalog"] != self.catalog:
            raise ValueError("Таблица изменилась после начала редактирования. Верните прежнюю настройку для завершения.")
        return draft

    async def begin(self, owner, chat, identifier, *, price_field=None):
        if price_field is not None and price_field not in ("Цена", "Опт цена"):
            raise ValueError("Неизвестное поле цены.")
        draft = self.store.get(owner)
        if draft and draft["stage"] not in ("complete", "cancelled"):
            draft = self.current(owner)
            if draft["chat"] != chat or identifier and identifier != draft["identifier"]:
                raise ValueError(f"Сначала завершите правки ID {draft['identifier']} или отправьте /cancel.")
            if (identifier or price_field is not None) and draft.get("price_field") != price_field:
                raise ValueError("Сначала завершите текущее редактирование или отправьте /cancel.")
            return draft
        if not identifier:
            raise ValueError("Укажите ID товара: /edit_product 125")
        STAGE.set("read_product_for_edit")
        product = (await asyncio.to_thread(self.sheets.existing_target, identifier))[1]["product"]
        return self.store.create(owner, chat, identifier, self.catalog, product, price_field=price_field)

    @staticmethod
    def preview(draft):
        field = draft.get("price_field")
        if field is not None:
            if field not in ("Цена", "Опт цена") or set(draft["changes"]) != {field}:
                raise ValueError("Для этой операции можно изменить только выбранную цену.")
            return {field: numeric_price(draft["changes"][field])}
        return normalize_product_patch(draft["changes"], draft["product"])

    def collect(self, owner, message):
        draft = self.current(owner)
        if draft["stage"] != "editing":
            button = "Повторить сохранение" if draft.get("price_field") else "Готово"
            raise ValueError(f"Запись уже началась. Нажмите «{button}», чтобы проверить её результат.")
        if message.message_id in draft["messages"]:
            return draft
        if not message.text or message.photo or message.video or message.document:
            if draft.get("price_field"):
                raise ValueError("Пришлите одну цену текстом, например 30000, 30к или 30,5к.")
            raise ValueError("Пришлите изменённые поля текстом: «Поле: значение».")
        field = draft.get("price_field")
        changes = {field: numeric_price(message.text)} if field else parse_product_patch(message.text)
        draft["changes"].update(changes)
        draft["messages"].append(message.message_id)
        draft["revision"] += 1
        draft["updated_at"] = time.time()
        self.store.put(owner, draft)
        return draft

    async def finish(self, owner, draft):
        draft.update(stage="complete", completed_at=time.time())
        self.store.put(owner, draft)
        try:
            draft["cache_refreshed"] = bool(await self.refresh())
        except Exception:
            draft["cache_refreshed"] = False
        self.store.put(owner, draft)
        return draft

    async def save(self, owner, draft, bot=None):
        if draft["stage"] not in ("editing", "saving"):
            raise ValueError("Редактирование уже завершено.")
        if draft["catalog"] != self.catalog:
            raise ValueError("Таблица изменилась после начала редактирования.")
        if not draft["changes"]:
            raise ValueError("Нет правок. Пришлите изменённые поля или отправьте /cancel.")
        if draft["stage"] == "editing":
            changes = self.preview(draft)
            product = dict(draft["product"], **changes)
            validation = changes
            if wholesale_changed(draft["product"], product):
                if product.get("Опт цена") in (None, ""):
                    raise ValueError("Укажите «Опт цена» кровати/спальни для расчёта цены с матрасом.")
                products = await asyncio.to_thread(self.sheets.products)
                priced = apply_markup(dict(product, Цена=product["Опт цена"]), products)
                changes["Цена"] = priced["Цена"]
                # Проверяем также поля, от которых зависит рассчитанная стоимость матраса.
                validation = dict(changes, **{field: product.get(field, "")
                                             for field in ("Категория", "Размер", "Описание")})
            STAGE.set("validate_product_edit")
            await asyncio.to_thread(self.sheets.edit_state, draft["identifier"], validation, draft["product"])
            draft.update(stage="saving", write_changes=changes)
            self.store.put(owner, draft)
        STAGE.set("write_product_edit")
        await asyncio.to_thread(self.sheets.update_product_fields, draft["identifier"],
                               draft["write_changes"], draft["product"])
        draft = await self.finish(owner, draft)
        if "Цена" in draft["write_changes"] and self.publisher is not None and bot is not None:
            updated_product = dict(draft["product"], **draft["write_changes"])
            try:
                draft["publication_price_updated"] = await self.publisher.update_published_price(
                    bot, draft["identifier"], draft["product"], updated_product,
                )
            except Exception:
                draft["publication_price_error"] = True
            self.store.put(owner, draft)
        return draft

    async def cancel(self, owner, draft):
        if draft["stage"] == "saving":
            STAGE.set("check_product_edit_result")
            try:
                _, _, pending = await asyncio.to_thread(self.sheets.edit_state, draft["identifier"],
                                                       draft["write_changes"], draft["product"])
            except ValueError:
                # Конфликт не даёт права на перезапись. Отмена снимает только черновик.
                pending = True
            if not pending:
                return await self.finish(owner, draft)
        draft["stage"] = "cancelled"
        self.store.put(owner, draft)
        return draft
