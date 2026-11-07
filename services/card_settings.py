"""Настройки карточек и лимита подбора из листа «Данные»; чтение из кэша."""
import asyncio
from dataclasses import dataclass, replace
import logging
import re

from config import DOC_SHEETS_URL, GOOGLE_SERVICE_ACCOUNT_FILE, PUBLICATION_DATA_SHEET
from services.publication_sheets import PublicationSheets, normalized
from services.search_settings import (FILTER_SETTINGS_SHEET, parse_filter_settings, install_search_fields)

logger = logging.getLogger(__name__)
SETTINGS_TIMEOUT = 60
SEARCH_LIMIT_HEADER = "Количество товаров в выдаче"
DEFAULT_SEARCH_LIMIT = 10
HEADERS = (
    "Характеристики в описании товара",
    "Характеристики в карточке товара",
    "Характеристики для админов",
)


def field_key(value):
    key = normalized(value)
    return {
        "артикул": "id", "article": "id",
        "наименование": "название", "name": "название",
        "price": "цена", "mechanism": "механизм",
        "description": "описание", "available": "наличие",
        "в наличии": "наличие", "size": "размер",
        "delivery_time": "сроки доставки",
    }.get(key, key)


def split_fields(value):
    result, seen = [], set()
    for field in re.split(r"[,;\n]+", str(value or "")):
        field = field.strip()
        key = field_key(field)
        if key and key not in seen:
            result.append(field)
            seen.add(key)
    return tuple(result)


@dataclass(frozen=True)
class CardSettings:
    summary: tuple[str, ...]
    details: tuple[str, ...]
    admin: tuple[str, ...]
    search_limit: int | None = None
    search_fields: tuple[str, ...] | None = None


_settings = None
_search_limit = DEFAULT_SEARCH_LIMIT


def get_card_settings():
    return _settings


def get_search_limit():
    """Лимит только для «Подобрать мебель», без сетевого запроса."""
    return _search_limit


def parse_search_limit(values):
    if len(values) < 2:
        return None
    headers = [normalized(value) for value in values[0]]
    key = normalized(SEARCH_LIMIT_HEADER)
    if key not in headers:
        return None
    if headers.count(key) != 1:
        logger.warning("Лимит подбора не обновлён: повторяется колонка «%s»", SEARCH_LIMIT_HEADER)
        return None
    index = headers.index(key)
    value = str(values[1][index]).strip() if index < len(values[1]) else ""
    if not re.fullmatch(r"[0-9]+", value) or not value.strip("0") or len(value) > 100:
        logger.warning("Лимит подбора не обновлён: нужно положительное целое число в «%s»", SEARCH_LIMIT_HEADER)
        return None
    return int(value)


def parse_card_settings(values):
    if len(values) < 2:
        raise ValueError("Нет строки настроек карточек на листе «Данные»")
    headers = [normalized(value) for value in values[0]]
    selections = []
    for header in HEADERS:
        key = normalized(header)
        if headers.count(key) != 1:
            raise ValueError(f"Нужна одна колонка «{header}»")
        index = headers.index(key)
        selections.append(split_fields(values[1][index] if index < len(values[1]) else ""))
    return CardSettings(*selections, search_limit=parse_search_limit(values))


def _install_settings(settings):
    global _settings, _search_limit
    _settings = settings
    if settings.search_limit is not None:
        _search_limit = settings.search_limit
    install_search_fields(settings.search_fields)


def fetch_card_settings():
    sheets = PublicationSheets(DOC_SHEETS_URL, GOOGLE_SERVICE_ACCOUNT_FILE, PUBLICATION_DATA_SHEET)
    try:
        settings = parse_card_settings(sheets._values(sheets.data_sheet))
        try:
            fields = parse_filter_settings(sheets._values(FILTER_SETTINGS_SHEET))
            settings = replace(settings, search_fields=fields)
        except Exception as error:
            logger.warning("Параметры фильтра поиска не обновлены (%s); сохранён предыдущий кэш", type(error).__name__)
        return settings
    finally:
        sheets.close()


def refresh_card_settings():
    try:
        _install_settings(fetch_card_settings())
    except Exception as error:
        logger.warning("Настройки карточек не обновлены (%s); сохранён предыдущий кэш", type(error).__name__)


async def refresh_card_settings_async():
    try:
        settings = await asyncio.wait_for(asyncio.to_thread(fetch_card_settings), SETTINGS_TIMEOUT)
        _install_settings(settings)
    except Exception as error:
        logger.warning("Настройки карточек не обновлены (%s); сохранён предыдущий кэш", type(error).__name__)
