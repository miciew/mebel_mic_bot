"""Уточнения поверх исходного запроса, до ограничения поисковой выдачи."""
from copy import deepcopy
import re

from services.colors import normalize_colors
from services.price_input import parse_price_answer
from services.name_search import normalize_name
from services.unified_search import candidate_catalog
from services.dictionaries import DIMENSION_ORDER
from services.dimensions import parse_dimension_constraints, dimension_clarification
from services.formatter import format_search_summary
from services.query_parser import normalize_dimension_query
from services.search_settings import get_search_fields
from services.mechanisms import normalize_mechanism
from services.search_sorting import SORT_OPTIONS


FIELDS = {"name": "Модель", "sub_category": "Подкатегория", "budget": "Бюджет", "color": "Цвет",
          "dimensions": "📐 Размеры", "category": "Категория", "factory": "Фабрика / производитель",
          "material": "Материал", "mechanism": "Механизм", "style": "Стиль", "room": "Комната",
          "availability": "Наличие"}
PANEL_FIELDS = (("name", "sub_category"), ("budget", "color"), ("dimensions",))
FACET_COLUMNS = {
    "category": ("Категория",), "sub_category": ("Подкатегория", "search_subcategory"),
    "color": ("Цвет", "search_color"), "factory": ("Фабрика", "Производитель"),
    "material": ("Материал", "search_material"), "mechanism": ("Механизм",),
    "style": ("Стиль",), "room": ("Комната",), "availability": ("Наличие",),
}
BUDGETS = (30000, 50000, 80000, 100000, 150000, 200000, 300000)
KEYS = {
    "name": ("name",),
    "sort": ("sort",),
    "category": ("category",),
    "sub_category": ("sub_category", "subcategory", "inferred_subcategory", "exclude_corner", "corner_size_mode"),
    "color": ("color",), "budget": ("min_price", "max_price", "price_max"),
    "availability": ("availability",),
    "factory": ("factory",), "material": ("material",), "mechanism": ("mechanism",),
    "style": ("style",), "room": ("room",),
    "dimensions": tuple(prefix + field for field in DIMENSION_ORDER for prefix in ("", "min_", "max_"))
                  + ("dimension_pair", "dimension_sides", "corner_size_mode", "exclude_corner", "dimension_issues"),
}


def panel_fields():
    fields = get_search_fields()
    return tuple(fields[index:index + 2] for index in range(0, len(fields), 2))


def clean(value):
    text = " ".join(str(value if value is not None else "").split())
    return "" if text.casefold() in ("nan", "none", "null", "<na>") else text


def without(query, field):
    result = deepcopy(query)
    if field == "dimensions":
        inferred = result.pop("inferred_subcategory", None)
        if inferred and result.get("sub_category") == inferred:
            result.pop("sub_category", None)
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
    if field not in FACET_COLUMNS:
        raise ValueError("Неизвестный фильтр")
    base = without(query, field)
    if field == "category":
        base = without(base, "sub_category")
    frame = candidate_catalog(catalog, base)
    columns = [column for column in FACET_COLUMNS[field] if column in frame.columns]
    if field != "factory":
        columns = columns[:1]
    values = {}
    for column in columns:
        for raw in frame[column]:
            choices = normalize_colors(raw).split(",") if field == "color" else [clean(raw)]
            for choice in choices:
                value = clean(choice)
                if field == "mechanism" and value:
                    value = normalize_mechanism(value, query.get("category"))
                if field == "factory" and value:
                    value = re.sub(r"^(?:мебельная фабрика|фабрика|производитель)\s+", "", value, flags=re.I)
                if field == "availability" and value not in ("Да", "Нет"):
                    continue
                if value:
                    values.setdefault(value.casefold().replace("ё", "е"), value)
    return sorted(values.values(), key=str.casefold)


def changed_query(query, field, value=None, *, catalog=None):
    if field == "exclude_color":
        result = deepcopy(query)
        current = result.get("exclude_colors", [])
        if isinstance(current, str):
            current = [current]
        updated = [color for color in current if color != value]
        if len(updated) == len(current):
            raise ValueError("Это исключение уже снято. Откройте панель изменения поиска заново.")
        if updated:
            result["exclude_colors"] = updated
        else:
            result.pop("exclude_colors", None)
        return result
    if field == "exclude_model":
        result = deepcopy(query)
        current = result.get("exclude_models", [])
        if isinstance(current, str):
            current = [current]
        updated = [model for model in current if model != value]
        if len(updated) == len(current):
            raise ValueError("Это исключение уже снято. Откройте панель изменения поиска заново.")
        if updated:
            result["exclude_models"] = updated
        else:
            result.pop("exclude_models", None)
        return result
    if field == "reset":
        result = deepcopy(query)
        for key in ("sub_category", "color", "budget", "availability"):
            result = without(result, key)
        result.pop("exclude_colors", None)
        result.pop("exclude_models", None)
        return result
    if field not in KEYS:
        raise ValueError("Неизвестный фильтр")
    result = without(query, field)
    if field == "category":
        if clean(value).casefold() != clean(query.get("category")).casefold():
            result = without(result, "sub_category")
        if value is not None:
            result[field] = value
    elif field == "dimensions":
        if value is not None:
            params, remaining, issues = parse_dimension_constraints(str(value).lower(), infer_sides=True)
            if issues:
                raise ValueError(dimension_clarification(issues[0]) + " Пришлите размеры заново одним сообщением.")
            # В этом поле нельзя незаметно принять только часть размеров/другие фильтры.
            if not params or re.search(r"\d", remaining):
                raise ValueError("Не удалось распознать размеры. Например: «длина от 3 до 4 м, ширина до 2 м».")
            result.update(params)
            normalize_dimension_query(result, catalog)
    elif field == "name" and value is not None:
        result["name"] = model_name(value)
        # Новая модель заменяет исходный выбор по артикулу или фотографии.
        result.pop("ids", None)
        result.pop("photo", None)
    elif field == "sort" and value is not None:
        if value not in SORT_OPTIONS:
            raise ValueError("Неизвестный порядок сортировки")
        result[field] = value
    elif field == "budget":
        if value is not None:
            minimum, maximum = value
            if minimum is not None:
                result["min_price"] = minimum
            if maximum is not None:
                result["max_price"] = maximum
    elif value is not None:
        result[field] = value
    return result


def dimensions_description(query):
    """То же представление размеров, что в итоговом описании запроса."""
    params = {key: query[key] for key in KEYS["dimensions"] if key in query}
    lines = [line[2:] for line in format_search_summary(params, 0).splitlines() if line.startswith("• ")]
    return "; ".join(lines) or "не заданы"


def model_name(text):
    text = clean(text)
    text = re.sub(r"^(?:модель|название)\s*:\s*", "", text, flags=re.I)
    value = normalize_name(text)
    if not value or len(text) > 200:
        raise ValueError("Укажите название модели длиной до 200 символов.")
    return value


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
