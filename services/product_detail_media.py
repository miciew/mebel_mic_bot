"""Полная галерея с общим кешем file_id карточки товара."""
import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo

from services.product_media import is_video
from services.publication_media import download_photos, photo_urls
from services.telegram_media_cache import get_media_cache, MediaCacheSession

logger = logging.getLogger(__name__)


async def send_detail_media(message, product):
    urls = [line.strip() for line in str(product.get("Фото") or "").splitlines() if line.strip()]
    failed = []
    normalized = {}
    for index, url in enumerate(urls, 1):
        try:
            normalized[index] = photo_urls({"Фото": url})[0]
        except ValueError:
            failed.append(index)
    cache = MediaCacheSession(get_media_cache(), getattr(getattr(message, "bot", None), "id", None),
                              normalized.values())

    async def download(index, url):
        data = (await download_photos([url]))[0]
        video = is_video(data)
        file = BufferedInputFile(data, filename=f"media_{index}.{'mp4' if video else 'jpg'}")
        return file, video

    async def send_one(index, url, item):
        async def send(item):
            file, video = item
            if video:
                return await message.answer_video(video=file)
            return await message.answer_photo(photo=file)

        try:
            try:
                sent = await send(item)
            except TelegramBadRequest:
                if url not in cache.cached:
                    raise
                cache.forget(url)
                sent = await send(await download(index, url))
            cache.remember([url], [sent])
        except Exception as error:
            failed.append(index)
            logger.warning("Медиа карточки №%s: %s", index, type(error).__name__)

    for start in range(0, len(urls), 10):
        available = []
        for index, url in enumerate(urls[start:start + 10], start + 1):
            if index not in normalized:
                continue
            url = normalized[index]
            try:
                item = cache.cached.get(url)
                if item is None:
                    item = await download(index, url)
                available.append((index, url, item))
            except Exception as error:
                failed.append(index)
                logger.warning("Загрузка медиа карточки №%s: %s", index, type(error).__name__)
        if len(available) == 1:
            await send_one(*available[0])
        elif available:
            media = []
            for index, url, (file, video) in available:
                media.append((InputMediaVideo if video else InputMediaPhoto)(media=file))
            try:
                sent = await message.answer_media_group(media=media)
                cache.remember([url for _, url, _ in available], sent)
            except TelegramBadRequest:
                # Telegram отклонил альбом: отправляем отдельно, чтобы изолировать плохой файл.
                for item in available:
                    await send_one(*item)
            except Exception as error:
                # При неизвестном результате отправки не повторяем альбом вслепую.
                failed.extend(index for index, _, _ in available)
                logger.warning("Отправка альбома карточки: %s", type(error).__name__)
    return sorted(failed)
