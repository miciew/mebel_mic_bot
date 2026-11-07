"""Выбранные поля панели поиска из множественного списка настроек бота."""
import logging
import re

from services.publication_sheets import normalized

logger = logging.getLogger(__name__)
FILTER_SETTINGS_SHEET = "Настройки бота"
FILTER_SETTINGS_HEADER = "Параметры для фильтра в поиске"
DEFAULT_FIELDS = ("name", "sub_category", "budget", "color", "dimensions")
FIELD_ALIASES = {
    "модель": "name", "название": "name", "наименование": "name",
    "категория": "category", "подкатегория": "sub_category",
    "бюджет": "budget", "цена": "budget", "цвет": "color", "цвета": "color",
    "размер": "dimensions", "размеры": "dimensions",
    "фабрика": "factory", "производитель": "factory", "производство": "factory",
    "фабрика / производитель": "factory",
    "материал": "material", "механизм": "mechanism", "стиль": "style", "комната": "room",
    "наличие": "availability",
}
_fields = None


def parse_filter_settings(values):
    if len(values) < 2:
        raise ValueError("Нет строки параметров фильтра поиска")
    headers = [normalized(value) for value in values[0]]
    header = normalized(FILTER_SETTINGS_HEADER)
    if headers.count(header) != 1:
        raise ValueError(f"Нужна одна колонка «{FILTER_SETTINGS_HEADER}»")
    index = headers.index(header)
    text = str(values[1][index] if index < len(values[1]) else "").strip()
    result = []
    for label in re.split(r"[,;\n]+", text):
        if not label.strip():
            continue
        field = FIELD_ALIASES.get(normalized(label))
        if field is None:
            logger.warning("Поле «%s» не поддерживается в панели поиска", label.strip())
        elif field not in result:
            result.append(field)
    if text and not result:
        raise ValueError("В настройке фильтра поиска нет поддерживаемых полей")
    return tuple(result)


def install_search_fields(fields):
    global _fields
    if fields is not None:
        _fields = tuple(fields)


def get_search_fields():
    return _fields if _fields is not None else DEFAULT_FIELDS
