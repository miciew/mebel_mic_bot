from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from config import MANAGER_PHONE
from config import ITEM_MENU_SEARCH
from config import ITEM_MENU_CATALOG
from config import ITEM_MENU_DELIVERY
from config import ITEM_MENU_PAY
from config import ITEM_MENU_MANAGER
from config import ITEM_MENU_PHOTO_SEARCH
from aiogram import Router, F
from aiogram.types import Message

from keyboards.main_menu import main_menu, NAME_SEARCH, name_search_menu, ID_SEARCH, id_search_menu, photo_search_menu

from services.catalog import get_catalog_stats, get_catalog

from services.conversation import create_session
from services.conversation import clear_session
from services.conversation import add_question_history
from services.search import get_next_question
from handlers.dialog import send_question

router = Router()

"""
главный диспетчер меню - должен реагировать на нажатия.
"""



@router.message(F.text == ITEM_MENU_SEARCH)
async def start_search(message: Message):

    user_id = message.from_user.id

    clear_session(user_id)
    create_session(user_id)

    catalog_data = get_catalog()
    if catalog_data is None or catalog_data.empty:
        await message.answer("Каталог временно недоступен. Попробуйте позже.", reply_markup=main_menu)
        return

    question = get_next_question({})
    if question:
        add_question_history(user_id, question["field"])
        await send_question(message, question)
    else:
        await message.answer("Введите запрос для поиска мебели.", reply_markup=main_menu)


@router.message(F.text == NAME_SEARCH)
async def start_name_search(message: Message):
    user_id = message.from_user.id
    clear_session(user_id)
    session = create_session(user_id)
    session["search_mode"] = "name"
    await message.answer(
        "Введите название товара или модели. Например: Адмирал.\n"
        "Можно добавить категорию или подкатегорию: угол адмирал, тройка адмирал.",
        reply_markup=name_search_menu,
    )


@router.message(F.text == ID_SEARCH)
async def start_id_search(message: Message):
    user_id = message.from_user.id
    clear_session(user_id)
    session = create_session(user_id)
    session["search_mode"] = "id"
    await message.answer(
        "Введите один или несколько ID товаров через пробел, запятую или с новой строки.\n"
        "Например: MIC00069, MIC00070. Регистр букв не важен.",
        reply_markup=id_search_menu,
    )


@router.message(F.text == ITEM_MENU_CATALOG)
async def catalog(message: Message):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [ InlineKeyboardButton(text="Шкафы, кровати и тд", url = 'https://t.me/+gxjzCyabmmgzZTUy') ],
            [ InlineKeyboardButton(text="Столы и стулья", url = 'https://t.me/+TR-x096FuKk1YWRi') ],
            [ InlineKeyboardButton(text="Мягкая мебель", url = 'https://t.me/+VFUSgukpDtpG-zbC') ],
            [ InlineKeyboardButton(text="Спальни", url='https://t.me/+SaHqbQta12ztojLh') ],
            [ InlineKeyboardButton(text="Кухни", url = 'https://t.me/+TDBWJYZyYrJjYzMy') ],
        ]
    )
    await message.answer("Перейдите в нужный канал:", reply_markup=kb)


@router.message(F.text == ITEM_MENU_PHOTO_SEARCH)
async def start_photo_search(message: Message):
    if message.chat.type != "private":
        await message.answer("Поиск по фото доступен в личном чате с ботом.")
        return
    user_id = message.from_user.id
    clear_session(user_id)
    session = create_session(user_id)
    session["search_mode"] = "photo"
    await message.answer(
        "Отправьте одну фотографию мебели.\n"
        "Желательно, чтобы нужный предмет был хорошо виден.\n"
        "Можно отправить фото или файл JPEG, PNG, WEBP до 10 МБ.",
        reply_markup=photo_search_menu,
    )


@router.message(F.text == ITEM_MENU_DELIVERY)
async def delivery(message: Message):

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Написать в WhatsApp", url=f"https://wa.me/{MANAGER_PHONE}")
            ]
        ]
    )
    await message.answer("🚚 Доставка осуществляется по всей России. По ЧР бесплатно!", reply_markup=kb)



@router.message(F.text == ITEM_MENU_PAY)
async def credit(message: Message):

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Написать в WhatsApp", url=f"https://wa.me/{MANAGER_PHONE}")
            ]
        ]
    )
    await message.answer(
        "💳 Рассрочка доступна только по Чеченской Республике. "
        "Для подробной информации свяжитесь с менеджером:",
        reply_markup=kb
    )


@router.message(F.text == ITEM_MENU_MANAGER)
async def manager(message: Message):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Написать в WhatsApp", url=f"https://wa.me/{MANAGER_PHONE}")
            ]
        ]
    )
    await message.answer("Свяжитесь с менеджером (whatsApp):", reply_markup=kb)





from aiogram.filters import Command


from config import is_admin
from services.cache import clear_cache


@router.message(Command("clear_cache"))
async def clear_search_cache(message: Message):
    if not is_admin(message.from_user.id):
        return

    count = clear_cache()
    await message.answer(
        f"✅ Кэш поиска очищен. Удалено записей: {count}.\n"
        "Для обновления выдачи начните поиск заново."
    )


@router.message(Command("status"))
async def status(message: Message):

    if not is_admin(message.from_user.id):
        return

    stats = get_catalog_stats()

    await message.answer(

        "📊 Статус магазина\n\n"

        f"📦 Товаров: {stats['products']}\n"

        f"🪑 Категорий: {stats['categories']}\n"

        f"❓ Правил вопросов: {stats['questions']}"
    )
