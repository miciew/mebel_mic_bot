"""Минимальный снимок выдачи, сохраняемый вместе с черновиком правок товара."""
from copy import deepcopy

from services.conversation import get_session
from services.formatter import get_product_id
from services.unified_search import visible_catalog


def capture_search(owner, identifier, *, message_id=None, mode="admin"):
    session = get_session(owner)
    if not session or message_id is not None and message_id not in session.get("product_message_ids", set()):
        return None
    identifiers = [get_product_id(product) for product in session.get("search_results", [])]
    from keyboards.dynamic import product_callback_id
    identifier = next((key for key in identifiers if key == identifier or product_callback_id(key) == identifier), None)
    if identifier not in identifiers:
        return None
    return {"query": deepcopy(session["query"]), "identifiers": identifiers,
            "index": identifiers.index(identifier), "selected": identifier, "mode": mode,
            "search_mode": session.get("search_mode", "unified"), "photo_file_id": session.get("photo_file_id"),
            "search_view": session.get("search_view", "cards"),
            **({"similar_return": deepcopy(session["similar_return"])} if session.get("similar_return") else {})}


def attach_search(service, owner, draft, context):
    if context and not draft.get("search_return"):
        draft["search_return"] = deepcopy(context)
        service.store.put(owner, draft)


def return_products(context, catalog, product_override=None):
    if catalog is None or catalog.empty:
        raise ValueError("Каталог временно недоступен. Повторите возврат позже.")
    by_id = {}
    for product in visible_catalog(catalog).to_dict("records"):
        if product_override and get_product_id(product) == get_product_id(product_override):
            product = dict(product, **product_override)
        by_id.setdefault(get_product_id(product), []).append(product)
    identifiers = context["identifiers"]
    products = [by_id[key][0] for key in identifiers if len(by_id.get(key, [])) == 1]
    if not products:
        raise ValueError("Товары прежней выдачи больше недоступны. Начните новый поиск.")
    selected = next((index for index, product in enumerate(products)
                     if get_product_id(product) == context["selected"]), None)
    if selected is None:
        selected = min(context["index"], len(products) - 1)
    return products, selected
