"""Поиск по одной фотографии; карточки и навигация общие с обычным подбором."""
import io
import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.types import Message

from config import is_admin
from handlers.dialog import send_product
from keyboards.main_menu import photo_search_menu, main_menu
from services.catalog import get_catalog
from services.conversation import get_session, set_search_results
from services.id_search import _id_index
from services.photo_search import PhotoSearch, PhotoIndexNotReady, PhotoSearchBusy
from services.photo_worker import MAX_IMAGE_BYTES, InvalidPhoto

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
        text = message.text or ""
        if text.startswith("/") or text == "🏠 Главное меню":
            return False
        session = get_session(message.from_user.id)
        return bool(session and session.get("search_mode") == "photo")


class LimitedPhotoBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_IMAGE_BYTES:
            raise InvalidPhoto("Отправьте фотографию размером до 10 МБ.")
        return super().write(data)


@router.message(ActivePhotoSearch())
async def search_photo(message: Message, photo_search: PhotoSearch):
    user_id = message.from_user.id
    session = get_session(user_id)
    if message.media_group_id:
        await message.answer("Отправьте одну фотографию отдельным сообщением, без альбома.",
                             reply_markup=photo_search_menu)
        return
    media = message.photo[-1] if message.photo else message.document
    if not media:
        await message.answer("Пришлите фотографию мебели или выберите другой способ поиска.",
                             reply_markup=photo_search_menu)
        return
    if message.document and not (
        (message.document.mime_type or "").startswith("image/")
        or (message.document.file_name or "").casefold().endswith((".jpg", ".jpeg", ".png", ".webp"))
    ):
        await message.answer("Отправьте фотографию JPEG, PNG или WEBP.", reply_markup=photo_search_menu)
        return
    if (media.file_size or 0) > MAX_IMAGE_BYTES:
        await message.answer("Отправьте фотографию размером до 10 МБ.", reply_markup=photo_search_menu)
        return
    if session.get("photo_busy"):
        await message.answer("Предыдущая фотография ещё обрабатывается. Дождитесь результата.")
        return
    session["photo_busy"] = True
    set_search_results(user_id, [])

    def current():
        return get_session(user_id) is session and session.get("search_mode") == "photo"

    try:
        await message.answer("Ищу похожую мебель…", reply_markup=photo_search_menu)
        with LimitedPhotoBuffer() as buffer:
            await message.bot.download(media.file_id, destination=buffer)
            products = await photo_search.search(buffer.getvalue())
        if not current():
            return
        # Цена, описание и доступность могли измениться во время обработки снимка.
        live = _id_index(get_catalog())
        products = [live[key][0] for product in products
                    if len(live.get(key := str(product["ID"]).strip().casefold(), [])) == 1]
        set_search_results(user_id, products)
        if not products:
            await message.answer(
                "Похожая мебель не найдена. Попробуйте другой ракурс или выберите подбор по параметрам.",
                reply_markup=photo_search_menu,
            )
            return
        await message.answer(
            f"Найдено похожих товаров: {len(products)}.\n"
            "Листайте карточки или отправьте другую фотографию.", reply_markup=photo_search_menu,
        )
        await send_product(message, products[0], index=0, total=len(products))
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
        session["photo_busy"] = False


@router.message(F.chat.type == "private", F.photo | F.document)
async def photo_without_search_mode(message: Message):
    await message.answer("Для поиска похожей мебели нажмите «📷 Поиск по фото» в главном меню.",
                         reply_markup=main_menu)
