"""Общий разбор запроса и отбор кандидатов для всех способов поиска."""
from dataclasses import dataclass, field
import re

import pandas as pd

from services.dictionaries import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, COLOR_ALIASES, MATERIAL_ALIASES, MECHANISM_ALIASES, SEARCH_FIELD_ALIASES
from services.dimensions import parse_dimension_constraints
from services.id_search import search_by_ids
from services.name_search import normalize_name, search_by_name, factory_aliases, factory_mentions, factory_conditions, _aliases, _mentions
from services.search_fields import extract_search_fields, mask_search_fields
from services.query_parser import find_excluded_colors, parse_query
from services.search import filter_products, sort_products
from services.card_settings import get_search_limit
from services.colors import ANY_COLOR, normalize_color_filter
from services.mechanisms import normalize_mechanism, WITH_MECHANISM
from services.search_sorting import rank_search_products, sort_search_products, SORT_OPTIONS


@dataclass
class SearchRequest:
    params: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    ambiguous_name: bool = False
    error: str | None = None


@dataclass
class SearchResult:
    products: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    ambiguous: list = field(default_factory=list)
    missing_model: str | None = None


def visible_catalog(catalog):
    if catalog is None:
        return pd.DataFrame()
    if "Показывать" in catalog.columns:
        return catalog.loc[catalog["Показывать"].fillna("").astype(str).str.strip() == "Да"].copy()
    return catalog.copy()


def _contains(text, phrase):
    return bool(phrase and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))


def _extract_excluded_models(text, model_names):
    """Находит известные модели после явных маркеров отрицания и маскирует их из запроса."""
    markers = re.compile(r"(?<!\w)(?:кроме\s+модели|не\s+модель)\s+", re.I)
    masked = list(text)
    excluded = []
    spans = []
    for marker in markers.finditer(text):
        for name in sorted(model_names, key=lambda value: (-len(value.split()), -len(value))):
            pattern = r"[\W_]+".join(re.escape(word) for word in name.split())
            match = re.match(rf"{pattern}(?!\w)", text[marker.end():], re.I)
            if not match:
                continue
            end = marker.end() + match.end()
            excluded.append(name)
            spans.append((marker.start(), end))
            masked[marker.start():end] = " " * (end - marker.start())
            break
    return list(dict.fromkeys(excluded)), "".join(masked), spans


def _model_names(catalog):
    """Полные названия и названия без префикса категории/номера варианта."""
    aliases = set(CATEGORY_ALIASES)
    aliases.update(alias for values in SUBCATEGORY_ALIASES.values() for alias in values)
    categories, subcategories = _aliases(catalog)
    aliases.update(categories)
    # «Шкаф 6 дв» и его сокращение «6 дв» описывают подбор, даже если так назван товар.
    attribute_names = set(subcategories)
    for subcategory, choices in subcategories.items():
        for category_alias, category in categories.items():
            if any(subcategory_category == category for subcategory_category, _ in choices):
                attribute_names.add(f"{category_alias} {subcategory}")
                attribute_names.add(f"{subcategory} {category_alias}")
    names = set()
    for value in catalog.get("Название", []):
        name = normalize_name(value)
        if not name or name in ("nan", "none"):
            continue
        names.add(name)
        core = name
        for alias in sorted(aliases, key=len, reverse=True):
            normalized = normalize_name(alias)
            if core.startswith(normalized + " "):
                core = core[len(normalized):].strip()
        if core:
            names.add(core)
            base = re.sub(r"\s+\d+$", "", core)
            if base:
                names.add(base)
    return names - attribute_names - set(categories)


def _identifiers(catalog, text):
    raw_tokens = [token for token in re.split(r"[\s,;]+", text.strip()) if token]
    tokens = [token.lstrip("#") for token in raw_tokens]
    known = set(catalog.get("ID", pd.Series(dtype=str)).fillna("").astype(str).str.strip().str.casefold())
    prefixes = {match[1] for identifier in known
                if (match := re.fullmatch(r"([a-zа-я]+)\d+", identifier, re.I))}
    prefixes.add("mic")
    def looks_like_id(token):
        match = re.fullmatch(r"([a-zа-я]+)\d+", token, re.I)
        return bool(match and match[1].casefold() in prefixes)
    # Обычные числа остаются ценами/размерами. Неизвестные артикулы не становятся названиями.
    if tokens and (all(token.startswith("#") and len(token) > 1 for token in raw_tokens)
                   or all(token.casefold() in known for token in tokens)
                   or all(looks_like_id(token) or token.casefold() in known for token in tokens)
                   or (any(token.casefold() in known for token in tokens)
                       and all(re.fullmatch(r"[\w-]+", token) for token in tokens))):
        return list(dict.fromkeys(tokens))
    return []


