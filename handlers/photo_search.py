"""Поиск по одной фотографии; карточки и навигация общие с обычным подбором."""
import io
import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.types import Message

from config import is_admin
from keyboards.main_menu import search_menu
from services.catalog import get_catalog
from services.conversation import get_session, set_search_results, clear_session, create_session, update_query
from services.id_search import _id_index
from services.photo_search import PhotoSearch, PhotoIndexNotReady, PhotoSearchBusy
from services.photo_worker import MAX_IMAGE_BYTES, InvalidPhoto
from services.unified_search import parse_search_request, candidate_catalog, SearchResult
from services.search_sorting import sort_search_products
from services.waiting import start_search_progress, search_stage

photo_search_menu = search_menu

logger = logging.getLogger(__name__)
router = Router()


def admin_private(message):
    return bool(message.from_user and is_admin(message.from_user.id)
                and message.chat.type == "private" and message.chat.id == message.from_user.id)


@router.message(Command("reindex_photos"))
async def reindex_photos(message: Message, photo_search: PhotoSearch):
    if not admin_private(message):
        return
    photo_search.request_sync(force=True)
    await message.answer(
        "Сверка фотоиндекса поставлена в очередь. Проверю все фотографии из Dropbox; "
        "векторы неизменившихся файлов будут использованы повторно.\n"
        "Состояние: /photo_index_status."
    )


@router.message(Command("photo_index_status"))
async def photo_index_status(message: Message, photo_search: PhotoSearch):
    if not admin_private(message):
        return
    status = await photo_search.status()
    progress = status["progress"]
    state = "обновляется" if status["indexing"] else ("в очереди" if status["queued"] else "ожидание")
    updated = datetime.fromtimestamp(status["updated_at"]).isoformat(sep=" ", timespec="seconds") if status["updated_at"] else "ещё не было"
    await message.answer(
        f"Фотоиндекс: {state}.\nТоваров: {status['products']}. Фото: {status['photos']}.\n"
        f"Последняя сверка: {updated}.\n"
        f"Последний проход: {progress['done']}/{progress['total']}, ошибок файлов: {progress['failed']}."
        + ("\nОбновление не завершено. Проверьте журнал бота и повторите /reindex_photos."
           if status["error"] else ""),
        parse_mode=None,
    )


class ActivePhotoSearch(Filter):
    async def __call__(self, message: Message):
        if message.chat.type != "private" or not message.from_user:
            return False
        return bool(message.photo or message.document)


class LimitedPhotoBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_IMAGE_BYTES:
            raise InvalidPhoto("Отправьте фотографию размером до 10 МБ.")
        return super().write(data)


@router.message(ActivePhotoSearch())
async def search_photo(message: Message, photo_search: PhotoSearch, *, reuse_photo=False, user_id=None):
    user_id = message.from_user.id if user_id is None else user_id
    session = create_session(user_id)
    if message.media_group_id:
        await message.answer("Отправьте одну фотографию отдельным сообщением, без альбома.",
                             reply_markup=photo_search_menu)
        return
    media = message.photo[-1] if message.photo else message.document
    file_id = session.get("photo_file_id") if reuse_photo else (media.file_id if media else None)
    if not file_id:
        await message.answer("Пришлите фотографию мебели или выберите другой способ поиска.",
                             reply_markup=photo_search_menu)
        return
    if not reuse_photo and message.document and not (
        (message.document.mime_type or "").startswith("image/")
        or (message.document.file_name or "").casefold().endswith((".jpg", ".jpeg", ".png", ".webp"))
    ):
        await message.answer("Отправьте фотографию JPEG, PNG или WEBP.", reply_markup=photo_search_menu)
        return
    if not reuse_photo and (media.file_size or 0) > MAX_IMAGE_BYTES:
        await message.answer("Отправьте фотографию размером до 10 МБ.", reply_markup=photo_search_menu)
        return
    if session.get("photo_busy") and (not reuse_photo or session.get("photo_busy_revision") == session.get("search_revision")):
        await message.answer("Предыдущая фотография ещё обрабатывается. Дождитесь результата.")
        return
    if not reuse_photo:
        start_search_progress()
        request = parse_search_request(get_catalog(), message.caption or "", allow_llm=False)
        clear_session(user_id)
        session = create_session(user_id)
        session["search_mode"] = "unified"
        session["photo_file_id"] = file_id
        update_query(user_id, {"photo": True})
        if request.params or request.issues or request.ambiguous_name:
            from handlers.unified_search import handle_text
            request.params["photo"] = True
            await handle_text(message, photo_search, text_override=message.caption, request_override=request)
            return
    session["photo_busy"] = True
    revision = session.get("search_revision", 0)
    session["photo_busy_revision"] = revision
    set_search_results(user_id, [])

    def current():
        return get_session(user_id) is session and session.get("search_revision", 0) == revision

    try:
        start_search_progress()
        search_stage("Загружаю фотографию для поиска…", slow_text="Ожидаю файлы…")
        await message.answer("Ищу похожую мебель…", reply_markup=photo_search_menu)
        with LimitedPhotoBuffer() as buffer:
            await message.bot.download(file_id, destination=buffer)
            search_stage("Подбираю товары…", slow_text="Сравниваю фотографию с каталогом…")
            params = {key: value for key, value in session["query"].items() if key != "photo"}
            products = await photo_search.search(buffer.getvalue(), params=params) if params else await photo_search.search(buffer.getvalue())
        if not current():
            return
        # Цена, описание и доступность могли измениться во время обработки снимка.
        live = _id_index(get_catalog())
        products = [live[key][0] for product in products
                     if len(live.get(key := str(product["ID"]).strip().casefold(), [])) == 1]
        # Повторно проверяем условия по актуальным данным после долгого сравнения.
        candidates = candidate_catalog(get_catalog(), session["query"])
        allowed = {str(value).strip().casefold() for value in candidates.get("ID", [])}
        products = [product for product in products if str(product["ID"]).strip().casefold() in allowed]
        products = sort_search_products(products, session["query"].get("sort"))
        from handlers.unified_search import present_results
        await present_results(message, SearchResult(products=products), user_id=user_id)
    except PhotoIndexNotReady:
        if current():
            await message.answer("Поиск по фото ещё подготавливается. Попробуйте позже или выберите другой поиск.",
                                 reply_markup=photo_search_menu)
    except PhotoSearchBusy:
        if current():
            await message.answer("Сейчас много запросов. Попробуйте отправить фото немного позже.",
                                 reply_markup=photo_search_menu)
    except InvalidPhoto as error:
        if current():
            await message.answer(str(error), reply_markup=photo_search_menu)
    except Exception as error:
        logger.warning("Поиск по фото: %s", type(error).__name__)
        if current():
            await message.answer("Не удалось выполнить поиск по фото. Попробуйте позже или выберите другой поиск.",
                                 reply_markup=photo_search_menu)
    finally:
        if session.get("photo_busy_revision") == revision:
            session["photo_busy"] = False
