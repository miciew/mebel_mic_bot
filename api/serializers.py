"""Public projection only. Never enumerate unknown fields in an HTTP response."""
import math
import re
from urllib.parse import urlsplit

import pandas as pd

from services.card_settings import field_key, get_card_settings
from services.colors import normalize_colors
from services.mechanisms import normalize_mechanism

from api.errors import ApiError
from api.schemas import Product


TEXT_FIELDS = {
    "name": "Название", "category": "Категория", "subcategory": "Подкатегория",
    "availability": "Наличие", "manufacturer": "Производитель", "factory": "Фабрика",
    "delivery_time": "Сроки доставки", "size": "Размер", "description": "Описание",
}
ARRAY_FIELDS = {"materials": "Материал", "rooms": "Комната", "styles": "Стиль"}
# Only known public Product fields may be selected by the sheet setting.
SUMMARY_FIELDS = {
    field_key(column): (key, column, column)
    for key, column in {**TEXT_FIELDS, **ARRAY_FIELDS, "price": "Цена", "colors": "Цвет",
                        "mechanism": "Механизм", "hit": "Хит продаж"}.items()
}
SUMMARY_FIELDS["id"] = ("id", "ID", "Артикул")
QUERY_FIELDS = {
    "ids": "ID", "name": "Название", "category": "Категория", "subcategory": "Подкатегория",
    "sub_category": "Подкатегория", "color": "Цвет", "material": "Материал", "mechanism": "Механизм",
    "style": "Стиль", "room": "Комната", "factory": "Фабрика", "hit": "Хит продаж",
    "min_price": "Цена", "max_price": "Цена",
}


def text(value):
    if value is None or (not isinstance(value, (list, dict, tuple)) and pd.isna(value)):
        return ""
    value = str(value).strip()
    return "" if value.casefold() in ("nan", "none", "null", "<na>") else value


def number(value):
    try:
        if isinstance(value, bool):
            return None
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def values(value):
    return list(dict.fromkeys(part for item in re.split(r"[,;\n]+", text(value)) if (part := text(item))))


def is_true(value):
    return text(value).casefold() in ("да", "true", "1", "yes", "y")


class PublicPolicy:
    def __init__(self):
        settings = get_card_settings()
        self.private = {"опт цена", "публиковать в канал"}
        if settings is not None:
            self.private.update(field_key(field) for field in settings.admin)
        summary = (field_key(field) for field in settings.summary) if settings is not None else ()
        self.summary_fields = tuple(SUMMARY_FIELDS[key] for key in dict.fromkeys(summary)
                                    if key in SUMMARY_FIELDS and self.allows(SUMMARY_FIELDS[key][1]))

    def allows(self, column):
        return field_key(column) not in self.private

    def check_identity(self):
        if not self.allows("ID"):
            raise ApiError(503, "PUBLIC_SCHEMA_UNAVAILABLE", "Публичный каталог временно недоступен")

    def check_query(self, params):
        for key, value in params.items():
            if value is None:
                continue
            column = QUERY_FIELDS.get(key, "Размер" if "_cm" in key or key.startswith("dimension_")
                                      or key in ("corner_size_mode", "exclude_corner") else None)
            # Factory matching also consults Производитель in the existing service.
            if (column and not self.allows(column)) or (key == "factory" and not self.allows("Производитель")):
                raise ApiError(422, "FIELD_NOT_PUBLIC", "Условие использует закрытую характеристику")

    def product(self, product):
        self.check_identity()
        result = {"id": text(product.get("ID"))}
        for key, column in TEXT_FIELDS.items():
            result[key] = text(product.get(column)) if self.allows(column) else ""
        for key, column in ARRAY_FIELDS.items():
            result[key] = values(product.get(column)) if self.allows(column) else []
        result["price"] = number(product.get("Цена")) if self.allows("Цена") else None
        result["colors"] = values(normalize_colors(product.get("Цвет"))) if self.allows("Цвет") else []
        result["mechanism"] = (normalize_mechanism(text(product.get("Механизм")), result["category"]) or ""
                               if self.allows("Механизм") else "")
        result["hit"] = is_true(product.get("Хит продаж")) if self.allows("Хит продаж") else None
        links = []
        if self.allows("Фото"):
            for raw in text(product.get("Фото")).splitlines():
                link = raw.strip()
                try:
                    parsed = urlsplit(link)
                    if parsed.scheme in ("https", "http") and parsed.hostname and not parsed.username:
                        links.append(link)
                except ValueError:
                    continue
        result["photos"] = list(dict.fromkeys(links))
        # Read normalized public values, never raw/unknown sheet fields or Telegram HTML.
        attributes = []
        for key, _column, label in self.summary_fields:
            value = result[key]
            if isinstance(value, list):
                value = ", ".join(value)
            elif isinstance(value, bool):
                value = "Да" if value else "Нет"
            elif key == "price" and value is not None:
                value = f"{value:.2f}".rstrip("0").rstrip(".") + " ₽"
            value = text(value)
            if value:
                if key == "size" and not re.search(r"см\.?$", value, flags=re.I):
                    value += " см"
                attributes.append({"label": label, "value": value})
        result["summary_attributes"] = attributes
        return Product(**result)
