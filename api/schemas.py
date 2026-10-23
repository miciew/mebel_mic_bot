"""Explicit public models; Russian sheet columns never become arbitrary JSON keys."""
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictStr, model_validator


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Product(PublicModel):
    id: StrictStr = Field(min_length=1)
    name: str = ""
    category: str = ""
    subcategory: str = ""
    price: FiniteFloat | None = None
    colors: list[str] = Field(default_factory=list)
    availability: str = ""
    manufacturer: str = ""
    factory: str = ""
    materials: list[str] = Field(default_factory=list)
    delivery_time: str = ""
    rooms: list[str] = Field(default_factory=list)
    styles: list[str] = Field(default_factory=list)
    size: str = ""
    description: str = ""
    photos: list[str] = Field(default_factory=list)
    mechanism: str = ""
    hit: bool | None = None


class CatalogFilters(PublicModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    category: str | None = Field(default=None, min_length=1, max_length=200)
    subcategory: str | None = Field(default=None, min_length=1, max_length=200)
    color: str | None = Field(default=None, min_length=1, max_length=200)
    material: str | None = Field(default=None, min_length=1, max_length=200)
    mechanism: str | None = Field(default=None, min_length=1, max_length=200)
    style: str | None = Field(default=None, min_length=1, max_length=200)
    room: str | None = Field(default=None, min_length=1, max_length=200)
    factory: str | None = Field(default=None, min_length=1, max_length=200)
    min_price: FiniteFloat | None = Field(default=None, ge=0)
    max_price: FiniteFloat | None = Field(default=None, ge=0)
    hit: bool | None = None

    @model_validator(mode="after")
    def validate_price_range(self):
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price exceeds max_price")
        return self


class Sort(str, Enum):
    default = "default"
    price_asc = "price_asc"
    price_desc = "price_desc"
    name_asc = "name_asc"


class ProductsQuery(CatalogFilters):
    limit: int = Field(default=24, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)
    sort: Sort = Sort.default


class ProductFeed(PublicModel):
    items: list[Product]
    total: int
    next_cursor: str | None
    has_more: bool


class FilterValue(PublicModel):
    value: str
    count: int


class PriceRange(PublicModel):
    min: FiniteFloat | None = None
    max: FiniteFloat | None = None


class FilterOptions(PublicModel):
    categories: list[FilterValue] = Field(default_factory=list)
    subcategories: list[FilterValue] = Field(default_factory=list)
    colors: list[FilterValue] = Field(default_factory=list)
    materials: list[FilterValue] = Field(default_factory=list)
    mechanisms: list[FilterValue] = Field(default_factory=list)
    styles: list[FilterValue] = Field(default_factory=list)
    rooms: list[FilterValue] = Field(default_factory=list)
    factories: list[FilterValue] = Field(default_factory=list)
    price: PriceRange = Field(default_factory=PriceRange)


class Clarification(PublicModel):
    type: str
    field: str | None = None
    message: str
    options: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(PublicModel):
    query: dict[str, Any]
    needs_clarification: bool = False
    clarification: Clarification | None = None
    items: list[Product] = Field(default_factory=list)
    returned: int = 0
    missing_ids: list[str] = Field(default_factory=list)
    ambiguous_ids: list[str] = Field(default_factory=list)


class Health(PublicModel):
    status: str
    catalog_loaded: bool
    products: int
