"""Общий разбор запроса и отбор кандидатов для всех способов поиска."""
from dataclasses import dataclass, field
import re

import pandas as pd

from services.dictionaries import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, COLOR_ALIASES, MATERIAL_ALIASES, MECHANISM_ALIASES
from services.dimensions import parse_dimension_constraints
from services.id_search import search_by_ids
from services.name_search import normalize_name, search_by_name, _factory_names, _aliases
from services.query_parser import parse_query
from services.search import filter_products, sort_products
from services.card_settings import get_search_limit
from services.colors import ANY_COLOR
from services.mechanisms import normalize_mechanism, WITH_MECHANISM


@dataclass
class SearchRequest:
    params: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    ambiguous_name: bool = False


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


def _model_names(catalog):
    """Полные названия и названия без префикса категории/номера варианта."""
    aliases = set(CATEGORY_ALIASES)
    aliases.update(alias for values in SUBCATEGORY_ALIASES.values() for alias in values)
    categories, subcategories = _aliases(catalog)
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
    return names - attribute_names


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


def _model_remainder(text, params, factories, attributes=()):
    """Кандидат в название после удаления явно указанных характеристик."""
    _, remainder, _ = parse_dimension_constraints(text, infer_sides=True)
    remainder = re.sub(r"(?:от|до|не дороже|не дешевле)\s*\d[\d\s.,]*(?:тыс\.?|[кk]|руб\w*|₽)?", " ", remainder, flags=re.I)
    remainder = normalize_name(remainder)
    remainder = re.sub(r"\b(?:(?:с|без)\s+(?:подъемн\w*\s+)?механизм\w*|механизм(?:а|ом|ы)?)\b", " ", remainder)
    aliases = set(CATEGORY_ALIASES) | set(COLOR_ALIASES) | set(MATERIAL_ALIASES) | set(MECHANISM_ALIASES)
    aliases.update(alias for group in SUBCATEGORY_ALIASES.values() for alias in group)
    aliases.update(value for group in SUBCATEGORY_ALIASES.values() for value in group.values())
    aliases.update(attributes)
    aliases.update(factories)
    aliases.update(str(params[key]) for key in ("category", "sub_category", "color", "material", "style", "room", "mechanism") if params.get(key))
    for alias in sorted(aliases, key=len, reverse=True):
        remainder = re.sub(rf"(?<!\w){re.escape(normalize_name(alias))}(?!\w)", " ", remainder)
    remainder = re.sub(r"\b(?:ищу|найди|найдите|нужна|нужен|нужны|нужно|мне|пожалуйста|модель|модели|любой|цвет|цвета|бюджет|рублей|метров|см|с|и|в|по|фабрика|фабрики|производитель|лучше|только|покажи|покажите|подбери|подберите|подобрать|хочу|купить|а|есть|ли|варианты)\b", " ", remainder)
    return " ".join(remainder.split())


def parse_search_request(catalog, text, *, allow_llm=True, allow_unknown_name=False):
    catalog = visible_catalog(catalog)
    ids = _identifiers(catalog, text)
    if ids:
        return SearchRequest({"ids": ids})
    normalized = normalize_name(text)
    names = sorted((name for name in _model_names(catalog) if _contains(normalized, name)),
                   key=lambda name: (-len(name.split()), -len(name)))
    name = names[0] if names else None
    factories = {factory for product in catalog.to_dict("records") for factory in _factory_names(product)}
    categories, subcategories = _aliases(catalog)
    attributes = set(categories) | set(subcategories)
    if not name:
        short_name = _model_remainder(text, {}, factories, attributes)
        if short_name and search_by_name(catalog, short_name):
            name = short_name
    ambiguous = bool(name and name in CATEGORY_ALIASES)
    # Название модели исключается из текста характеристик, чтобы «Белая» или «Прима 2»
    # не превратились в цвет или размер. Исходный текст сохраняется у обработчика.
    attribute_text = text
    if name and not ambiguous:
        pattern = r"[\W_]+".join(re.escape(word).replace("е", "[её]") for word in name.split())
        attribute_text = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda match: " " * len(match.group()), text, count=1, flags=re.I)
    params = parse_query(attribute_text, allow_llm=allow_llm and not name)
    if params.get("mechanism") in (None, WITH_MECHANISM) and "Механизм" in catalog:
        for value in sorted(catalog["Механизм"].dropna().astype(str).unique(), key=len, reverse=True):
            if _contains(normalize_name(attribute_text), normalize_name(value)):
                params["mechanism"] = normalize_mechanism(value, params.get("category"))
                break
    issues = params.pop("dimension_issues", [])
    params = {key: value for key, value in params.items()
              if value not in (None, "", [], {}) and (value != 0 or key in ("min_price", "max_price"))}
    if name:
        params["name"] = name
        # «Угол Адмирал» не определяет категорию, но определяет форму.
        if not params.get("sub_category"):
            for aliases in SUBCATEGORY_ALIASES.values():
                value = next((value for alias, value in aliases.items()
                              if _contains(normalize_name(attribute_text), normalize_name(alias))), None)
                if value:
                    params["sub_category"] = value
                    break
    factory = next((value for value in sorted(factories, key=len, reverse=True)
                    if _contains(normalized, value)), None)
    if not factory:
        explicit = re.search(r"\b(?:фабрика|фабрики|производитель)\s+[«\"]?([\w-]+)", text, re.I)
        if explicit:
            factory = normalize_name(explicit[1])
    if factory and factory != name:
        params["factory"] = factory
    # Не теряем явно указанную, но отсутствующую в каталоге модель.
    if not name and not issues and (params.get("category") or allow_unknown_name and not params):
        remainder = _model_remainder(text, params, factories, attributes)
        if re.search(r"[^\W\d_]", remainder) and not params.get("mechanism") and not re.search(r"\d", remainder):
            params["name"] = remainder
    return SearchRequest(params, issues, ambiguous)


def candidate_catalog(catalog, params):
    """Обязательные условия применяются до ранжирования и ограничения выдачи."""
    catalog = visible_catalog(catalog)
    if params.get("ids"):
        products = search_by_ids(catalog, " ".join(params["ids"])).products
        catalog = pd.DataFrame(products, columns=catalog.columns)
    if params.get("name"):
        products = search_by_name(catalog, params["name"])
        catalog = pd.DataFrame(products, columns=catalog.columns)
    if params.get("factory"):
        catalog = catalog.loc[catalog.apply(lambda product: params["factory"] in _factory_names(product), axis=1)]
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
    for key, column in (("style", "Стиль"), ("room", "Комната")):
        if params.get(key):
            catalog = catalog.loc[catalog[column].astype(str).map(normalize_name) == normalize_name(params[key])]
    return filter_products(catalog, params)


def execute_search(catalog, params):
    result = SearchResult()
    if params.get("ids"):
        found = search_by_ids(visible_catalog(catalog), " ".join(params["ids"]))
        result.missing, result.ambiguous = found.missing, found.ambiguous
    candidates = candidate_catalog(catalog, params)
    if candidates.empty and params.get("name") and not search_by_name(visible_catalog(catalog), params["name"]):
        result.missing_model = params["name"]
    if not params.get("name") and not params.get("ids"):
        candidates = sort_products(candidates)
    result.products = candidates.to_dict("records")
    if not params.get("name") and not params.get("ids"):
        result.products = result.products[:get_search_limit()]
    return result
