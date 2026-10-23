"""Run separately from Telegram: uvicorn api.app:app --workers 1."""
from contextlib import asynccontextmanager
import logging
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException

from api.catalog import CatalogRuntime
from api.cursors import Cursors
from api.errors import ApiError, error_response
from api.filters import router as filters_router
from api.products import router as products_router
from api.photo_runtime import PhotoRuntime
from api.photo_search import router as photo_router
from api.schemas import Health
from api.search import SearchRunner, router as search_router
from api.settings import Settings
from api.upload_limits import PhotoUploadLimit

logger = logging.getLogger("mebel.api")


def create_app(settings=None, *, runtime=None, photo_runtime=None):
    settings = settings or Settings.from_env()
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    @asynccontextmanager
    async def lifespan(application):
        catalog = runtime if runtime is not None else CatalogRuntime(settings.refresh_interval)
        runner = SearchRunner(settings.search_workers, settings.search_timeout)
        photos = photo_runtime if photo_runtime is not None else PhotoRuntime(settings, catalog)
        application.state.catalog = catalog
        application.state.cursors = Cursors(settings.cursor_secret)
        application.state.search_runner = runner
        application.state.photo_runtime = photos
        try:
            await catalog.start()
            await photos.start()
            yield
        finally:
            try:
                await photos.close()
            finally:
                try:
                    await runner.close()
                finally:
                    await catalog.close()

    application = FastAPI(title="Миц Мебель API", version="1.0.0", lifespan=lifespan)

    @application.exception_handler(ApiError)
    async def api_error(_request, error):
        return error_response(error.status, error.code, error.message)

    @application.exception_handler(RequestValidationError)
    async def validation_error(_request, error):
        # Never echo the submitted value, exception context or upstream detail.
        fields = sorted({".".join(str(part) for part in item["loc"]) for item in error.errors()})
        return error_response(422, "VALIDATION_ERROR", "Некорректные параметры запроса", fields=fields)

    @application.exception_handler(HTTPException)
    async def http_error(_request, error):
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(error.status_code, "HTTP_ERROR")
        response = error_response(error.status_code, code, "Запрос недоступен")
        if error.status_code == 405 and error.headers and "Allow" in error.headers:
            response.headers["Allow"] = error.headers["Allow"]
        return response

    @application.middleware("http")
    async def request_log(request, call_next):
        started = perf_counter()
        try:
            response = await call_next(request)
        except Exception as error:
            logger.error("Unhandled API error: %s", type(error).__name__)
            response = error_response(500, "INTERNAL_ERROR", "Внутренняя ошибка API")
        route = request.scope.get("route")
        logger.info("%s %s status=%s duration_ms=%.1f results=%s", request.method,
                    getattr(route, "path", "unmatched"), response.status_code,
                    (perf_counter() - started) * 1000, response.headers.get("X-Result-Count", "-"))
        return response

    application.add_middleware(PhotoUploadLimit)
    application.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins),
                               allow_methods=["GET", "POST"], allow_headers=["Accept", "Content-Type"],
                               allow_credentials=False, expose_headers=["X-Result-Count"])

    @application.get("/api/health", response_model=Health)
    async def health(request: Request):
        return request.app.state.catalog.health()

    application.include_router(products_router)
    application.include_router(filters_router)
    application.include_router(search_router)
    application.include_router(photo_router)
    return application


app = create_app()
