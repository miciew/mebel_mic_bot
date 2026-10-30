"""Адаптер существующих каталога, фильтров и сортировки для CRM."""
from decimal import Decimal, InvalidOperation
import re

from .customer_fields import CustomerError
from .order_fields import MAX_ITEMS, normalize_item


def split_queries(text):
    """Запросы разделяются строками/«;», списки ID — также запятыми и пробелами."""
    if not isinstance(text, str) or not text.strip() or len(text) > 60000:
        raise CustomerError("Введите запросы текстом, каждый с новой строки; не более 60 000 символов.")
    result, seen = [], set()
    for line in re.split(r"[\r\n;]+", text):
        line = line.strip()
        if not line:
            continue
        tokens = [token for token in re.split(r"[\s,]+", line) if token]
        ids = bool(tokens) and (len(tokens) > 1 or "," in line) and all(
            re.fullmatch(r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]+", token) for token in tokens)
        for query in tokens if ids else [line]:
            if len(query) > 500:
                raise CustomerError("Каждый отдельный запрос должен быть не длиннее 500 символов.")
            folded = " ".join(query.casefold().split())
            if folded not in seen:
                seen.add(folded)
                result.append(query)
    if not 1 <= len(result) <= MAX_ITEMS:
        raise CustomerError(f"За один поиск можно передать от 1 до {MAX_ITEMS} отдельных запросов.")
    return result


class OrderCatalog:
    def __init__(self, getter=None):
        if getter is None:
            from services.catalog import get_catalog
            getter = get_catalog
        self.getter = getter

    def records(self):
        catalog = self.getter()
        if catalog is None or catalog.empty or "ID" not in catalog.columns:
            raise CustomerError("Каталог временно недоступен. Можно добавить позицию вручную.")
        return catalog

    def identifiers(self):
        return set(self.records()["ID"].astype(str).str.strip())

    def search(self, query):
        return self._search_one(query, self.records())

    def search_many(self, text):
        queries = split_queries(text)
        catalog = self.records()
        return [{"query": query, "products": self._search_one(query, catalog)} for query in queries]

    def _search_one(self, query, catalog):
        from services.card_settings import get_search_limit
        from services.query_parser import parse_query
        from services.search import filter_products, sort_products

        query = str(query).strip()
        if not query or len(query) > 500:
            raise CustomerError("Введите ID, название или поисковый запрос до 500 символов.")
        exact = catalog[catalog["ID"].astype(str).str.strip().str.casefold() == query.casefold()]
        if not exact.empty:
            return exact.to_dict("records")
        folded = lambda value: " ".join(str(value).casefold().replace("ё", "е").split())
        query_name = folded(query)
        names = catalog["Название"].map(folded)
        named = {name for name in names.unique() if name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", query_name)}
        # «диван Орлеан хаки» учитывает название вместе с цветом и категорией.
        name_mask = names.isin(named) if named else names.str.contains(query_name, regex=False, na=False)
        params = parse_query(query, allow_llm=False)
        if name_mask.any():
            result = filter_products(catalog[name_mask], params)
        elif any(value for key, value in params.items() if key != "dimension_issues"):
            result = filter_products(catalog, params)
        else:
            return []
        return sort_products(result).head(get_search_limit()).to_dict("records")

    def item(self, identifier):
        return self._item(self.records(), identifier)

    def items(self, identifiers):
        catalog = self.records()
        return [self._item(catalog, identifier) for identifier in identifiers]

    @staticmethod
    def _item(catalog, identifier):
        matched = catalog[catalog["ID"].astype(str).str.strip() == str(identifier).strip()]
        if len(matched) != 1:
            raise CustomerError("Товар отсутствует в каталоге или его ID повторяется. Выберите другой товар.")
        product = matched.iloc[0].to_dict()
        price = product.get("Цена")
        try:
            value = Decimal(str(price))
            price = int(value) if value.is_finite() and value == value.to_integral_value() else None
        except (ValueError, InvalidOperation, OverflowError):
            price = None
        return normalize_item({"product_id": str(identifier), "item_type": "Каталожная", "name": product.get("Название"),
            "color": product.get("Цвет"), "size": product.get("Размер"), "quantity": 1, "unit_price": price,
            "discount": 0, "comment": ""}, complete=False)
