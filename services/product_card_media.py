"""Один альбом с общей подписью для карточки товара."""
import asyncio
from html import unescape
import logging
import re

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo

from services.diagnostics import bot_diagnostics
from services.product_media import is_video, video_url
from services.publication_media import download_photos, photo_urls
from services.text_delivery import split_card_html
from services.telegram_media_cache import get_media_cache, MediaCacheSession
from services.waiting import search_stage

logger = logging.getLogger(__name__)
ALBUM_LIMIT = 10
CAPTION_LIMIT = 1024


def card_caption(text):
    """Formatter HTML содержит только <b>; сохраняем целые теги и entities."""
    visible = unescape(re.sub(r"</?b>", "", text))
    if len(visible.encode("utf-16-le")) // 2 <= CAPTION_LIMIT:
        return text
    lines = text.splitlines()
    price = next((line for line in lines if line.startswith("💰 ")), "")
    # Сохраняем цену даже при длинных характеристиках перед ней.
    price = split_card_html(price, limit=200)[0] if price else ""
    footer = "\n… Полная информация — в «Подробнее»."
    if price:
        footer = "\n\n" + price + footer
    budget = CAPTION_LIMIT - len(footer.encode("utf-16-le")) // 2
    body = "\n".join(line for line in lines if not line.startswith("💰 ")) or "Информация о товаре"
    return split_card_html(body, limit=budget)[0].rstrip() + footer


def card_media_urls(product):
    """Первые десять различных ссылок в порядке каталога, включая видео."""
    urls = []
    for line in str(product.get("Фото") or "").splitlines():
        try:
            url = photo_urls({"Фото": line.strip()})[0]
        except ValueError:
            continue
        if url not in urls:
            urls.append(url)
        if len(urls) == ALBUM_LIMIT:
            break
    return urls


async def _send(target, items, caption, keyboard):
    if len(items) == 1:
        media, video = items[0]
        sender = target.answer_video if video else target.answer_photo
        sent = await sender(
            **({"video": media} if video else {"photo": media}),
            caption=caption, parse_mode="HTML", reply_markup=keyboard,
        )
        return [sent]
    media = [
        (InputMediaVideo if video else InputMediaPhoto)(
            media=item, caption=caption if index == 0 else None, parse_mode="HTML",
        )
        for index, (item, video) in enumerate(items)
    ]
    return await target.answer_media_group(media=media)


async def send_card_media(target, product, text, keyboard):
    """Возвращает сообщения медиа; кнопки альбома отправляет вызывающий код.

    Только явный отказ Telegram допускает повтор загрузкой файлов. При таймауте
    результат неизвестен: повторная отправка альбома может создать дубли.
    """
    urls = card_media_urls(product)
    if not urls:
        return []
    search_stage("Отправляю фотографии…", slow_text="Ожидаю файлы…")
    caption = card_caption(text)
    bot_id = getattr(getattr(target, "bot", None), "id", None)
    cache = MediaCacheSession(get_media_cache(), bot_id, urls)
    cached = cache.cached

    async def deliver(items, sources):
        sent = await _send(target, items, caption, keyboard)
        cache.remember(sources, sent)
        return sent

    try:
        return await deliver([cached.get(url, (url, video_url(url))) for url in urls], urls)
    except TelegramBadRequest:
        pass
    except Exception as error:
        bot_diagnostics.record_error("Отправка альбома товара", error)
        logger.warning("Отправка карточки: %s", type(error).__name__)
        return []

    semaphore = asyncio.Semaphore(3)

    async def download(index, url):
        async with semaphore:
            try:
                data = (await download_photos([url]))[0]
                video = is_video(data)
                file = BufferedInputFile(data, filename=f"product_{index}.{'mp4' if video else 'jpg'}")
                return url, file, video
            except Exception as error:
                logger.warning("Загрузка медиа карточки №%s: %s", index, type(error).__name__)
                return None

    if cached:
        # Альбом не указывает надёжно, какой file_id отклонён. Изолируем файлы
        # одиночными отправками и перезагружаем только действительно отклонённый.
        sent = []
        for index, url in enumerate(urls, 1):
            item = cached.get(url)
            if item is None:
                downloaded = await download(index, url)
                if downloaded is None:
                    continue
                _, file, video = downloaded
                item = file, video
            try:
                try:
                    messages = await _send(target, [item], None if sent else caption, keyboard)
                except TelegramBadRequest:
                    if url not in cached:
                        raise
                    cache.forget(url)
                    downloaded = await download(index, url)
                    if downloaded is None:
                        continue
                    _, file, video = downloaded
                    messages = await _send(target, [(file, video)], None if sent else caption, keyboard)
                cache.remember([url], messages)
                sent.extend(messages)
            except Exception as error:
                bot_diagnostics.record_error("Отправка медиа товара", error)
                logger.warning("Медиа карточки №%s: %s", index, type(error).__name__)
        return sent

    items = [item for item in await asyncio.gather(
        *(download(index, url) for index, url in enumerate(urls, 1))
    ) if item is not None]
    if not items:
        return []
    try:
        return await deliver([(file, video) for _, file, video in items], [url for url, _, _ in items])
    except Exception as error:
        bot_diagnostics.record_error("Отправка альбома товара", error)
        logger.warning("Отправка загруженной карточки: %s", type(error).__name__)
        return []
