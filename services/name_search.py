"""Поиск только по названию в переданном снимке каталога, без LLM и кэша."""
import re
from services.dictionaries import (
    CATEGORY_ALIASES, SUBCATEGORY_ALIASES, COLOR_ALIASES, MATERIAL_ALIASES, MECHANISM_ALIASES,
    ORIGIN_PREFIXES, ORIGIN_SEARCH_STOP_WORDS,
)


def normalize_name(value):
    return " ".join(re.findall(r"[^\W_]+", str(value).casefold().replace("ё", "е")))


def _aliases(catalog):
    categories = {normalize_name(k): normalize_name(v) for k, v in CATEGORY_ALIASES.items()}
    subcategories = {}
    for category, aliases in SUBCATEGORY_ALIASES.items():
        for alias, value in aliases.items():
            subcategories.setdefault(normalize_name(alias), set()).add(
                (normalize_name(category), normalize_name(value))
            )
    # «Угол» применим и к диванам, и к кухням: без категории не угадываем тип мебели.
    subcategories.setdefault("угол", set()).add(("диван", "угловой"))
    for item in catalog.to_dict("records"):
        category = normalize_name(item.get("Категория", ""))
        category = categories.get(category, category)
        sub = normalize_name(item.get("Подкатегория", ""))
        if category:
            categories.setdefault(category, category)
        if category and sub:
            canonical = SUBCATEGORY_ALIASES.get(category, {}).get(sub, sub)
            subcategories.setdefault(sub, set()).add((category, normalize_name(canonical)))
    return categories, subcategories


def _mentions(query, aliases):
    matches = []
    for alias in sorted(aliases, key=len, reverse=True):
        for match in re.finditer(rf"(?<!\w){re.escape(alias)}(?!\w)", query):
            if not any(match.start() < end and match.end() > start for start, end, _ in matches):
                matches.append((match.start(), match.end(), aliases[alias]))
    return matches


def _factory_names(product):
    names = set()
    for field in ("Фабрика", "Производитель"):
        value = product.get(field)
        if not isinstance(value, str):
            continue
        name = normalize_name(value)
        name = re.sub(r"^(?:мебельная фабрика|фабрика|производитель)\s+", "", name)
        if name:
            names.add(name)
    return names


def factory_aliases(catalog):
    """Слова и фразы из обоих столбцов; характеристики мебели не становятся фабрикой."""
    attributes = set(CATEGORY_ALIASES) | set(COLOR_ALIASES) | set(MATERIAL_ALIASES) | set(MECHANISM_ALIASES)
    attributes.update(alias for group in SUBCATEGORY_ALIASES.values() for alias in group)
    attributes = {normalize_name(value) for value in attributes}
    names = {name for product in catalog.to_dict("records") for name in _factory_names(product)}
    aliases = set()
    for name in sorted(names):
        # Запись «Grand Miks Казахстан» не склеивает два уже известных условия.
        parts = _mentions(name, {value: value for value in sorted(names) if value != name and value not in attributes})
        remaining = list(name)
        for start, end, _ in parts:
            remaining[start:end] = " " * (end - start)
        components = [value for _, _, value in parts] if len(parts) > 1 and not "".join(remaining).strip() else [name]
        for component in components:
            words = component.split()
            for start in range(len(words)):
                for end in range(start + 1, len(words) + 1):
                    phrase = " ".join(words[start:end])
                    if (words[start] in ORIGIN_SEARCH_STOP_WORDS or words[end - 1] in ORIGIN_SEARCH_STOP_WORDS
                            or phrase in attributes or not any(character.isalpha() for character in phrase)):
                        continue
                    aliases.add(phrase)
    return aliases


def factory_mentions(text, aliases):
    """Все неперекрывающиеся условия в порядке запроса, включая явно неизвестные."""
    query = normalize_name(text)
    choices = {prefix + value: value for value in sorted(aliases)
               for prefix in ("", *(label + " " for label in ORIGIN_PREFIXES))}
    matches = _mentions(query, choices)
    labels = "|".join(re.escape(label) for label in ORIGIN_PREFIXES)
    for explicit in re.finditer(rf"(?<!\w)(?:{labels})\s+([\w]+)", query):
        if not any(start <= explicit.start(1) < end for start, end, _ in matches):
            matches.append((explicit.start(), explicit.end(), explicit[1]))
    return sorted(matches, key=lambda match: match[0])


def factory_matches(product, query):
    """ИЛИ между полями, И между условиями; совпадение по целым словам/фразам."""
    values = [query] if isinstance(query, str) else query if isinstance(query, (list, tuple)) else []
    if not values or any(not isinstance(value, str) or not normalize_name(value) for value in values):
        return False
    names = _factory_names(product)
    return all(any(f" {normalize_name(value)} " in f" {name} " for name in names) for value in values)


def factory_conditions(value, aliases):
    """Не теряем неизвестную часть явно заданного многословного значения."""
    query = normalize_name(value)
    matches = factory_mentions(value, aliases)
    remaining = list(query)
    for start, end, _ in matches:
        remaining[start:end] = " " * (end - start)
    if "".join(remaining).strip():
        return [query]
    return list(dict.fromkeys(value for _, _, value in matches))


def search_by_name(catalog, text):
    """Полная фраза выше вхождения; совпадения только по границам слов."""
    query = normalize_name(text)
    if not query or catalog is None or catalog.empty or "Название" not in catalog.columns:
        return []

    categories, subcategories = _aliases(catalog)
    origins = factory_mentions(query, factory_aliases(catalog))
    remaining = list(query)
    for start, end, _ in origins:
        remaining[start:end] = " " * (end - start)
    filter_query = "".join(remaining)
    category_mentions = _mentions(filter_query, categories)
    sub_mentions = _mentions(filter_query, subcategories)
    for start, end, _ in category_mentions + sub_mentions:
        remaining[start:end] = " " * (end - start)
    name_query = " ".join("".join(remaining).split())
    # Название само может совпадать с категорией (например, «Спальня»).
    if not name_query:
        name_query = query
        category_mentions, sub_mentions = [], []
        origins = []

    exact, partial = [], []
    for product in catalog.to_dict("records"):
        if origins and not factory_matches(product, [value for _, _, value in origins]):
            continue
        category = normalize_name(product.get("Категория", ""))
        category = categories.get(category, category)
        sub = normalize_name(product.get("Подкатегория", ""))
        sub = normalize_name(SUBCATEGORY_ALIASES.get(category, {}).get(sub, sub))
        if any(category != value for _, _, value in category_mentions):
            continue
        if any((category, sub) not in values for _, _, values in sub_mentions):
            continue
        name = normalize_name(product.get("Название", ""))
        if name == name_query:
            exact.append(product)
        elif f" {name_query} " in f" {name} ":
            partial.append(product)
    return exact + partial
