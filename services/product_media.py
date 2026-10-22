"""Проверка загруженных файлов и поддержка смешанных фото/видео."""
import io
from urllib.parse import urlparse

from PIL import Image

from services.publication_media import validate_image, MAX_PHOTO_BYTES

MAX_MEDIA_BYTES = 20 * 1024 * 1024


def is_video(data):
    return len(data) >= 12 and data[4:8] == b"ftyp"


def mp4_boxes(data):
    offset = 0
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        kind, header = data[offset + 4:offset + 8], 8
        if size == 1:
            if offset + 16 > len(data):
                raise ValueError("Повреждённое видео MP4")
            size, header = int.from_bytes(data[offset + 8:offset + 16], "big"), 16
        elif size == 0:
            size = len(data) - offset
        if size < header or offset + size > len(data):
            raise ValueError("Повреждённое видео MP4")
        yield kind, data[offset + header:offset + size]
        offset += size
    if offset != len(data):
        raise ValueError("Повреждённое видео MP4")


def has_video_track(moov):
    for kind, track in mp4_boxes(moov):
        if kind == b"trak":
            for subkind, media in mp4_boxes(track):
                if subkind == b"mdia":
                    for atom, payload in mp4_boxes(media):
                        if atom == b"hdlr" and payload[8:12] == b"vide":
                            return True
    return False


def validate_media(data):
    if not data or len(data) > MAX_MEDIA_BYTES:
        raise ValueError("Файл пуст или больше 20 МБ")
    if is_video(data):
        boxes = dict(mp4_boxes(data))
        brands = boxes.get(b"ftyp", b"")
        if (not boxes.get(b"mdat") or not has_video_track(boxes.get(b"moov", b""))
                or not any(brand in brands for brand in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V "))):
            raise ValueError("Нужно видео MP4 с видеодорожкой. Отправьте его как видео Telegram.")
        return "video", "mp4"
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("Фото больше 10 МБ")
    validate_image(data)
    with Image.open(io.BytesIO(data)) as picture:
        return "photo", {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp"}[picture.format]


def video_url(url):
    # Новые имена получены только после проверки содержимого validate_media.
    return urlparse(url).path.casefold().endswith(".mp4")
