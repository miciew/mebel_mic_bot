"""Stateless HTTP representation of the shared parser and search results."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from api.catalog import public_rows
from api.errors import ApiError
from api.schemas import Clarification, SearchResponse
from api.serializers import PublicPolicy
from services.dimensions import dimension_clarification
from services.query_parser import normalize_corner_query
from services.unified_search import candidate_catalog, execute_search, parse_search_request

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


class SearchRunner:
    """Bound actual in-flight work even after the HTTP wait times out."""
    def __init__(self, workers, timeout):
        self.workers, self.timeout = workers, timeout
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="api-search")
        self.futures = set()
        self.closed = False

    @property
    def active(self):
        return sum(not future.done() for future in self.futures)

    async def run(self, operation):
        if self.closed or self.active >= self.workers:
            raise ApiError(503, "SEARCH_BUSY", "Поиск занят. Попробуйте позже")
        future = asyncio.get_running_loop().run_in_executor(self.executor, operation)
        self.futures.add(future)
        def finished(done):
            self.futures.discard(done)
            # Retrieve a late exception without writing its message or traceback.
            if not done.cancelled():
                done.exception()
        future.add_done_callback(finished)
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.timeout)
        except TimeoutError:
            raise ApiError(504, "SEARCH_TIMEOUT", "Превышено время ожидания поиска") from None

    async def close(self):
        self.closed = True
        self.executor.shutdown(wait=False, cancel_futures=True)


def search_catalog(frame, q):
    frame = public_rows(frame)
    policy = PublicPolicy()
    policy.check_identity()
    request = parse_search_request(frame, q, allow_llm=True)
    params = dict(request.params)
    policy.check_query(params)
    if request.ambiguous_name:
        return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
            type="model_or_category", message="Это категория мебели или название модели?",
            options=["category", "model"], data={"name": params.get("name"), "category": params.get("category")},
        ))
    if request.issues:
        issue = request.issues[0]
        # Only dimension data from the shared parser, never upstream exceptions or file paths.
        data = {key: value for key, value in issue.items() if key in (
            "kind", "field", "start", "end", "text", "named", "value_text", "exact",
        )}
        return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
            type="dimension", field=issue.get("field"), message=dimension_clarification(issue), data=data,
        ))
    if not params:
        raise ApiError(422, "QUERY_NOT_RECOGNIZED", "Укажите модель, артикул или характеристики мебели")
    # Describe the same unresolved choices as the bot, using shared candidate selection.
    if params.get("name") and not params.get("category"):
        if not policy.allows("Категория"):
            raise ApiError(422, "FIELD_NOT_PUBLIC", "Поиск требует закрытую характеристику")
        candidates = candidate_catalog(frame, {"name": params["name"]})
        categories = list(dict.fromkeys(str(value).strip().lower()
                                       for value in candidates["Категория"].dropna()
                                       if str(value).strip())) if "Категория" in candidates else []
        if len(categories) > 1:
            return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
                type="model_category", field="category", message="Модель встречается в разных категориях.",
                options=categories,
            ))
        if len(categories) == 1:
            params["category"] = categories[0]
    normalize_corner_query(params, frame)
    policy.check_query(params)
    sides = (params.get("dimension_sides") or {}).get("fields", ())
    if "углов" in str(params.get("sub_category", "")) and len(sides) == 1:
        field = "width_cm" if "length_cm" in sides else "length_cm"
        if not params.get(field) and params.get("min_" + field) is None and params.get("max_" + field) is None:
            return SearchResponse(query=params, needs_clarification=True, clarification=Clarification(
                type="corner_side", field=field, message="Укажите размер второй стороны угловой мебели в сантиметрах.",
            ))
    # No Telegram session or separate selection algorithm: execute the shared service verbatim.
    result = execute_search(frame, params)
    items = [policy.product(product) for product in result.products if product.get("ID") is not None]
    return SearchResponse(query=params, items=items, returned=len(items),
                          missing_ids=result.missing, ambiguous_ids=result.ambiguous)


@router.get("/search", response_model=SearchResponse)
async def search(request: Request, response: Response, q: Annotated[str, Query(min_length=1, max_length=1000)]):
    q = q.strip()
    if not q:
        raise ApiError(422, "QUERY_NOT_RECOGNIZED", "Введите поисковый запрос")
    frame = request.app.state.catalog.frame()
    result = await request.app.state.search_runner.run(lambda: search_catalog(frame, q))
    response.headers["X-Result-Count"] = str(result.returned)
    return result
