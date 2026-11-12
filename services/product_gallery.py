"""Постоянная галерея поверх существующих черновиков и блокировки медиа."""
import asyncio
from uuid import uuid4

from services.product_media import validate_media
from services.product_sheets import GalleryConflict, media_links
from services.publication_media import download_photos, photo_urls
from services.telegram_media_cache import invalidate_removed_media


class ProductGallery:
    def __init__(self, media_addition):
        self.media = media_addition
        self.store, self.sheets = media_addition.store, media_addition.sheets

    def current(self, owner, token=None, revision=None):
        draft = self.media.current(owner, token, revision)
        if draft.get("mode") != "gallery":
            raise ValueError("Сначала завершите текущую операцию с медиа")
        return draft

    async def begin(self, owner, chat, identifier):
        previous = self.store.get(owner)
        if previous and previous["stage"] not in ("complete", "cancelled"):
            draft = self.current(owner)
            if draft["chat"] != chat or draft["identifier"] != identifier:
                raise ValueError("Сначала закройте текущую галерею")
            return draft
        product = (await asyncio.to_thread(self.sheets.media_target, identifier))[1]["product"]
        draft = self.store.create(owner, chat, identifier, self.media.catalog, product, mode="gallery")
        draft.update(stage="browsing", gallery_links=media_links(product), gallery_index=0)
        self.store.put(owner, draft)
        return draft

    def update(self, owner, draft, **changes):
        draft.update(changes)
        draft["revision"] += 1
        self.store.put(owner, draft)
        return draft

    def move(self, owner, draft, offset):
        if draft["stage"] != "browsing" or not draft["gallery_links"]:
            raise ValueError("Сначала завершите текущее действие с файлом")
        return self.update(owner, draft, gallery_index=(draft["gallery_index"] + offset) % len(draft["gallery_links"]))

    def confirm_delete(self, owner, draft):
        if draft["stage"] != "browsing" or not draft["gallery_links"]:
            raise ValueError("Нет выбранного файла")
        return self.update(owner, draft, stage="confirm_delete")

    def keep(self, owner, draft):
        if draft["stage"] != "confirm_delete":
            raise ValueError("Подтверждение удаления устарело")
        return self.update(owner, draft, stage="browsing")

    async def make_main(self, owner, draft):
        if draft["stage"] != "browsing" or not draft["gallery_links"]:
            raise ValueError("Нет выбранной фотографии")
        index = draft["gallery_index"]
        url = draft["gallery_links"][index]
        # Тип проверяется по содержимому, а не только расширению ссылки.
        data = (await download_photos(photo_urls({"Фото": url})))[0]
        kind, _ = await asyncio.to_thread(validate_media, data)
        if kind != "photo":
            raise ValueError("Главным фото может быть только фотография")
        links = list(draft["gallery_links"])
        links.insert(0, links.pop(index))
        return await self.write(owner, draft, links, "main", 0)

    async def delete(self, owner, draft):
        if draft["stage"] != "confirm_delete" or not draft["gallery_links"]:
            raise ValueError("Сначала подтвердите удаление выбранного файла")
        links = list(draft["gallery_links"])
        links.pop(draft["gallery_index"])
        return await self.write(owner, draft, links, "delete", min(draft["gallery_index"], max(0, len(links) - 1)))

    async def write(self, owner, draft, wanted, action, index):
        operation = {"token": uuid4().hex, "before": list(draft["gallery_links"]),
                     "after": wanted, "action": action, "index": index}
        self.update(owner, draft, stage="saving", operation=operation)
        return await self.retry(owner, draft)

    async def retry(self, owner, draft):
        if draft["stage"] != "saving" or not draft.get("operation"):
            raise ValueError("Нет незавершённого сохранения")
        operation = draft["operation"]
        try:
            await asyncio.to_thread(self.sheets.replace_gallery, draft["identifier"],
                                    operation["before"], operation["after"])
        except GalleryConflict:
            self.update(owner, draft, stage="conflict")
            raise
        invalidate_removed_media(operation["before"], operation["after"], identifier=draft["identifier"])
        self.update(owner, draft, stage="browsing", gallery_links=operation["after"],
                    gallery_index=operation["index"], last_operation=operation, operation=None)
        draft["product"]["Фото"] = "\n".join(draft["gallery_links"])
        try:
            draft["cache_refreshed"] = bool(await self.media.refresh())
        except Exception:
            draft["cache_refreshed"] = False
        self.store.put(owner, draft)
        return draft

    async def refresh(self, owner, draft):
        if draft["stage"] == "saving":
            return await self.retry(owner, draft)
        product = (await asyncio.to_thread(self.sheets.media_target, draft["identifier"]))[1]["product"]
        links = media_links(product)
        invalidate_removed_media(draft["gallery_links"], links, identifier=draft["identifier"])
        return self.update(owner, draft, stage="browsing", product=product, gallery_links=links,
                           gallery_index=min(draft["gallery_index"], max(0, len(links) - 1)),
                           last_operation=draft.get("operation") or draft.get("last_operation"), operation=None)

    async def close(self, owner, draft, *, cancelled=False):
        if draft["stage"] == "saving":
            current = media_links((await asyncio.to_thread(self.sheets.media_target, draft["identifier"]))[1]["product"])
            if current != draft["operation"]["after"]:
                raise ValueError("Сохранение не подтверждено. Нажмите «Повторить сохранение» перед выходом.")
            invalidate_removed_media(draft["operation"]["before"], current, identifier=draft["identifier"])
        product = draft["product"] if cancelled else (
            await asyncio.to_thread(self.sheets.media_target, draft["identifier"]))[1]["product"]
        if cancelled and draft["stage"] == "saving":
            product = dict(product, Фото="\n".join(draft["operation"]["after"]))
        links = media_links(product)
        return self.update(owner, draft, stage="cancelled" if cancelled else "complete", product=product,
                           gallery_links=links, total=len(links),
                           last_operation=draft.get("operation") or draft.get("last_operation"), operation=None)
