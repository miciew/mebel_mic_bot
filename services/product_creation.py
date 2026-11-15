"""Оркестрация: проверка, резерв ID, Dropbox, адресная запись в Sheets."""
import asyncio
import hashlib
import io
import time

from services.product_parser import parse_product, validate_product, apply_markup, parse_product_edit
from services.product_duplicates import find_duplicates
from services.product_media import MAX_MEDIA_BYTES, validate_media
from services.dropbox_storage import media_path
from services.product_errors import STAGE
from services.product_pricing import includes_mattress


class LimitedBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_MEDIA_BYTES:
            raise ValueError("Файл больше 20 МБ")
        return super().write(data)


class ProductCreation:
    def __init__(self, sheets, storage, store, parser=parse_product, *, refresh=None):
        self.sheets, self.storage, self.store, self.parser = sheets, storage, store, parser
        self.lock = asyncio.Lock()
        self.refresh = refresh

    async def finish(self, owner, draft):
        draft["stage"] = "complete"
        self.store.put(owner, draft)
        if self.refresh is not None:
            # Подтверждённую запись не отменяем при сбое обновления каталога.
            try:
                await self.refresh()
            except Exception:
                pass
        return draft

    @staticmethod
    def reason(error):
        from services.publication_sheets import SheetsRequestError
        if isinstance(error, SheetsRequestError):
            if error.method == "GET":
                return f"{error}\nЧерновик сохранён; повторите действие позже."
            return (f"{error}\nЧерновик сохранён. Повторите действие: бот сначала проверит, "
                    "применилась ли запись.")
        return str(error) if isinstance(error, ValueError) else "Сервис временно недоступен. Черновик сохранён; повторите действие."

    def current(self, owner, token=None, revision=None):
        draft = self.store.get(owner)
        if not draft or draft["stage"] in ("complete", "cancelled"):
            raise ValueError("Нет активного черновика. Начните /add_product.")
        if token is not None and (draft["token"] != token or draft["revision"] != revision):
            raise ValueError("Кнопка устарела. Откройте текущий черновик командой /add_product.")
        return draft

    def collect(self, owner, message):
        draft = self.current(owner)
        if draft["stage"] != "collecting":
            raise ValueError("Сначала нажмите «Изменить описание» либо завершите сохранение текущего товара.")
        if any(item["id"] == message.message_id for item in draft["messages"]):
            return draft
        text = message.text or message.caption or ""
        file = message.photo[-1] if message.photo else message.video or message.document
        if not text and not file:
            raise ValueError("Пришлите описание, фотографию или видео MP4.")
        if file and (file.file_size or 0) > MAX_MEDIA_BYTES:
            raise ValueError("Файл больше 20 МБ — уменьшите его размер и отправьте снова.")
        if file and len(draft["media"]) >= 30:
            raise ValueError("На один товар можно добавить до 30 файлов.")
        if len(text) + sum(len(m["text"]) for m in draft["messages"]) > 12000:
            raise ValueError("Описание длиннее 12 000 символов.")
        draft["messages"].append({"id": message.message_id, "text": text})
        if file:
            draft["media"].append({"message": message.message_id, "file_id": file.file_id})
        draft["messages"].sort(key=lambda item: item["id"])
        draft["media"].sort(key=lambda item: item["message"])
        draft["received_at"] = time.time()
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    async def prepare(self, owner, draft):
        if draft["stage"] != "collecting":
            return draft
        if time.time() - draft.get("received_at", 0) < 1.5:
            raise ValueError("Дождитесь окончания приёма альбома и нажмите «Готово» ещё раз.")
        description = "\n".join(m["text"] for m in draft["messages"] if m["text"])
        if not description.strip():
            raise ValueError("Пришлите текст описания товара.")
        if not draft["media"]:
            raise ValueError("Добавьте хотя бы одну фотографию или видео.")
        STAGE.set("read_catalog_for_parse")
        products = await asyncio.to_thread(self.sheets.products)
        categories = {}
        for product in products:
            category, subcategory = product.get("Категория", ""), product.get("Подкатегория", "")
            if category:
                categories.setdefault(category, set()).add(subcategory)
        STAGE.set("parse_product_ai")
        draft["product"] = await asyncio.to_thread(self.parser, description,
                                                   {k: sorted(v) for k, v in categories.items()})
        STAGE.set("validate_price_and_duplicates")
        draft["product"] = apply_markup(validate_product(draft["product"]), products, description=description)
        draft["duplicates"] = find_duplicates(draft["product"], products)
        draft["stage"] = "review"
        draft["revision"] += 1
        STAGE.set("persist_review")
        self.store.put(owner, draft)
        STAGE.set("show_review")
        return draft

    async def save(self, bot, owner, draft, allow_duplicate=False):
        if draft["stage"] not in ("review", "saving"):
            raise ValueError("Сначала завершите описание кнопкой «Готово».")
        # Старые черновики переживают обновление кода и ошибки Dropbox.
        # Новую цену нужно показать администратору до любой записи.
        if ("Цена" in draft["product"] and "Опт цена" not in draft["product"]
                and not draft.get("manually_edited")):
            if draft.get("write_attempted") or draft.get("write_payload"):
                raise ValueError("Старый черновик уже отправлялся в таблицу без наценки. "
                                 "Нужно проверить сохранённую строку и исправить цены; "
                                 "автоматическая повторная запись остановлена.")
            products = await asyncio.to_thread(self.sheets.products)
            description = "\n".join(m["text"] for m in draft["messages"] if m["text"])
            draft["product"] = apply_markup(draft["product"], products, description=description)
            draft["revision"] += 1
            self.store.put(owner, draft)
            return draft
        STAGE.set("check_dropbox_config")
        self.storage.check_config()
        if draft["stage"] == "review":
            STAGE.set("read_catalog_for_save")
            products = await asyncio.to_thread(self.sheets.products)
            duplicates = find_duplicates(draft["product"], products)
            # Новое совпадение после предпросмотра требует нового решения.
            if duplicates and (not allow_duplicate or duplicates != draft["duplicates"]):
                draft["duplicates"] = duplicates
                draft["revision"] += 1
                self.store.put(owner, draft)
                return draft
            # Проверяем ВСЕ файлы до резервирования ID и до первой загрузки.
            # Не держим альбом целиком в памяти; при загрузке повторно сверим хеш.
            for media in draft["media"]:
                STAGE.set("download_and_validate_media")
                data = await self.read_media(bot, media)
                kind, extension = await asyncio.to_thread(validate_media, data)
                media.update(hash=hashlib.sha256(data).hexdigest(), kind=kind, extension=extension)
                del data
            self.store.put(owner, draft)
            STAGE.set("reserve_product_id")
            identifier = await asyncio.to_thread(self.sheets.free_id, self.store.reservations(self.sheets.base))
            draft["approved_duplicates"] = duplicates if allow_duplicate else []
            self.store.reserve(owner, draft, self.sheets.base, identifier)
        if draft["catalog"] != self.sheets.base:
            raise ValueError("Основная таблица изменилась после начала сохранения. Верните прежнюю настройку для завершения.")
        identifier = draft["identifier"]
        expected = draft.get("write_payload", draft["product"])
        STAGE.set("check_sheet_row")
        state = (await asyncio.to_thread(self.sheets.state, identifier, expected))[0]
        if state == "written" and draft.get("write_payload"):
            return await self.finish(owner, draft)
        # Повторная проверка до загрузок и после возможного перезапуска процесса.
        STAGE.set("recheck_duplicates")
        duplicates = find_duplicates(draft["product"], await asyncio.to_thread(self.sheets.products))
        if duplicates != draft.get("approved_duplicates", []):
            raise ValueError("В базе появились новые совпадения. Сохранение остановлено; нужна проверка администратора.")
        for index, media in enumerate(draft["media"], 1):
            if media.get("url"):
                continue
            STAGE.set("download_media_for_upload")
            data = await self.read_media(bot, media)
            kind, extension = await asyncio.to_thread(validate_media, data)
            digest = hashlib.sha256(data).hexdigest()
            path = media_path(draft["product"], identifier, index, extension)
            if media.get("hash") and (media["hash"] != digest or media.get("path", path) != path):
                raise ValueError("Содержимое файла изменилось после начала загрузки")
            media.update(hash=digest, path=path, kind=kind)
            self.store.put(owner, draft)  # Имя фиксируется ДО первого запроса Dropbox.
            STAGE.set("upload_dropbox")
            media["url"] = await asyncio.to_thread(self.storage.upload, path, data)
            self.store.put(owner, draft)
        draft["write_payload"] = dict(draft["product"], Фото="\n".join(m["url"] for m in draft["media"]))
        draft["write_attempted"] = True
        self.store.put(owner, draft)
        STAGE.set("write_google_sheets")
        await asyncio.to_thread(self.sheets.write_product, identifier, draft["write_payload"])
        STAGE.set("persist_complete")
        return await self.finish(owner, draft)

    @staticmethod
    async def read_media(bot, media):
        buffer = LimitedBuffer()
        try:
            await bot.download(media["file_id"], destination=buffer)
            return buffer.getvalue()
        finally:
            buffer.close()

    def edit(self, owner, draft, clear_media=False):
        if draft["stage"] == "saving":
            raise ValueError("Загрузка уже начата. Сначала завершите сохранение или отмените черновик.")
        if draft["stage"] != "review":
            raise ValueError("Редактирование доступно только при проверке товара.")
        if clear_media:
            draft.update(stage="collecting", product={}, duplicates=[], messages=[])
            draft["media"] = []
            draft.pop("manually_edited", None)
            draft.pop("publish_requested", None)
        else:
            draft.update(stage="editing", edit_messages=[])
        draft["revision"] += 1
        self.store.put(owner, draft)

    def collect_edit(self, owner, draft, message):
        if draft["stage"] != "editing":
            raise ValueError("Сначала откройте редактирование товара.")
        if not message.text or message.photo or message.video or message.document:
            raise ValueError("Пришлите исправленные поля текстом. Медиа уже сохранены.")
        messages = draft["edit_messages"]
        if any(item["id"] == message.message_id for item in messages):
            return draft
        if sum(len(item["text"]) for item in messages) + len(message.text) > 180000:
            raise ValueError("Слишком длинный текст правок.")
        # Новый полный текст заменяет предыдущую попытку, в том числе после ошибки.
        if message.text.lstrip().startswith("Категория:"):
            messages = []
        messages.append({"id": message.message_id, "text": message.text})
        draft["edit_messages"] = sorted(messages, key=lambda item: item["id"])
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    async def apply_edit(self, owner, draft):
        if draft["stage"] != "editing":
            raise ValueError("Нет активного редактирования.")
        STAGE.set("validate_manual_product")
        product = parse_product_edit("\n".join(item["text"] for item in draft["edit_messages"]))
        STAGE.set("read_catalog_for_manual_edit")
        products = await asyncio.to_thread(self.sheets.products)
        if includes_mattress(product) and ("Цена" in product or "Опт цена" in product):
            if "Опт цена" not in product:
                raise ValueError("Укажите «Опт цена» кровати/спальни для расчёта цены с матрасом.")
            product = apply_markup(dict(product, Цена=product["Опт цена"]), products)
        duplicates = find_duplicates(product, products)
        draft.update(product=product, duplicates=duplicates, stage="review", manually_edited=True)
        draft.pop("edit_messages", None)
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    def discard_edit(self, owner, draft):
        if draft["stage"] != "editing":
            raise ValueError("Нет активного редактирования.")
        draft["stage"] = "review"
        draft.pop("edit_messages", None)
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    async def cancel(self, owner, draft):
        if draft.get("write_payload"):
            state = (await asyncio.to_thread(self.sheets.state, draft["identifier"], draft["write_payload"]))[0]
            if state == "written":
                await self.finish(owner, draft)
                return "Товар уже сохранён. ID: " + draft["identifier"]
            if draft.get("write_attempted"):
                raise ValueError("Результат предыдущей записи ещё не подтверждён. Повторите сохранение для завершения этого ID.")
        draft["stage"] = "cancelled"
        self.store.put(owner, draft)
        if draft.get("identifier"):
            return ("Добавление отменено. ID " + draft["identifier"] + " остаётся зарезервированным. "
                    "Уже загруженные файлы сохранены в Dropbox; таблица не заполнена.")
        return "Добавление отменено."