def _name_distance(left, right):
    """Количество правок, включая перестановку соседних букв."""
    rows = [list(range(len(right) + 1))]
    for i, a in enumerate(left, 1):
        row = [i]
        for j, b in enumerate(right, 1):
            value = min(rows[-1][j] + 1, row[-1] + 1, rows[-1][j - 1] + (a != b))
            if i > 1 and j > 1 and a == right[j - 2] and left[i - 2] == b:
                value = min(value, rows[-2][j - 2] + 1)
            row.append(value)
        rows.append(row)
    return rows[-1][-1]


def model_suggestions(catalog, query):
    """Только предложения из видимого каталога; исходный запрос не меняется."""
    catalog = visible_catalog(catalog)
    name = normalize_name(query.get("name", ""))
    if (len(name) < 4 or len(name) > 100 or query.get("ids") or query.get("photo")
            or query.get("similar_mode") or search_by_name(catalog, name)):
        return []
    if query.get("category"):
        catalog = candidate_catalog(catalog, {"category": query["category"]})
    matches = []
    for candidate in _model_names(catalog):
        # Номер модели не исправляем как опечатку.
        if re.findall(r"\d+", name) != re.findall(r"\d+", candidate):
            continue
        limit = 1 if len(name) <= 5 else 2
        if abs(len(candidate) - len(name)) > limit:
            continue
        distance = _name_distance(name, candidate)
        if 0 < distance <= limit and distance / max(len(name), len(candidate)) <= 0.3:
            matches.append((distance, candidate))
    return [candidate for _, candidate in sorted(matches)[:3]]


def _model_remainder(text, params, factories, attributes=()):
    """Кандидат в название после удаления явно указанных характеристик."""
    _, remainder, _ = parse_dimension_constraints(text, infer_sides=True)
    remainder = re.sub(r"(?:от|до|не дороже|не дешевле)\s*\d[\d\s.,]*(?:тысяч(?:а|и)?|тыс\.?|млн\.?|[кk]|руб\w*|₽)?", " ", remainder, flags=re.I)
    remainder = normalize_name(remainder)
    remainder = re.sub(r"\b(?:(?:с|без)\s+(?:подъемн\w*\s+)?механизм\w*|механизм(?:а|ом|ы)?)\b", " ", remainder)
    aliases = set(CATEGORY_ALIASES) | set(COLOR_ALIASES) | set(MATERIAL_ALIASES) | set(MECHANISM_ALIASES)
    aliases.update(alias for group in SUBCATEGORY_ALIASES.values() for alias in group)
    aliases.update(value for group in SUBCATEGORY_ALIASES.values() for value in group.values())
    aliases.update(attributes)
    aliases.update(factories)
    aliases.update(SEARCH_FIELD_ALIASES)
    factory = params.get("factory")
    aliases.update([factory] if isinstance(factory, str) else factory or [])
    aliases.update(str(params[key]) for key in ("category", "sub_category", "color", "material", "style", "room", "mechanism") if params.get(key))
    for alias in sorted(aliases, key=len, reverse=True):
        remainder = re.sub(rf"(?<!\w){re.escape(normalize_name(alias))}(?!\w)", " ", remainder)
    remainder = re.sub(r"\b(?:ищу|найди|найдите|нужна|нужен|нужны|нужно|мне|пожалуйста|модель|модели|любой|цвет|цвета|бюджет|рублей|метров|см|с|и|в|по|фабрика|фабрики|производитель|лучше|только|покажи|покажите|подбери|подберите|подобрать|хочу|купить|а|есть|ли|варианты)\b", " ", remainder)
    return " ".join(remainder.split())


def _subcategory_context(text, subcategories, category=None, explicit=None):
    """Форма обязательна; категорию выводим только из однозначного соответствия."""
    mentions = ([subcategories.get(explicit, set())] if explicit is not None else
                [choices for _, _, choices in _mentions(normalize_name(text), subcategories)])
    if not mentions or any(not choices for choices in mentions):
        return {}
    choices = set.intersection(*map(set, mentions))
    if category:
        compatible = {pair for pair in choices if pair[0] == normalize_name(category)}
        # Несовместимую явно заданную форму не теряем и категорию не заменяем.
        choices = compatible or choices
    result = {}
    forms = {form for _, form in choices}
    if len(forms) == 1:
        result["sub_category"] = forms.pop()
    categories = {category for category, _ in choices}
    if not category and len(categories) == 1:
        result["category"] = categories.pop()
    return result


