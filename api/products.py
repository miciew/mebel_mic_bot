"""Full catalog feed: filtering belongs to the shared services, cursors to HTTP."""
from typing import Annotated
import hashlib

from fastapi import APIRouter, Query, Request, Response

from services.id_search import search_by_id
from services.search import sort_products

from api.catalog import public_rows, select_catalog
from api.cursors import digest
from api.errors import ApiError
from api.schemas import Product, ProductFeed, ProductsQuery, Sort
from api.serializers import PublicPolicy, number, text

router = APIRouter(prefix="/api")


def ordered(frame, sort):
    frame = frame.copy()
    # Stable ID tie-break, followed by the service's default priority/price order.
    frame = frame.iloc[sorted(range(len(frame)), key=lambda index: text(frame.iloc[index].get("ID")).casefold())]
    if sort == Sort.default:
        return sort_products(frame)
    records = frame.to_dict("records")
    if sort == Sort.name_asc:
        positions = sorted(range(len(records)), key=lambda index: text(records[index].get("Название")).casefold())
    else:
        def key(index):
            price = number(records[index].get("Цена"))
            return (price is None, (price if sort == Sort.price_asc else -price) if price is not None else 0)
        positions = sorted(range(len(records)), key=key)
    return frame.iloc[positions]


@router.get("/products", response_model=ProductFeed)
def products(request: Request, response: Response, query: Annotated[ProductsQuery, Query()]):
    frame = request.app.state.catalog.frame()
    policy = PublicPolicy()
    if query.sort in (Sort.price_asc, Sort.price_desc) and not policy.allows("Цена"):
        raise ApiError(422, "FIELD_NOT_PUBLIC", "Сортировка по закрытой характеристике недоступна")
    if query.sort == Sort.name_asc and not policy.allows("Название"):
        raise ApiError(422, "FIELD_NOT_PUBLIC", "Сортировка по закрытой характеристике недоступна")
    selected = ordered(select_catalog(frame, query, policy), query.sort)
    items = [policy.product(product) for product in selected.to_dict("records")]
    # No internal sheet values are embedded in the token, even in base64 form.
    revision = hashlib.sha256(public_rows(frame).astype(str).to_csv(index=True).encode()).hexdigest()
    snapshot = digest({"revision": revision, "items": [item.model_dump() for item in items],
                       "private": sorted(policy.private)})
    scope = digest(query.model_dump(mode="json", exclude={"cursor"}))
    cursors = request.app.state.cursors
    offset = cursors.decode(query.cursor, snapshot, scope) if query.cursor else 0
    if offset > len(items):
        raise ApiError(422, "INVALID_CURSOR", "Некорректный курсор")
    batch = items[offset:offset + query.limit]
    end = offset + len(batch)
    has_more = end < len(items)
    response.headers["X-Result-Count"] = str(len(batch))
    return ProductFeed(items=batch, total=len(items), has_more=has_more,
                       next_cursor=cursors.encode(end, snapshot, scope) if has_more else None)


@router.get("/products/{product_id}", response_model=Product)
def product_by_id(product_id: str, request: Request):
    policy = PublicPolicy()
    policy.check_identity()
    found = search_by_id(public_rows(request.app.state.catalog.frame()), product_id)
    if not found:
        raise ApiError(404, "PRODUCT_NOT_FOUND", "Товар не найден")
    if len(found) != 1:
        raise ApiError(409, "PRODUCT_ID_AMBIGUOUS", "Артикул неоднозначен")
    return policy.product(found[0])
