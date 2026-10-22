"""Проверка всех фото до первой отправки; загрузка проверенных байтов в Telegram."""
import asyncio
import io
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import aiohttp
from PIL import Image

MAX_PHOTO_BYTES = 10 * 1024 * 1024

ORDER_FOOTER = """_________________________________

Для заказа пришлите нам ссылку / скрин / ID на товар в ватсап:

➖ https://wa.me/+79270677177
➖ https://wa.me/+79270677177

➖ https://wa.me/+79899150101
➖ https://wa.me/+79899150101

➖ https://wa.me/ +79280851031
➖ https://wa.me/ +79280851031"""


def hashtag(value):
    return re.sub(r"[^\w]", "", re.sub(r"\s+", "_", str(value).strip()), flags=re.UNICODE)


def price(value):
    text = re.sub(r"(?:руб\.?|р\.|₽|\s)", "", str(value), flags=re.I)
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", text):
        text = text.replace(".", "").replace(",", "")
    elif "." in text and "," in text:
        grouping = "," if text.rfind(".") > text.rfind(",") else "."
        text = text.replace(grouping, "")
    try:
        amount = Decimal(text.replace(",", "."))
        if not amount.is_finite() or amount < 0:
            raise InvalidOperation
    except InvalidOperation:
        raise ValueError("Цена отсутствует или имеет некорректный формат") from None
    return f"{amount:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",") + " руб"


def format_channel_product(product):
    identifier = str(product.get("ID", product.get("id", ""))).strip()
    name = str(product.get("Название", "")).strip()
    if not name or not identifier:
        raise ValueError("Отсутствует ID или название товара")
    if not hashtag(identifier):
        raise ValueError("ID невозможно представить хештегом")
    lines = [f"Название: {name}\n", f"ID: #{hashtag(identifier)}"]
    subcategory = hashtag(product.get("Подкатегория", ""))
    if subcategory:
        lines.append(f"Тип: #{subcategory}")
    colors = [hashtag(color) for color in re.split(r"[,;\n]+", str(product.get("Цвет") or ""))]
    colors = [f"#{color}" for color in colors if color]
    if colors:
        lines.append("Цвет: " + " ".join(colors))
    manufacturer = hashtag(product.get("Производитель") or "")
    if manufacturer:
        lines.append(f"Производитель: #{manufacturer}")
    factory = hashtag(product.get("Фабрика") or "")
    if factory:
        lines.append(f"Фабрика: #{factory}")
    return ("\n".join(lines) + "\n\n" + str(product.get("Описание", ""))
            + "\n\n✅ Цена: " + price(product.get("Цена", "")) + "\n\n" + ORDER_FOOTER)


def split_text(text, limit=4000):
    """Лимит в UTF-16; не обрезаем описание и не разделяем символы emoji."""
    chunks, current, size = [], [], 0
    for char in text:
        length = len(char.encode("utf-16-le")) // 2
        if size + length > limit:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += length
    if current:
        chunks.append("".join(current))
    return chunks


def photo_urls(product):
    urls = [line.strip() for line in str(product.get("Фото", "")).splitlines() if line.strip()]
    if not urls:
        raise ValueError("Отсутствуют фотографии")
    result = []
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Некорректная ссылка в поле «Фото»")
        if parsed.hostname in ("www.dropbox.com", "dropbox.com"):
            query = dict(parse_qsl(parsed.query))
            query.pop("dl", None)
            query["raw"] = "1"
            url = urlunparse(parsed._replace(query=urlencode(query)))
        result.append(url)
    return result


def validate_image(data):
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            # MPO — JPEG с дополнительными данными камеры; основной кадр остаётся JPEG.
            if image.format not in ("JPEG", "MPO", "PNG", "WEBP") or (
                image.format != "MPO" and getattr(image, "is_animated", False)
            ):
                raise ValueError("Нужна статичная фотография JPEG, PNG или WEBP")
            if min(width, height) <= 0 or width + height > 10000 or max(width, height) / min(width, height) > 20:
                raise ValueError("Размеры фото не подходят для Telegram")
            image.verify()
    except ValueError:
        raise
    except Exception:
        raise ValueError("Файл по ссылке не является корректной фотографией") from None


async def download_photos(urls):
    from services.product_media import MAX_MEDIA_BYTES, validate_media
    photos = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as session:
        for index, url in enumerate(urls, 1):
            try:
                async with session.get(url) as response:
                    if response.status != 200:
                        raise ValueError(f"HTTP {response.status}")
                    data = bytearray()
                    async for block in response.content.iter_chunked(65536):
                        data.extend(block)
                        if len(data) > MAX_MEDIA_BYTES:
                            raise ValueError("Медиа больше 20 МБ")
                await asyncio.to_thread(validate_media, bytes(data))
                photos.append(bytes(data))
            except Exception as error:
                # Не включаем URL с возможными секретными параметрами в уведомление.
                reason = str(error) if isinstance(error, ValueError) else type(error).__name__
                raise ValueError(f"Фото №{index}: {reason}") from None
    return photos


def publication_plan(text, photo_count):
    caption = text if len(text.encode("utf-16-le")) // 2 <= 1024 else None
    plan = [{"kind": "photos", "start": i, "end": min(i + 10, photo_count),
             "caption": caption if i == 0 else None} for i in range(0, photo_count, 10)]
    if caption is None:
        plan.extend({"kind": "text", "text": part} for part in split_text(text))
    return plan
