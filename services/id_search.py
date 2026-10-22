"""Точное сравнение ID доступных товаров без LLM и преобразования в числа."""
from dataclasses import dataclass
import re


def _id_index(catalog):
    if catalog is None or catalog.empty or "ID" not in catalog.columns:
        return {}
    if "Показывать" in catalog.columns:
        catalog = catalog.loc[catalog["Показывать"].fillna("").astype(str).str.strip() == "Да"]
    index = {}
    identifiers = catalog["ID"].fillna("").astype(str).str.strip().str.casefold()
    for identifier, product in zip(identifiers, catalog.to_dict("records")):
        if identifier:
            index.setdefault(identifier, []).append(product)
    return index


def search_by_id(catalog, text):
    return _id_index(catalog).get(str(text).strip().casefold(), [])


@dataclass
class IdSearchResult:
    products: list[dict]
    missing: list[str]
    ambiguous: list[str]


def search_by_ids(catalog, text):
    """Сохраняем порядок запроса; неоднозначные ID не превращаем в случайный товар."""
    index = _id_index(catalog)
    result = IdSearchResult(products=[], missing=[], ambiguous=[])
    seen = set()
    for identifier in re.split(r"[\s,]+", str(text).strip()):
        key = identifier.casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        matches = index.get(key, [])
        if not matches:
            result.missing.append(identifier)
        elif len(matches) > 1:
            result.ambiguous.append(identifier)
        else:
            result.products.append(matches[0])
    return result
