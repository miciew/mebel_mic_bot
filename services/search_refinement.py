"""Уточнения поверх исходного запроса, до ограничения поисковой выдачи."""
from copy import deepcopy
import re

from services.colors import normalize_colors
from services.price_input import parse_price_answer
from services.unified_search import candidate_catalog


FIELDS = {"sub_category": "Подкатегория", "color": "Цвет", "budget": "Бюджет", "availability": "Наличие"}
BUDGETS = (30000, 50000, 80000, 100000, 150000, 200000, 300000)
KEYS = {
    "sub_category": ("sub_category", "subcategory", "inferred_subcategory", "exclude_corner", "corner_size_mode"),
    "color": ("color",), "budget": ("min_price", "max_price", "price_max"),
    "availability": ("availability",),
}


def clean(value):
    text = " ".join(str(value if value is not None else "").split())
    return "" if text.casefold() in ("nan", "none", "null", "<na>") else text


def without(query, field):
    result = deepcopy(query)
    if field == "sub_category":
        exact = ("length_cm", "width_cm") if query.get("corner_size_mode") == "exact" else (
            query.get("dimension_sides") or {}).get("exact_fields", ())
        # Снятие формы не должно превращать точные стороны угла в верхние границы.
        for dimension in exact:
            if query.get(dimension):
                result["min_" + dimension] = result["max_" + dimension] = query[dimension]
    for key in KEYS[field]:
        result.pop(key, None)
    return result


def facet_options(catalog, query, field):
    """Своё прежнее значение снимается; остальные условия сохраняются."""
    if field not in ("sub_category", "color"):
        raise ValueError("Неизвестный фильтр")
    frame = candidate_catalog(catalog, without(query, field))
    columns = ("Подкатегория", "search_subcategory") if field == "sub_category" else ("Цвет", "search_color")
    column = next((column for column in columns if column in frame.columns), None)
    values = {}
    if column:
        for raw in frame[column]:
            choices = normalize_colors(raw).split(",") if field == "color" else [clean(raw)]
            for choice in choices:
                value = clean(choice)
                if value:
                    values.setdefault(value.casefold().replace("ё", "е"), value)
    return sorted(values.values(), key=str.casefold)


def changed_query(query, field, value=None):
    if field == "reset":
        result = deepcopy(query)
        for key in FIELDS:
            result = without(result, key)
        return result
    if field not in FIELDS:
        raise ValueError("Неизвестный фильтр")
    result = without(query, field)
    if field == "budget":
        if value is not None:
            minimum, maximum = value
            if minimum is not None:
                result["min_price"] = minimum
            if maximum is not None:
                result["max_price"] = maximum
    elif value is not None:
        result[field] = value
    return result


def parse_budget(text):
    text = " ".join((text or "").strip().lower().split())
    match = re.fullmatch(r"(?:от\s+)?(.+?)\s+до\s+(.+)", text)
    if not match:
        match = re.fullmatch(r"(.+?)\s*[-–—]\s*(.+)", text)
    if match:
        minimum, maximum = (parse_price_answer(part) for part in match.groups())
        if minimum > maximum:
            raise ValueError("Минимальная цена не должна превышать максимальную.")
        return minimum, maximum
    value = parse_price_answer(text)
    return (value, None) if text.startswith(("от ", "не дешевле ", "не менее ", "минимум ")) else (None, value)
