"""One refresh owner per HTTP process; requests never initialize Sheets."""
import asyncio
import logging

import pandas as pd

from services import catalog as source
from services.unified_search import candidate_catalog, visible_catalog
from services.name_search import normalize_name

from api.errors import ApiError
from api.dimensions import DIMENSION_KEYS, catalog_dimension_params
from api.cursors import digest
from api.schemas import Health
from api.serializers import ARRAY_FIELDS, TEXT_FIELDS, PublicPolicy, is_true, text

logger = logging.getLogger(__name__)


def public_rows(frame):
    frame = visible_catalog(frame)
    if "ID" not in frame:
        return frame.iloc[:0]
    return frame.loc[frame["ID"].map(text).ne("")].copy()


def public_catalog_revision(frame, policy: PublicPolicy):
    """Hash only inputs to public cards, available filters and catalog ordering.

    No Product models are built here. Hidden rows, DataFrame index labels,
    arbitrary sheet columns and irrelevant admin settings are not revision inputs.
    """
    policy.check_identity()
    card_columns = set(TEXT_FIELDS.values()) | set(ARRAY_FIELDS.values()) | {
        "ID", "Цена", "Цвет", "Фото", "Механизм", "Хит продаж",
    }
    public_columns = {column for column in card_columns if policy.allows(column)}
    # Default ordering still uses price and priority even when not displayed.
    dependencies = public_columns | {"Цена", "Приоритет"}
    for column, fallback in (("Цвет", "search_color"), ("Материал", "search_material"),
                             ("Подкатегория", "search_subcategory")):
        if column in public_columns and column not in frame.columns:
            dependencies.add(fallback)
    columns = sorted(dependencies.intersection(frame.columns))
    # Visibility is represented by membership/order of rows, not raw show flags.
    projection = public_rows(frame).loc[:, columns]
    # A stable missing-value representation also avoids non-finite JSON numbers.
    cells = projection.astype(object).where(projection.notna(), "").astype(str)
    return digest({"version": 3, "public_columns": sorted(public_columns),
                   "summary_fields": policy.summary_fields,
                   "columns": columns, "rows": cells.to_numpy().tolist()})


class CatalogRuntime:
    def __init__(self, interval=150, *, catalog_source=source):
        self.source = catalog_source
        self.interval = interval
        self.ready = False
        self.task = None
        self.stopped = asyncio.Event()

    def _valid(self):
        frame = self.source.CATALOG_CACHE
        return isinstance(frame, pd.DataFrame) and "ID" in frame.columns

    async def start(self):
        if self.task is not None:
            return
        self.stopped.clear()
        await asyncio.to_thread(self.source.restore_catalog_snapshot)
        self.ready = self._valid()
        self.task = asyncio.create_task(self._refresh(), name="api-catalog-refresh")

    async def _refresh(self):
        while not self.stopped.is_set():
            try:
                await self.source.reload_catalog_async()
                self.ready = self._valid()
            except Exception as error:
                logger.warning("Catalog refresh failed: %s", type(error).__name__)
            if self.stopped.is_set():
                break
            try:
                await asyncio.wait_for(self.stopped.wait(), timeout=self.interval)
            except TimeoutError:
                pass

    async def close(self):
        self.stopped.set()
        if self.task is not None:
            # Existing Sheets calls have their own timeout; don't cancel a thread's I/O blindly.
            await self.task
            self.task = None

    def frame(self):
        if not self.ready or not self._valid():
            raise ApiError(503, "CATALOG_UNAVAILABLE", "Каталог временно недоступен")
        # The guarded getter is now a cache-only call. Capture one frame for this request.
        return self.source.get_catalog()

    def health(self):
        loaded = self.ready and self._valid()
        return Health(status="ok" if loaded else "degraded", catalog_loaded=loaded,
                      products=len(public_rows(self.source.CATALOG_CACHE)) if loaded else 0)


def select_catalog(frame, filters, policy: PublicPolicy):
    policy.check_identity()
    params = filters.model_dump(exclude_none=True, include={
        "category", "subcategory", "color", "material", "mechanism", "style", "room",
        "factory", "min_price", "max_price", "hit",
    } | DIMENSION_KEYS)
    policy.check_query(params)
    hit = params.pop("hit", None)
    if "subcategory" in params:
        params["sub_category"] = params.pop("subcategory")
    if "factory" in params:
        params["factory"] = normalize_name(params["factory"])
        if not params["factory"]:
            raise ApiError(422, "VALIDATION_ERROR", "Некорректное название фабрики")
    frame = public_rows(frame)
    params = catalog_dimension_params(params, frame)
    policy.check_query(params)
    selected = candidate_catalog(frame, params)
    if hit is not None:
        if "Хит продаж" in selected:
            selected = selected.loc[selected["Хит продаж"].map(is_true) == hit]
        elif hit:
            selected = selected.iloc[:0]
    return selected
