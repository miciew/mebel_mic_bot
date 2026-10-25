"""Разрешение стабильных ID из кнопок без зависимости от поисковой сессии."""
from keyboards.dynamic import product_callback_id
from services.formatter import get_product_id


def product_from_callback(catalog, token, *, public=True):
    if catalog is None or catalog.empty or "ID" not in catalog.columns:
        return None
    matches = []
    for product in catalog.to_dict("records"):
        identifier = get_product_id(product)
        if not identifier or product_callback_id(identifier) != token:
            continue
        matches.append(product)
    if len(matches) != 1:
        return None
    product = matches[0]
    if public and "Показывать" in product and str(product["Показывать"]).strip() != "Да":
        return None
    return product
