"""Условия альтернатив товару: исходные фильтры и допуск размеров ±15 см."""
from copy import deepcopy
import math

from aiogram.types import InlineKeyboardButton

from services.dictionaries import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, DIMENSION_ORDER
from services.dimensions import extract_dimension_values
from services.formatter import _get, get_product_id, get_product_name
from services.publication_media import photo_urls

DIMENSION_TOLERANCE = 15
DIMENSION_KEYS = tuple(prefix + axis for axis in DIMENSION_ORDER for prefix in ("", "min_", "max_")) + (
    "dimension_pair", "dimension_sides", "corner_size_mode", "dimension_issues")


def _positive(value):
    try:
        number = float(str(value).replace(",", "."))
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, TypeError):
        return None


def dimension_references(product, original):
    values = {}
    for axis in DIMENSION_ORDER:
        value = _positive(original.get(axis))
        minimum, maximum = (_positive(original.get(prefix + axis)) for prefix in ("min_", "max_"))
        if value is None:
            value = (minimum + maximum) / 2 if minimum and maximum else minimum or maximum
        if value is not None:
            values[axis] = value
    if not values:
        sizes = extract_dimension_values(_get(product, "Размер") + " см")
        values = {axis: size for axis, size in zip(DIMENSION_ORDER, sizes) if _positive(size)}
    if (original.get("dimension_sides") or {}).get("unordered") and all(axis in values for axis in DIMENSION_ORDER[:2]):
        values["length_cm"], values["width_cm"] = max(values["length_cm"], values["width_cm"]), min(values["length_cm"], values["width_cm"])
    return values


def main_photo(product):
    from urllib.parse import urlparse
    try:
        urls = photo_urls(product)
    except ValueError:
        return None
    return next((url for url in urls if not urlparse(url).path.lower().endswith((".mp4", ".mov", ".avi", ".webm"))), None)


def similar_query(product, original, mode):
    if mode not in ("visual", "sizes", "cheaper"):
        raise ValueError("Неизвестный режим похожих товаров")
    category = _get(product, "Категория").casefold()
    if not category:
        raise ValueError("У исходного товара не указана категория")
    category = CATEGORY_ALIASES.get(category, category)
    query = deepcopy(original)
    for key in ("ids", "name", "photo", "similar_mode", "similar_title", "similar_source", "similar_token", "similar_price_ceiling"):
        query.pop(key, None)
    query["category"] = category
    query.pop("inferred_subcategory", None)
    subcategory = _get(product, "Подкатегория").casefold()
    if mode == "sizes":
        if subcategory:
            query["sub_category"] = SUBCATEGORY_ALIASES.get(category, {}).get(subcategory, subcategory)
        else:
            query.pop("sub_category", None)
        references = dimension_references(product, original)
        if not references:
            raise ValueError("В запросе и карточке нет размеров для сравнения")
        for key in DIMENSION_KEYS:
            query.pop(key, None)
        for axis, value in references.items():
            query["min_" + axis] = max(0, round(value - DIMENSION_TOLERANCE, 6))
            query["max_" + axis] = round(value + DIMENSION_TOLERANCE, 6)
        if (original.get("dimension_sides") or {}).get("unordered"):
            query["dimension_sides"] = {"fields": tuple(references), "unordered": True}
        if "углов" in subcategory and all(axis in references for axis in DIMENSION_ORDER[:2]):
            query["corner_size_mode"] = "ranges"
    elif mode == "cheaper":
        from services.product_parser import numeric_price
        try:
            price = numeric_price(product.get("Цена"))
            if price <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError("У исходного товара нет положительной цены для сравнения") from None
        query["similar_price_ceiling"] = price
        query.setdefault("sort", "price_asc")
    elif not main_photo(product):
        raise ValueError("У исходного товара нет фотографии для сравнения")
    query.update(similar_mode=mode, similar_source=get_product_id(product), similar_title=get_product_name(product))
    return query


def dimension_distance(product, query):
    sizes = dict(zip(DIMENSION_ORDER, extract_dimension_values(_get(product, "Размер") + " см")))
    if (query.get("dimension_sides") or {}).get("unordered"):
        sizes["length_cm"], sizes["width_cm"] = max(sizes["length_cm"], sizes["width_cm"]), min(sizes["length_cm"], sizes["width_cm"])
    return sum(abs(sizes[axis] - (query["min_" + axis] + query["max_" + axis]) / 2)
               for axis in DIMENSION_ORDER if "min_" + axis in query and "max_" + axis in query)


def return_button(session):
    state = (session or {}).get("similar_return")
    if state and session.get("query", {}).get("similar_token") == state["token"]:
        return InlineKeyboardButton(text="↩️ К исходному товару", callback_data=f"similar:back:{state['token']}")
    return None


async def similar_results(catalog, query, photo_search=None):
    from services.card_settings import get_search_limit
    from services.unified_search import candidate_catalog, execute_search, SearchResult
    from services.search_sorting import sort_search_products
    if query.get("similar_mode") != "visual":
        return execute_search(catalog, query)
    if photo_search is None:
        raise ValueError("Визуальный поиск сейчас недоступен. Попробуйте позже.")
    from services.id_search import _id_index
    sources = _id_index(catalog).get(str(query.get("similar_source", "")).casefold(), [])
    if len(sources) != 1:
        raise ValueError("Исходный товар больше недоступен или его ID повторяется")
    found = await photo_search.search_product(sources[0], params=query)
    # После долгой обработки ещё раз берём актуальные карточки и проверяем фильтры.
    from services.catalog import get_catalog
    latest = get_catalog()
    live = _id_index(candidate_catalog(latest, query))
    products = [live[key][0] for product in found
                if len(live.get(key := get_product_id(product).casefold(), [])) == 1]
    return SearchResult(products=sort_search_products(products, query.get("sort"))[:get_search_limit()])
