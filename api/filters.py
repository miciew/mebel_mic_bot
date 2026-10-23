"""Facet values from visible rows; every count uses the same shared filtering rules."""
from typing import Annotated

from fastapi import APIRouter, Query, Request

from api.catalog import public_rows, select_catalog
from api.schemas import CatalogFilters, FilterOptions, FilterValue, PriceRange
from api.serializers import PublicPolicy, number, text, values
from services.colors import normalize_colors
from services.mechanisms import ANY_MECHANISM, WITH_MECHANISM, normalize_mechanism
from services.name_search import _factory_names

router = APIRouter(prefix="/api")


def options(frame, policy, column, key, *, split=False):
    if not policy.allows(column) or (key == "factory" and not policy.allows("Производитель")):
        return []
    candidates = set()
    for product in frame.to_dict("records"):
        value = text(product.get(column))
        if key == "factory":
            candidates.update(name for name in _factory_names(product) if text(name))
            continue
        if key == "color":
            value = normalize_colors(value)
        elif key == "mechanism":
            value = normalize_mechanism(value, text(product.get("Категория"))) or ""
            if value in (ANY_MECHANISM, WITH_MECHANISM):
                continue
        candidates.update(values(value) if split else ([value] if value else []))
    result = []
    for value in sorted(candidates, key=lambda item: (item.casefold(), item)):
        count = len(select_catalog(frame, CatalogFilters(**{key: value}), policy))
        if count:
            result.append(FilterValue(value=value, count=count))
    return result


@router.get("/categories", response_model=list[FilterValue])
def categories(request: Request):
    policy = PublicPolicy()
    policy.check_identity()
    return options(public_rows(request.app.state.catalog.frame()), policy, "Категория", "category")


@router.get("/filters", response_model=FilterOptions)
def filters(request: Request, query: Annotated[CatalogFilters, Query()]):
    policy = PublicPolicy()
    frame = select_catalog(request.app.state.catalog.frame(), query, policy)
    prices = [value for raw in frame.get("Цена", []) if (value := number(raw)) is not None] if policy.allows("Цена") else []
    return FilterOptions(
        categories=options(frame, policy, "Категория", "category"),
        subcategories=options(frame, policy, "Подкатегория", "subcategory"),
        colors=options(frame, policy, "Цвет", "color", split=True),
        materials=options(frame, policy, "Материал", "material", split=True),
        mechanisms=options(frame, policy, "Механизм", "mechanism"),
        # These fields use whole-cell matching in the existing service.
        styles=options(frame, policy, "Стиль", "style"),
        rooms=options(frame, policy, "Комната", "room"),
        factories=options(frame, policy, "Фабрика", "factory"),
        price=PriceRange(min=min(prices) if prices else None, max=max(prices) if prices else None),
    )
