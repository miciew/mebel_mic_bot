"""Отправка доступных медиа карточки файлами вместо внешних URL."""
import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo

from services.product_media import is_video
from services.publication_media import download_photos, photo_urls

logger = logging.getLogger(__name__)


async def send_detail_media(message, product):
    urls = [line.strip() for line in str(product.get("Фото") or "").splitlines() if line.strip()]
    failed = []

    async def send_one(index, data):
        video = is_video(data)
        file = BufferedInputFile(data, filename=f"media_{index}.{'mp4' if video else 'jpg'}")
        try:
            if video:
                await message.answer_video(video=file)
            else:
                await message.answer_photo(photo=file)
        except Exception as error:
            failed.append(index)
            logger.warning("Медиа карточки №%s: %s", index, type(error).__name__)

    for start in range(0, len(urls), 10):
        available = []
        for index, url in enumerate(urls[start:start + 10], start + 1):
            try:
                normalized = photo_urls({"Фото": url})
                data = (await download_photos(normalized))[0]
                available.append((index, data))
            except Exception as error:
                failed.append(index)
                logger.warning("Загрузка медиа карточки №%s: %s", index, type(error).__name__)
        if len(available) == 1:
            await send_one(*available[0])
        elif available:
            media = []
            for index, data in available:
                video = is_video(data)
                file = BufferedInputFile(data, filename=f"media_{index}.{'mp4' if video else 'jpg'}")
                media.append((InputMediaVideo if video else InputMediaPhoto)(media=file))
            try:
                await message.answer_media_group(media=media)
            except TelegramBadRequest:
                # Telegram отклонил альбом: отправляем отдельно, чтобы изолировать плохой файл.
                for item in available:
                    await send_one(*item)
            except Exception as error:
                # При неизвестном результате отправки не повторяем альбом вслепую.
                failed.extend(index for index, _ in available)
                logger.warning("Отправка альбома карточки: %s", type(error).__name__)
    return sorted(failed)
