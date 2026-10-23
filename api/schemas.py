"""Explicit public models; Russian sheet columns never become arbitrary JSON keys."""
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictStr, model_validator


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SummaryAttribute(PublicModel):
    label: str
    value: str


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
    summary_attributes: list[SummaryAttribute] = Field(default_factory=list)


class DimensionFilters(PublicModel):
    length_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    width_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    height_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    depth_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    min_length_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    max_length_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    min_width_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    max_width_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    min_height_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    max_height_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    min_depth_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None
    max_depth_cm: Annotated[FiniteFloat, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def validate_dimensions(self):
        for axis in ("length_cm", "width_cm", "height_cm", "depth_cm"):
            scalar, minimum, maximum = (getattr(self, prefix + axis) for prefix in ("", "min_", "max_"))
            if scalar is not None and maximum is not None and scalar != maximum:
                raise ValueError("Conflicting dimension limits")
            upper = maximum if maximum is not None else scalar
            if minimum is not None and upper is not None and minimum > upper:
                raise ValueError("Reversed dimension range")
        return self


class Interpretation(str, Enum):
    category = "category"
    model = "model"


class CatalogFilters(DimensionFilters):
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