def parse_search_request(catalog, text, *, allow_llm=True, allow_unknown_name=False):
    catalog = visible_catalog(catalog)
    ids = _identifiers(catalog, text)
    if ids:
        return SearchRequest({"ids": ids})
    original_text = text
    factories = factory_aliases(catalog)
    categories, subcategories = _aliases(catalog)
    model_names = _model_names(catalog)
    excluded_models, text, excluded_model_spans = _extract_excluded_models(text, model_names)
    trailing = model_names | set(categories) | set(subcategories) | set(COLOR_ALIASES) | set(MATERIAL_ALIASES) | {"до", "от"}
    fields = extract_search_fields(text, origin_aliases=factories, trailing_aliases=trailing)
    for item in fields:
        if not normalize_name(item.value):
            return SearchRequest(error=f"Укажите значение поля «{item.label}».")
    text = mask_search_fields(text, fields)
    normalized = normalize_name(text)
    explicit_name = next((normalize_name(item.value) for item in reversed(fields) if item.key == "name"), None)
    names = sorted((name for name in model_names if _contains(normalized, name)),
                   key=lambda name: (-len(name.split()), -len(name)))
    name = explicit_name or (names[0] if names else None)
    attributes = set(categories) | set(subcategories)
    if not name:
        short_name = _model_remainder(text, {}, factories, attributes)
        if short_name and search_by_name(catalog, short_name):
            name = short_name
    ambiguous = bool(name and name in CATEGORY_ALIASES and not explicit_name)
    # Название модели исключается из текста характеристик, чтобы «Белая» или «Прима 2»
    # не превратились в цвет или размер. Исходный текст сохраняется у обработчика.
    attribute_text = text
    if name and not ambiguous:
        pattern = r"[\W_]+".join(re.escape(word).replace("е", "[её]") for word in name.split())
        attribute_text = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda match: " " * len(match.group()), text, count=1, flags=re.I)
    free_attributes = attribute_text
    # Позиции ошибочных размеров относятся к исходному сообщению. Ничего не
    # переносим в конец строки и не меняем её длину при очистке обозначений.
    attribute_text = mask_search_fields(original_text, [item for item in fields if item.key in ("name", "factory")])
    for start, end in excluded_model_spans:
        attribute_text = attribute_text[:start] + (" " * (end - start)) + attribute_text[end:]
    if name and not ambiguous and not explicit_name:
        attribute_text = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda match: " " * len(match.group()),
                                attribute_text, count=1, flags=re.I)
    characters = list(attribute_text)
    for item in fields:
        if item.key not in ("name", "factory"):
            for index in range(item.start, item.value_start):
                if characters[index] in ":=":
                    characters[index] = " "
    attribute_text = "".join(characters)
    local_subcategory = _subcategory_context(free_attributes, subcategories)
    # Известная форма уже разобрана локально. LLM не должна угадывать для неё
    # категорию, особенно когда «угловой» относится к нескольким категориям.
    params = parse_query(attribute_text, allow_llm=allow_llm and not name and not fields and not local_subcategory)
    # Названия категорий берём из каталога, чтобы новые категории распознавались без
    # отдельного изменения CATEGORY_ALIASES.
    category_mentions = [category for category in categories
                         if _contains(normalize_name(attribute_text), category)]
    if category_mentions and not params.get("category"):
        params["category"] = categories[max(category_mentions, key=lambda value: (len(value.split()), len(value)))]
    for item in fields:
        if item.key == "category":
            value = normalize_name(item.value)
            params["category"] = CATEGORY_ALIASES.get(value, value)
    for item in fields:
        value = normalize_name(item.value)
        if item.key == "sub_category":
            params[item.key] = SUBCATEGORY_ALIASES.get(params.get("category"), {}).get(value, value)
        elif item.key == "color":
            excluded = find_excluded_colors(item.value)
            if excluded:
                params["exclude_colors"] = list(dict.fromkeys(
                    [*params.get("exclude_colors", []), *excluded]
                ))
            else:
                params[item.key] = normalize_color_filter(item.value) or value
        elif item.key == "material":
            params[item.key] = MATERIAL_ALIASES.get(value, value)
        elif item.key == "mechanism":
            params[item.key] = normalize_mechanism(item.value, params.get("category")) or value
        elif item.key in ("style", "room"):
            params[item.key] = value
        elif item.key == "budget":
            budget = item.value
            if not re.match(r"^(?:от|до|не |минимум|максимум)", budget, re.I):
                budget = "до " + budget
            prices = parse_query(budget, allow_llm=False)
            if not any(prices.get(key) is not None for key in ("min_price", "max_price")):
                return SearchRequest(error=f"Укажите сумму или диапазон для поля «{item.label}».")
            for key in ("min_price", "max_price"):
                params[key] = prices.get(key)
        elif item.key.endswith("_cm") and not any(params.get(prefix + item.key) for prefix in ("", "min_", "max_")):
            if not params.get("dimension_issues"):
                return SearchRequest(error=f"Укажите размер для поля «{item.label}».")
        elif item.key == "dimensions" and not any(params.get(prefix + field)
                for field in ("length_cm", "width_cm", "height_cm", "depth_cm") for prefix in ("", "min_", "max_")):
            if not params.get("dimension_issues"):
                return SearchRequest(error=f"Укажите размер для поля «{item.label}».")
    if params.get("mechanism") in (None, WITH_MECHANISM) and "Механизм" in catalog:
        for value in sorted(catalog["Механизм"].dropna().astype(str).unique(), key=len, reverse=True):
            if _contains(normalize_name(attribute_text), normalize_name(value)):
                params["mechanism"] = normalize_mechanism(value, params.get("category"))
                break
    issues = params.pop("dimension_issues", [])
    params = {key: value for key, value in params.items()
              if value not in (None, "", [], {}) and (value != 0 or key in ("min_price", "max_price"))}
    if excluded_models:
        params["exclude_models"] = excluded_models
    explicit_subcategory = next((normalize_name(item.value) for item in reversed(fields)
                                 if item.key == "sub_category"), None)
    context = _subcategory_context(free_attributes, subcategories, params.get("category"), explicit_subcategory)
    if context:
        params.update(context)
        # Явная форма заменяет вывод формы по количеству сторон.
        params.pop("inferred_subcategory", None)
    if name:
        params["name"] = name
    origins = [value for _, _, value in factory_mentions(free_attributes, factories)]
    for item in fields:
        if item.key == "factory":
            origins.extend(factory_conditions(item.value, factories))
    origins = list(dict.fromkeys(origins))
    if origins:
        params["factory"] = origins[0] if len(origins) == 1 else origins
    # Не теряем явно указанную, но отсутствующую в каталоге модель.
    if not name and not issues and (params.get("category") or allow_unknown_name and not params):
        remainder = _model_remainder(text, params, factories, attributes)
        if re.search(r"[^\W\d_]", remainder) and not params.get("mechanism") and not re.search(r"\d", remainder):
            params["name"] = remainder
    return SearchRequest(params, issues, ambiguous)


