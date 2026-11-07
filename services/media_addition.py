"""Продолжение загрузки медиа существующего товара без повторных файлов и ссылок."""
import asyncio
import hashlib
import time

from services.catalog import reload_catalog_async
from services.dropbox_storage import media_path
from services.product_creation import ProductCreation
from services.product_errors import STAGE
from services.product_media import MAX_MEDIA_BYTES, validate_media
from services.product_sheets import MAX_PRODUCT_MEDIA, media_links


class MediaAddition:
    reason = staticmethod(ProductCreation.reason)

    def __init__(self, sheets, storage, store, lock=None, refresh=reload_catalog_async):
        self.sheets, self.storage, self.store = sheets, storage, store
        self.lock = lock if lock is not None else asyncio.Lock()
        self.refresh = refresh

    @property
    def catalog(self):
        return f"{self.sheets.base}?gid={self.sheets.gid}"

    def current(self, owner, token=None, revision=None):
        draft = self.store.get(owner)
        if not draft or draft["stage"] in ("complete", "cancelled"):
            raise ValueError("Нет активного добавления медиа. Начните /add_media ID.")
        if token is not None and (draft["token"] != token or draft["revision"] != revision):
            raise ValueError("Кнопка устарела. Откройте текущую загрузку командой /add_media.")
        if draft["catalog"] != self.catalog:
            raise ValueError("Таблица изменилась после начала загрузки. Верните прежнюю настройку для завершения.")
        return draft

    async def begin(self, owner, chat, identifier, *, mode=None):
        if mode == "gallery":
            from services.product_gallery import ProductGallery
            return await ProductGallery(self).begin(owner, chat, identifier)
        if mode not in (None, "append", "main_photo"):
            raise ValueError("Неизвестный режим добавления медиа")
        draft = self.store.get(owner)
        if draft and draft["stage"] not in ("complete", "cancelled"):
            draft = self.current(owner)
            if draft["chat"] != chat or identifier and identifier != draft["identifier"]:
                raise ValueError(f"Сначала завершите добавление медиа к ID {draft['identifier']} или отправьте /cancel.")
            if mode is not None and draft.get("mode", "append") != mode:
                raise ValueError("Сначала завершите текущую загрузку или отправьте /cancel.")
            return draft
        if not identifier:
            raise ValueError("Укажите ID товара: /add_media 125")
        STAGE.set("read_media_target")
        product = (await asyncio.to_thread(self.sheets.media_target, identifier))[1]["product"]
        if len(media_links(product)) >= MAX_PRODUCT_MEDIA:
            raise ValueError("У товара уже 30 файлов. Добавить больше нельзя.")
        return self.store.create(owner, chat, identifier, self.catalog, product, mode=mode or "append")

    def collect(self, owner, message):
        draft = self.current(owner)
        if draft.get("mode") == "gallery":
            raise ValueError("Используйте кнопки управления галереей")
        if draft["stage"] != "collecting":
            raise ValueError("Сохранение уже началось. Нажмите «Готово», чтобы продолжить его.")
        if any(item["message"] == message.message_id for item in draft["media"]):
            return draft
        if draft.get("mode") == "main_photo":
            if getattr(message, "media_group_id", None) or message.video:
                raise ValueError("Для главного фото пришлите одну фотографию, без альбома и видео.")
            if draft["media"]:
                raise ValueError("Главное фото уже принято. Нажмите «Готово» для повторной попытки или /cancel.")
        file = message.photo[-1] if message.photo else message.video or message.document
        if not file:
            raise ValueError("Пришлите фото или видео, затем нажмите «Готово».")
        if (file.file_size or 0) > MAX_MEDIA_BYTES:
            raise ValueError("Файл больше 20 МБ — уменьшите размер и отправьте снова.")
        if len(media_links(draft["product"])) + len(draft["media"]) >= MAX_PRODUCT_MEDIA:
            raise ValueError("На один товар можно добавить до 30 файлов.")
        draft["media"].append({"message": message.message_id, "file_id": file.file_id})
        draft["media"].sort(key=lambda item: item["message"])
        draft["received_at"] = time.time()
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    async def finish(self, owner, draft, total):
        draft.update(stage="complete", total=total)
        self.store.put(owner, draft)
        # Запись в Sheets уже подтверждена. Сбой обновления кэша не откатывает загрузку.
        try:
            draft["cache_refreshed"] = bool(await self.refresh())
        except Exception:
            draft["cache_refreshed"] = False
        self.store.put(owner, draft)
        return draft

    async def save(self, bot, owner, draft):
        if draft["stage"] not in ("collecting", "saving"):
            raise ValueError("Добавление медиа уже завершено.")
        if draft["catalog"] != self.catalog:
            raise ValueError("Таблица изменилась после начала загрузки.")
        if not draft["media"]:
            raise ValueError("Пришлите хотя бы одну фотографию или видео.")
        main_photo = draft.get("mode") == "main_photo"
        if main_photo and len(draft["media"]) != 1:
            raise ValueError("Для главного фото нужна ровно одна фотография.")
        if draft["stage"] == "collecting":
            if not main_photo and time.time() - draft.get("received_at", 0) < 1.5:
                raise ValueError("Дождитесь окончания приёма альбома и нажмите «Готово» ещё раз.")
            STAGE.set("check_dropbox_config")
            self.storage.check_config()
            product = (await asyncio.to_thread(self.sheets.media_target, draft["identifier"]))[1]["product"]
            if len(media_links(product)) + len(draft["media"]) > MAX_PRODUCT_MEDIA:
                raise ValueError("Список медиа товара изменился. Общий лимит — 30 файлов.")
            # Проверяем весь пакет до первой загрузки и фиксируем имена для повторов.
            for index, item in enumerate(draft["media"], 1):
                STAGE.set("download_and_validate_media")
                data = await ProductCreation.read_media(bot, item)
                kind, extension = await asyncio.to_thread(validate_media, data)
                if main_photo and kind != "photo":
                    raise ValueError("Главным фото может быть только фотография JPEG, PNG или WEBP.")
                item.update(hash=hashlib.sha256(data).hexdigest(), kind=kind,
                            path=media_path(product, draft["identifier"], index, extension, draft["token"]))
                del data
            draft.update(stage="saving", product=product)
            self.store.put(owner, draft)
        for item in draft["media"]:
            if item.get("url"):
                continue
            STAGE.set("download_media_for_upload")
            data = await ProductCreation.read_media(bot, item)
            await asyncio.to_thread(validate_media, data)
            if hashlib.sha256(data).hexdigest() != item["hash"]:
                raise ValueError("Содержимое файла изменилось после начала загрузки.")
            STAGE.set("upload_dropbox")
            item["url"] = await asyncio.to_thread(self.storage.upload, item["path"], data)
            self.store.put(owner, draft)
            del data
        draft["write_attempted"] = True
        self.store.put(owner, draft)
        STAGE.set("prepend_media_google_sheets" if main_photo else "append_media_google_sheets")
        write_media = self.sheets.prepend_media if main_photo else self.sheets.append_media
        total = await asyncio.to_thread(write_media, draft["identifier"],
                                        [item["url"] for item in draft["media"]])
        return await self.finish(owner, draft, total)

    async def cancel(self, owner, draft):
        if draft.get("mode") == "gallery":
            from services.product_gallery import ProductGallery
            return await ProductGallery(self).close(owner, draft, cancelled=True)
        if draft.get("write_attempted"):
            product = (await asyncio.to_thread(self.sheets.media_target, draft["identifier"]))[1]["product"]
            links = media_links(product)
            if all(item.get("url") in links for item in draft["media"]):
                if draft.get("mode") == "main_photo" and links[:1] != [draft["media"][0]["url"]]:
                    raise ValueError("Главное фото не подтверждено. Повторите «Готово».")
                return await self.finish(owner, draft, len(links))
            raise ValueError("Результат записи ещё не подтверждён. Повторите «Готово» для завершения.")
        draft["stage"] = "cancelled"
        self.store.put(owner, draft)
        return draft
