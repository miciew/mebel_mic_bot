"""HTTP upload adapter for the exact photo search service used by Telegram."""
import asyncio
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile

from api.catalog import public_rows
from api.errors import ApiError
from api.schemas import Interpretation, SearchResponse
from api.search_context import prepare_search
from api.serializers import PublicPolicy
from services.id_search import _id_index, search_by_ids
from services.photo_search import PhotoIndexNotReady, PhotoSearchBusy, PhotoSearchUnavailable
from services.photo_worker import MAX_IMAGE_BYTES, InvalidPhoto, read_image
from services.unified_search import candidate_catalog

router = APIRouter(prefix="/api")


def validate_image(data):
    picture = read_image(data)
    picture.close()


@router.post("/photo-search", response_model=SearchResponse)
async def photo_search(request: Request, response: Response,
                       image: Annotated[UploadFile, File()],
                       q: Annotated[str, Form(max_length=1000)] = "",
                       interpretation: Annotated[Interpretation | None, Form()] = None,
                       category_choice: Annotated[str | None, Form(min_length=1, max_length=200)] = None):
    frame = public_rows(request.app.state.catalog.frame())
    form = await request.form()
    if (set(form) - {"image", "q", "interpretation", "category_choice"} or len(form.getlist("image")) != 1
            or any(len(form.getlist(key)) > 1 for key in ("q", "interpretation", "category_choice"))):
        raise ApiError(422, "VALIDATION_ERROR", "Отправьте одно изображение и условия поиска")
    if image.content_type not in ("image/jpeg", "image/png", "image/webp", "application/octet-stream"):
        raise ApiError(422, "INVALID_IMAGE", "Выберите фотографию JPEG, PNG или WEBP")
    if image.size is not None and image.size > MAX_IMAGE_BYTES:
        raise ApiError(413, "PHOTO_TOO_LARGE", "Отправьте фотографию размером до 10 МБ")
    q = q.strip()
    if (interpretation is not None or category_choice is not None) and not q:
        raise ApiError(422, "VALIDATION_ERROR", "Выбор категории или модели требует текстового запроса")
    policy = PublicPolicy()
    policy.check_identity()
    async def find(service):
        try:
            try:
                data = await image.read(MAX_IMAGE_BYTES + 1)
            finally:
                await image.close()
            if len(data) > MAX_IMAGE_BYTES:
                raise ApiError(413, "PHOTO_TOO_LARGE", "Отправьте фотографию размером до 10 МБ")
            await asyncio.to_thread(validate_image, data)
            params = {}
            if q:
                prepared = await request.app.state.search_runner.run(
                    lambda: prepare_search(frame, q, policy, allow_llm=False,
                        interpretation=interpretation, category_choice=category_choice)
                )
                if isinstance(prepared, SearchResponse):
                    prepared.query = {"photo": True, **prepared.query}
                    return prepared
                params = prepared
            found = await service.search(data, params=params) if params else await service.search(data)
            # Match Telegram: recheck live IDs, visibility and mandatory filters after inference.
            live_frame = public_rows(request.app.state.catalog.frame())
            current_policy = PublicPolicy()
            current_policy.check_identity()
            current_policy.check_query(params)
            live = _id_index(candidate_catalog(live_frame, params))
            products = []
            seen = set()
            for row in found:
                identifier = str(row.get("ID", "")).strip().casefold()
                if identifier not in seen and len(live.get(identifier, [])) == 1:
                    products.append(current_policy.product(live[identifier][0]))
                    seen.add(identifier)
            ids = search_by_ids(live_frame, " ".join(params["ids"])) if params.get("ids") else None
            return SearchResponse(query={"photo": True, **params}, items=products, returned=len(products),
                                  missing_ids=ids.missing if ids else [], ambiguous_ids=ids.ambiguous if ids else [])
        except PhotoIndexNotReady:
            raise ApiError(503, "PHOTO_INDEX_NOT_READY", "Фотоиндекс ещё подготавливается") from None
        except PhotoSearchBusy:
            raise ApiError(429, "PHOTO_SEARCH_BUSY", "Очередь фотоиска заполнена. Попробуйте позже") from None
        except PhotoSearchUnavailable:
            raise ApiError(503, "PHOTO_SEARCH_UNAVAILABLE", "Фотоиск временно недоступен") from None
        except InvalidPhoto:
            raise ApiError(422, "INVALID_IMAGE", "Не удалось прочитать фото. Выберите статичное изображение JPEG, PNG или WEBP") from None

    result = await request.app.state.photo_runtime.run(find)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Result-Count"] = str(result.returned)
    return result
