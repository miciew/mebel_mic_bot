"""Явная сортировка всей подходящей выдачи до применения лимита."""
import re

from services.dictionaries import CATEGORY_ALIASES, SUBCATEGORY_ALIASES
from services.name_search import normalize_name
from services.product_parser import numeric_price

SORT_OPTIONS = {"price_asc": "Сначала дешевле", "price_desc": "Сначала дороже"}
RELEVANCE_FIELDS = {
    "category": ("Категория",),
    "sub_category": ("Подкатегория", "search_subcategory"),
    "color": ("Цвет", "search_color"),
    "material": ("Материал", "search_material"),
    "mechanism": ("Механизм",),
    "factory": ("Фабрика", "Производитель"),
    "style": ("Стиль",),
    "room": ("Комната",),
    "availability": ("Наличие",),
}


def _parts(value):
    values = value if isinstance(value, (list, tuple, set)) else (value,)
    return tuple(
        part for item in values if item is not None
        for part in (re.sub(r"^(?:мебельная фабрика|фабрика|производитель)\s+", "", normalize_name(value))
                     for value in re.split(r"[,;]", str(item)))
        if part
    )


def _model_names(product, params):
    title = normalize_name(product.get("Название"))
    aliases = set(CATEGORY_ALIASES)
    aliases.update(alias for values in SUBCATEGORY_ALIASES.values() for alias in values)
    if params.get("category"):
        aliases.add(str(params["category"]))
    core = title
    for alias in sorted(aliases, key=lambda value: len(normalize_name(value)), reverse=True):
        prefix = normalize_name(alias)
        if prefix and core.startswith(prefix + " "):
            core = core[len(prefix):].strip()
    return title, core, re.sub(r"\s+\d+$", "", core)


def _relevance_key(product, params):
    """Сильнее оценивает точное название и точные значения явных фильтров."""
    name = normalize_name(params.get("name"))
    title, core, base = _model_names(product, params)
    name_exact = int(bool(name) and name in (title, core, base))
    name_words = set(name.split())
    name_coverage = len(name_words & set(title.split())) / len(name_words) if name_words else 0

    exact_fields = matched_fields = 0
    for key, columns in RELEVANCE_FIELDS.items():
        requested = _parts(params.get(key))
        if not requested:
            continue
        if key == "factory":
            actual = tuple(part for column in columns for part in _parts(product.get(column)))
        else:
            column = next((column for column in columns
                           if normalize_name(product.get(column))), None)
            if not column:
                continue
            actual = _parts(product.get(column))
        if all(any(value == part or f" {value} " in f" {part} " for part in actual)
               for value in requested):
            matched_fields += 1
            if set(requested) == set(actual):
                exact_fields += 1

    return -name_exact, -name_coverage, -exact_fields, -matched_fields


def rank_search_products(products, params):
    """Ранжирует уже отфильтрованных кандидатов, сохраняя исходный порядок при равенстве."""
    return sorted(products, key=lambda product: _relevance_key(product, params))


def sort_search_products(products, order, params=None):
    if order not in SORT_OPTIONS:
        return list(products)

    params = params or {}

    def key(product):
        try:
            price = numeric_price(product.get("Цена"))
        except (ValueError, TypeError):
            price_key = True, 0
        else:
            price_key = False, price if order == "price_asc" else -price
        return price_key + _relevance_key(product, params)

    # Цена главная; при равной цене выше товар с более точным совпадением.
    return sorted(products, key=key)
