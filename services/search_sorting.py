"""Явная сортировка всей подходящей выдачи до применения лимита."""
from services.product_parser import numeric_price

SORT_OPTIONS = {"price_asc": "Сначала дешевле", "price_desc": "Сначала дороже"}


def sort_search_products(products, order):
    if order not in SORT_OPTIONS:
        return list(products)

    def key(product):
        try:
            price = numeric_price(product.get("Цена"))
        except (ValueError, TypeError):
            return True, 0
        return False, price if order == "price_asc" else -price

    # Неизвестная цена всегда в конце; равные цены сохраняют исходный порядок.
    return sorted(products, key=key)
