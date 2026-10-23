"""Stateless HTTP representation of the shared parser and search results."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from api.catalog import public_rows
from api.errors import ApiError
from api.schemas import Interpretation, SearchResponse
from api.search_context import prepare_search
from api.serializers import PublicPolicy
from services.unified_search import execute_search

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


def search_catalog(frame, q, interpretation=None, category_choice=None):
    frame = public_rows(frame)
    policy = PublicPolicy()
    policy.check_identity()
    params = prepare_search(frame, q, policy, interpretation=interpretation, category_choice=category_choice)
    if isinstance(params, SearchResponse):
        return params
    # No Telegram session or separate selection algorithm: execute the shared service verbatim.
    result = execute_search(frame, params)
    items = [policy.product(product) for product in result.products if product.get("ID") is not None]
    return SearchResponse(query=params, items=items, returned=len(items),
                          missing_ids=result.missing, ambiguous_ids=result.ambiguous)


@router.get("/search", response_model=SearchResponse)
async def search(request: Request, response: Response, q: Annotated[str, Query(min_length=1, max_length=1000)],
                 interpretation: Interpretation | None = None,
                 category_choice: Annotated[str | None, Query(min_length=1, max_length=200)] = None):
    q = q.strip()
    if not q:
        raise ApiError(422, "QUERY_NOT_RECOGNIZED", "Введите поисковый запрос")
    frame = request.app.state.catalog.frame()
    result = await request.app.state.search_runner.run(lambda: search_catalog(frame, q, interpretation, category_choice))
    response.headers["X-Result-Count"] = str(result.returned)
    return result