def candidate_catalog(catalog, params):
    """Обязательные условия применяются до ранжирования и ограничения выдачи."""
    catalog = visible_catalog(catalog)
    if params.get("similar_source") and "ID" in catalog:
        catalog = catalog.loc[catalog["ID"].astype(str).str.strip().str.casefold() != str(params["similar_source"]).casefold()]
    if params.get("ids"):
        products = search_by_ids(catalog, " ".join(params["ids"])).products
        catalog = pd.DataFrame(products, columns=catalog.columns)
    if params.get("name"):
        products = search_by_name(catalog, params["name"])
        catalog = pd.DataFrame(products, columns=catalog.columns)
    # Отсутствующая колонка не означает, что обязательное условие выполнено.
    columns = {"category": ("Категория",), "sub_category": ("Подкатегория", "search_subcategory"),
               "color": ("Цвет", "search_color"), "material": ("Материал", "search_material"),
               "min_price": ("Цена",), "max_price": ("Цена",),
               "style": ("Стиль",), "room": ("Комната",)}
    for key, alternatives in columns.items():
        if key == "color" and params.get(key) == ANY_COLOR:
            continue
        if params.get(key) and not any(column in catalog.columns for column in alternatives):
            return catalog.iloc[:0]
    if params.get("similar_mode") == "cheaper":
        from services.product_parser import numeric_price
        def price_value(value):
            try:
                return numeric_price(value)
            except (ValueError, TypeError):
                return float("nan")
        if "Цена" not in catalog:
            return catalog.iloc[:0]
        catalog = catalog.copy()
        catalog["Цена"] = catalog["Цена"].map(price_value)
        catalog = catalog.loc[catalog["Цена"] < params["similar_price_ceiling"]]
    return filter_products(catalog, params)


def execute_search(catalog, params):
    result = SearchResult()
    if params.get("ids"):
        found = search_by_ids(visible_catalog(catalog), " ".join(params["ids"]))
        result.missing, result.ambiguous = found.missing, found.ambiguous
    candidates = candidate_catalog(catalog, params)
    if candidates.empty and params.get("name") and not search_by_name(visible_catalog(catalog), params["name"]):
        result.missing_model = params["name"]
    if not params.get("name") and not params.get("ids") and params.get("sort") not in SORT_OPTIONS:
        candidates = sort_products(candidates)
    products = candidates.to_dict("records")
    if params.get("sort") in SORT_OPTIONS:
        result.products = sort_search_products(products, params["sort"], params)
    else:
        result.products = rank_search_products(products, params)
    if params.get("similar_mode") == "sizes" and params.get("sort") not in SORT_OPTIONS:
        from services.product_similar import dimension_distance
        result.products.sort(key=lambda product: dimension_distance(product, params))
    if not params.get("name") and not params.get("ids"):
        result.products = result.products[:get_search_limit()]
    return result
