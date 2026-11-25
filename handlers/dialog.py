from urllib.parse import quote
from copy import deepcopy
import asyncio
import re
import logging
import sqlite3

from config import is_admin
from services.favorites import get_favorites_store

from services.catalog import catalog_refresh_loop, get_catalog
from services.search import search, get_next_question, filter_for_question, auto_select_subcategory

from aiogram import Router, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardRemove,
    InputMediaPhoto,
)

import os
from keyboards.main_menu import main_menu, main_menu_for, name_search_menu, id_search_menu
from services.name_search import normalize_name, search_by_name
from services.id_search import search_by_ids
from services.publication_media import split_text
from aiogram.enums import ChatAction

from services.dimensions import (parse_dimension_constraints, dimension_clarification,
                                 resolve_dimension_clarification)
from services.dictionaries import DIMENSION_ALIASES, DIMENSION_LABELS
from services.conversation import (
    get_session,
    update_query,
    set_search_results,
    get_search_results,
    get_search_index,
    set_search_index,
    set_current_question,
    get_current_question,
    clear_current_question,
    clear_session,
    create_session,
    add_question_history,
    get_question_history,
    remove_last_question_history,
    save_retry_context,
    restore_retry_context,
)

from services.query_parser import parse_query, find_alias, normalize_dimension_query
from services.dictionaries import CATEGORY_ALIASES
from services.price_input import parse_price_answer
from services.mechanisms import normalize_mechanism
from services.colors import ANY_COLOR, normalize_color_filter
from services.text_delivery import send_card_text
from services.product_detail_media import send_detail_media
from services.product_card_media import send_card_media

from services.search import search

from services.formatter import (
    format_search_summary,
    format_product,
    format_product_details,
    get_product_id,
    get_product_name,
    get_product_photo,
)

from services.logger import log_search
from services.waiting import start_search_progress, search_stage, search_is_current

from keyboards.dynamic import (
    make_keyboard,
    product_keyboard,
    product_callback_id,
    product_action_rows,
    no_results_keyboard,
    RETRY_ANSWER,
    RESTART_SEARCH,
)


def normalize_answer(field, text, category=None):

    text = text.strip()
    if field == "mechanism":
        return normalize_mechanism(text, category)
    if field == "color":
        return normalize_color_filter(text)

    # ==========================================
    # ЦЕНА (минимальная и максимальная)
    # ==========================================

    if field in ("max_price", "min_price", "price_max"):
        return parse_price_answer(text)

    # ==========================================
    # Подкатегория
    # ==========================================

    if field == "sub_category":
        return (
            text.strip()
            .lower()
            .replace("ё", "е")
        )

    # ==========================================
    # Размеры
    # ==========================================

    if field in (
        "width_cm",
        "depth_cm",
        "length_cm",
        "height_cm"
    ):

        value = (
            text.lower()
            .replace("см", "")
            .replace(",", ".")
            .strip()
        )

        number = float(value)

        if number < 10:
            number *= 100

        return number

    return text



router = Router()

async def typing(target):
    """
    Показывает пользователю статус «бот печатает».
    Работает и для Message, и для CallbackQuery.
    """

    if isinstance(target, Message):
        chat_id = target.chat.id
        bot = target.bot
    else:
        chat_id = target.message.chat.id
        bot = target.bot

    await bot.send_chat_action(
        chat_id,
        ChatAction.TYPING
    )


async def send_question(message: Message, question: dict):
    """
    Отправляет следующий вопрос пользователю.

    Если у вопроса есть варианты — показывает клавиатуру.
    Если вариантов нет — оставляет кнопки навигации.
    """

    question = deepcopy(question)
    buttons = list(question.get("buttons") or [])
    if question["field"] == "color":
        buttons = ["Любой цвет", *[button for button in buttons
                                  if normalize_color_filter(button) != ANY_COLOR]]
    question["buttons"] = buttons

    session = create_session(message.from_user.id)
    session["current_question_data"] = deepcopy(question)
    session["keyboard_question"] = deepcopy(question) if question.get("buttons") else None
    set_current_question(message.from_user.id, question["field"])

    await message.answer(
        question["text"],
        reply_markup=make_keyboard(buttons, first_button_full_width=question["field"] == "color"),
    )



async def send_no_results(message: Message):
    user_id = message.from_user.id
    session = create_session(user_id)
    clear_current_question(user_id)
    session["awaiting_no_results_action"] = True
    session["search_results"] = []
    session["product_message_ids"] = set()
    session["search_index"] = 0
    await message.answer(
        format_search_summary(session["query"], 0) +
        "\n\nВыберите: ответить повторно или начать поиск заново.",
        parse_mode=None,
        reply_markup=no_results_keyboard(),
    )
    from handlers.search_explanation import offer_empty_search
    await offer_empty_search(message, user_id)


# ==========================================================
# НАСТРОЙКИ
# ==========================================================

MANAGER_WHATSAPP = os.getenv("MANAGER_PHONE")

# ==========================================================
# ОБЫЧНОЕ СООБЩЕНИЕ ПОЛЬЗОВАТЕЛЯ
# ==========================================================
@router.message(F.text == "🏠 Главное меню")
@router.callback_query(F.data == "product:menu")
async def product_menu(event: Message | CallbackQuery):
    await typing(event)

    user_id = event.from_user.id
    clear_session(user_id)
    create_session(user_id)

    if isinstance(event, CallbackQuery):
        await event.answer()
        message = event.message
    else:
        message = event

    await message.answer(
        "🏠 Главное меню",
        reply_markup=main_menu_for(user_id, message.chat.type),
    )


@router.message(F.text)
async def unified_dialog(message: Message, photo_search=None):
    from handlers.unified_search import handle_text
    await handle_text(message, photo_search)


async def dialog(message: Message, *, parsed_override=None, preserve_query=False):

    # бот печатает...
    await typing(message)

    user_id = message.from_user.id

    # Клавиатура Telegram может остаться после сброса или истечения сессии.
    if message.text.strip() == RESTART_SEARCH:
        clear_session(user_id)
        create_session(user_id)
        catalog = get_catalog()
        if catalog is None or catalog.empty:
            await message.answer(
                "Каталог временно недоступен. Попробуйте позже.",
                reply_markup=ReplyKeyboardRemove(),
            )
            return
        question = get_next_question({})
        if question:
            add_question_history(user_id, question["field"])
            await send_question(message, question)
        else:
            await message.answer(
                "Введите запрос для поиска мебели.",
                reply_markup=ReplyKeyboardRemove(),
            )
        return

    session = create_session(user_id)

    text = message.text.strip()

    if not text:
        return

    if text.startswith("/"):
        await message.answer(
            "Напишите запрос о мебели или выберите действие в меню. Для начала заново — /start.",
            reply_markup=main_menu,
        )
        return

    if text == RETRY_ANSWER and not session.get("awaiting_no_results_action"):
        question = session.get("current_question_data")
        if question:
            await send_question(message, question)
        else:
            await message.answer("Введите запрос для поиска мебели.", reply_markup=main_menu)
        return

    if session.get("search_mode") == "name":
        await show_name_results(message, text)
        return

    if session.get("search_mode") == "id":
        await show_id_results(message, text)
        return

    # Эти действия обрабатываются до разбора цены/цвета и кнопки «Назад».
    if session.get("awaiting_no_results_action"):
        if text == RETRY_ANSWER:
            question = restore_retry_context(user_id)
            if question:
                await send_question(message, question)
            else:
                await message.answer(
                    "Введите запрос заново, изменив условия поиска.",
                    reply_markup=ReplyKeyboardRemove(),
                )
        else:
            await send_no_results(message)
        return

    # ==========================================
    # КНОПКА НАЗАД
    # ==========================================

    if text.startswith("⬅"):

        session.pop("pending_dimensions", None)

        history = get_question_history(user_id)

        # После выдачи текущего вопроса нет: возвращаем именно последний ответ.
        if history and not get_current_question(user_id):
            question = restore_retry_context(user_id)
            if question:
                await send_question(message, question)
                return

        if len(history) < 2:
            await message.answer("Это первый вопрос.")
            return

        session = get_session(user_id)

        current_field = history[-1]
        previous_field = history[-2]

        remove_last_question_history(user_id)

        session["query"].pop(current_field, None)
        session["query"].pop(previous_field, None)
        for field in (current_field, previous_field):
            if field in DIMENSION_LABELS:
                session["query"].pop("min_" + field, None)
                session["query"].pop("max_" + field, None)
                if field in ("length_cm", "width_cm"):
                    session["query"].pop("dimension_pair", None)
                    session["query"].pop("corner_size_mode", None)

        set_current_question(user_id, previous_field)

        normalize_dimension_query(session["query"], get_catalog())
        question = get_next_question(session["query"])

        if question:
            await send_question(message, question)

        return

    log_search(user_id, text)

    # ==========================================
    # ЕСЛИ ЖДЕМ ОТВЕТ НА КОНКРЕТНЫЙ ВОПРОС
    # ==========================================

    start_search_progress()
    current_field = get_current_question(user_id)

    # Явная смена категории — новый запрос; обычные ответы не отправляем в LLM.
    new_category = find_alias(text.lower(), CATEGORY_ALIASES)
    if current_field and current_field != "category" and new_category and (
        new_category.lower() != str(session["query"].get("category", "")).lower()
    ):
        clear_session(user_id)
        session = create_session(user_id)
        current_field = None

    offered_buttons = (session.get("current_question_data") or {}).get("buttons") or []
    if (current_field in ("color", "material", "sub_category", "mechanism")
            and text not in offered_buttons and not re.search(r"[^\W\d_]", text)):
        await message.answer("Пожалуйста, ответьте на текущий вопрос словами или выберите вариант.")
        return

    # Повторное нажатие оставшейся кнопки — ответ на последний вопрос.
    if not current_field and not session.get("pending_dimensions"):
        last_question = session.get("keyboard_question") or {}
        if text in (last_question.get("buttons") or []):
            current_field = last_question.get("field")
            session["current_question_data"] = deepcopy(last_question)

    pending = session.get("pending_dimensions")
    if pending:
        issue = pending["issue"]
        candidate = resolve_dimension_clarification(pending["text"], issue, text, pending.get("field"))
        if candidate is None:
            await message.answer(dimension_clarification(issue))
            return
        text = candidate
        current_field = pending.get("field")
        session.pop("pending_dimensions", None)

    if current_field in DIMENSION_LABELS:
        parsed, _, issues = parse_dimension_constraints(text, current_field, infer_sides=True)
        if not parsed and not issues:
            await message.answer("Не удалось распознать размер.")
            question = session.get("current_question_data")
            if question:
                await send_question(message, question)
            return
    elif not current_field or current_field == "category":
        if parsed_override is None:
            session["search_revision"] = session.get("search_revision", 0) + 1
            revision = session["search_revision"]
            parsed = await asyncio.to_thread(parse_query, text)
            if (not search_is_current() or get_session(user_id) is not session
                    or session.get("search_revision", 0) != revision):
                return
        else:
            parsed = deepcopy(parsed_override)
        issues = parsed.pop("dimension_issues", [])
    else:
        parsed, issues = None, []

    if issues:
        session["pending_dimensions"] = {"text": text, "field": current_field, "issue": issues[0]}
        await message.answer(dimension_clarification(issues[0]), reply_markup=ReplyKeyboardRemove())
        return

    if not current_field and not any(
        value not in (None, "", 0, [], {}) for value in parsed.values()
    ):
        await message.answer(
            "Не удалось распознать запрос на подбор мебели. "
            "Укажите, какую мебель ищете, или её характеристики. "
            "Например: «диван», «белая кухня до 80000» или «ширина до 200 см»."
        )
        return

    if current_field == "category" and not parsed.get("category"):
        await message.answer("Не удалось определить категорию мебели. Выберите вариант или уточните запрос.")
        question = session.get("current_question_data")
        if question:
            await send_question(message, question)
        return

    # ======================================================
    # Если бот ждёт ответ на конкретный вопрос
    # НИКОГДА не запускаем parse_query()
    # ======================================================

    if current_field in DIMENSION_LABELS or (current_field == "category" and parsed.get("category")):
        save_retry_context(user_id)
        update_query(user_id, parsed)
        clear_current_question(user_id)

    elif current_field:
        try:
            value = normalize_answer(
                current_field,
                text,
                session["query"].get("category"),
            )
        except (ValueError, TypeError):
            await message.answer(
                "⚠️ Не удалось распознать значение. "
                "Пожалуйста, введите число."
            )
            return

        save_retry_context(user_id)
        session["query"].pop(current_field, None)
        update_query(
            user_id,
            {
                current_field: value
            }
        )

        clear_current_question(user_id)

    # ======================================================
    # Если это первое сообщение пользователя —
    # разбираем его через parser
    # ======================================================



    else:

        # Если пользователь написал новый полноценный запрос
        # (определилась категория) — начинаем поиск заново.
        if parsed.get("category") and not preserve_query:
            clear_session(user_id)
            create_session(user_id)

        save_retry_context(user_id)
        update_query(
            user_id,
            parsed
        )

        print(
            "🟡 QUERY ПОСЛЕ PARSER:",
            get_session(user_id)["query"]
        )

    session = get_session(user_id)

    # Приняты новые условия: прежние карточки больше не относятся к этому поиску.
    session["product_message_ids"] = set()

    query = session["query"]

    # Проверяем после каждого принятого ответа, до обязательных вопросов.
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        restore_retry_context(user_id)
        await message.answer(
            "Каталог временно недоступен. Попробуйте повторить ответ позже.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return
    search_stage("Подбираю товары…")
    normalize_dimension_query(query, catalog)
    filtered_catalog = filter_for_question(catalog, query)
    if filtered_catalog.empty:
        await send_no_results(message)
        return
    if auto_select_subcategory(query, filtered_catalog):
        normalize_dimension_query(query, catalog)

    # ==========================================
    # Следующий вопрос
    # ==========================================


    next_question = get_next_question(query)

    if next_question:
        add_question_history(
            user_id,
            next_question["field"]
        )

        set_current_question(
            user_id,
            next_question["field"]
        )

        await send_question(
            message,
            next_question
        )

        return

    # ==========================================
    # Все вопросы собраны — ищем товары
    # ==========================================



    # сообщение о поиске товаров
    await message.bot.send_chat_action(
        message.chat.id,
        ChatAction.TYPING
    )

    # сообщение о поиске товаров
    loading = await message.answer(
        "🔍 Подбираю подходящие варианты..."
    )

    revision = session.get("search_revision", 0)
    products = await asyncio.to_thread(search, text, deepcopy(query))
    if (not search_is_current() or get_session(user_id) is not session
            or session.get("search_revision", 0) != revision):
        return

    if not products:
        await loading.delete()
        await send_no_results(message)
        return

    set_search_results(
        user_id,
        products
    )

    # сообщение о конец поиска товаров
    await loading.delete()

    await message.answer(
        format_search_summary(query, len(products)),
        parse_mode=None,
    )

    await send_product(
        message,
        products[0],
        index=0,
        total=len(products)
    )

    # await message.answer(
    #     "Выберите действие или продолжайте смотреть товары.",
    #     reply_markup=main_menu
    # )

# ==========================================================
# ОТПРАВКА КАРТОЧКИ ТОВАРА
# ==========================================================
@router.message(~F.text)
async def unsupported_message(message: Message):
    await message.answer("Пожалуйста, напишите запрос текстом — например: диван до 60000 рублей.")


@router.callback_query(F.data == "ignore")
async def acknowledge_counter(callback: CallbackQuery):
    await answer_product_callback(callback)


async def answer_product_callback(callback: CallbackQuery, text=None, *, show_alert=False):
    """Просроченный ответ заменяем сообщением, остальные ошибки не скрываем."""
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except TelegramBadRequest as error:
        if "query is too old and response timeout expired or query id is invalid" not in error.message.lower():
            raise
        if text and isinstance(callback.message, Message):
            await callback.message.answer(text, parse_mode=None)


def remember_product_message(user_id, sent):
    session = get_session(user_id)
    if session is not None and sent is not None:
        session.setdefault("product_message_ids", set()).add(sent.message_id)


async def check_product_message(callback: CallbackQuery):
    """Проверяем карточку в памяти и подтверждаем нажатие до сетевых операций."""
    session = get_session(callback.from_user.id)
    if not session or callback.message.message_id not in session.get("product_message_ids", set()):
        await answer_product_callback(
            callback, "Этот поиск уже завершён. Начните новый поиск или используйте карточки последнего поиска.",
            show_alert=True,
        )
        return False
    await answer_product_callback(callback)
    return True


async def send_current_product(callback: CallbackQuery, index, *, force_card=True):
    products = get_search_results(callback.from_user.id)
    product = find_current_product(products, get_product_id(products[index]) or str(index))
    if product is None:
        await callback.message.answer("Товар больше недоступен. Начните новый поиск.", parse_mode=None)
        return
    set_search_index(callback.from_user.id, index)
    options = {"force_card": True} if force_card else {}
    await send_product(callback.message, product, index=index, total=len(products),
                       user_id=callback.from_user.id, **options)


async def send_results_list(message, user_id, page=0):
    from services.search_results_view import list_page
    session = get_session(user_id)
    products = get_search_results(user_id)
    if not session or not products:
        await message.answer("Список товаров уже недоступен. Начните новый поиск.", parse_mode=None)
        return
    text, keyboard, page = list_page(products, page)
    await send_results_page(message, user_id, text, keyboard, "results_list_message_id")


async def send_results_page(message, user_id, text, keyboard, message_key):
    session = get_session(user_id)
    if session is None:
        return
    products = session.get("search_results")
    from services.product_similar import return_button
    back = return_button(session)
    if back:
        keyboard.inline_keyboard.append([back])
    previous = session.get(message_key)
    if previous and message.message_id == previous:
        try:
            await message.bot.edit_message_text(text=text, chat_id=message.chat.id, message_id=previous,
                                               parse_mode=None, reply_markup=keyboard)
            return
        except TelegramBadRequest as error:
            if "message is not modified" in error.message.lower():
                return
            if not any(reason in error.message.lower() for reason in
                       ("message to edit not found", "message can't be edited")):
                raise
    sent = await message.answer(text, parse_mode=None, reply_markup=keyboard)
    if get_session(user_id) is session and session.get("search_results") is products:
        session[message_key] = sent.message_id
        remember_product_message(user_id, sent)


async def send_models(message, user_id, *, group_index=None, page=0):
    from services.model_groups import models_page, variants_page
    products = get_search_results(user_id)
    if not products:
        await message.answer("Список моделей уже недоступен. Начните новый поиск.", parse_mode=None)
        return
    text, keyboard = models_page(products, page) if group_index is None else variants_page(products, group_index, page)
    await send_results_page(message, user_id, text, keyboard, "models_message_id")


@router.callback_query(F.data.startswith("models:"))
async def models_callback(callback: CallbackQuery):
    from services.model_groups import group_models, PAGE_SIZE
    owner = callback.from_user.id
    session = get_session(owner)
    if not await check_product_message(callback):
        return
    if get_session(owner) is not session or callback.message.message_id not in session.get("product_message_ids", set()):
        await callback.message.answer("Этот поиск уже завершён. Используйте результаты последнего поиска.", parse_mode=None)
        return
    products = get_search_results(owner)
    groups = group_models(products)
    try:
        parts = callback.data.split(":")
        action, index = parts[1], int(parts[2])
        if action == "page" and len(parts) == 3 and 0 <= index < (len(groups) + PAGE_SIZE - 1) // PAGE_SIZE:
            session["search_view"] = "models"
            await send_models(callback.message, owner, page=index)
        elif action == "group" and len(parts) == 4 and 0 <= index < len(groups):
            page = int(parts[3])
            if not 0 <= page < (len(groups[index].indices) + PAGE_SIZE - 1) // PAGE_SIZE:
                raise ValueError("Invalid page")
            session["search_view"] = "models"
            await send_models(callback.message, owner, group_index=index, page=page)
        elif action == "card" and len(parts) == 3 and 0 <= index < len(products):
            session["search_view"] = "models"
            await send_current_product(callback, index, force_card=True)
        else:
            raise ValueError("Invalid model action")
    except (ValueError, TypeError, IndexError):
        await callback.message.answer("Кнопка модели устарела или недоступна. Откройте список моделей заново.", parse_mode=None)


@router.callback_query(F.data.startswith("results:"))
async def results_callback(callback: CallbackQuery):
    session = get_session(callback.from_user.id)
    if not await check_product_message(callback):
        return
    owner = callback.from_user.id
    if get_session(owner) is not session or callback.message.message_id not in session.get("product_message_ids", set()):
        await callback.message.answer("Этот поиск уже завершён. Используйте результаты последнего поиска.", parse_mode=None)
        return
    products = get_search_results(owner)
    try:
        _, action, raw_value = callback.data.split(":")
        value = int(raw_value)
        if action in ("open", "cards") and 0 <= value < len(products):
            if action == "cards":
                session["search_view"] = "cards"
            await send_current_product(callback, value, force_card=True)
        elif action in ("list", "page") and 0 <= value < max(1, (len(products) + 9) // 10):
            session["search_view"] = "list"
            await send_results_list(callback.message, owner, value)
        else:
            await callback.message.answer("Список устарел. Начните новый поиск.", parse_mode=None)
    except (ValueError, TypeError):
        await callback.message.answer("Кнопка списка недоступна. Начните новый поиск.", parse_mode=None)


async def show_name_results(message: Message, text: str):
    user_id = message.from_user.id
    set_search_results(user_id, [])
    if not normalize_name(text):
        await message.answer("Введите название буквами или цифрами.", reply_markup=name_search_menu)
        return
    catalog = get_catalog()
    if catalog is None or catalog.empty or "Название" not in catalog.columns:
        await message.answer(
            "Каталог временно недоступен. Попробуйте позже.",
            reply_markup=name_search_menu,
        )
        return
    products = search_by_name(catalog, text)
    if not products:
        await message.answer(
            f"По названию «{text}» ничего не найдено.\n"
            "Введите другое название или перейдите к подбору по параметрам.",
            reply_markup=name_search_menu,
            parse_mode=None,
        )
        return
    set_search_results(user_id, products)
    await message.answer(
        f"Найдено товаров: {len(products)}.\n"
        "Листайте карточки или введите другое название.",
        reply_markup=name_search_menu,
    )
    await send_product(message, products[0], index=0, total=len(products))


async def show_id_results(message: Message, text: str):
    user_id = message.from_user.id
    set_search_results(user_id, [])
    catalog = get_catalog()
    if catalog is None or catalog.empty or "ID" not in catalog.columns:
        await message.answer(
            "Каталог временно недоступен. Попробуйте позже.",
            reply_markup=id_search_menu,
        )
        return
    result = search_by_ids(catalog, text)
    products = result.products
    if not (products or result.missing or result.ambiguous):
        await message.answer(
            "Введите хотя бы один ID товара, например: MIC00069, MIC00070.",
            reply_markup=id_search_menu,
        )
        return
    lines = [f"Найдено товаров: {len(products)}." if products else "Товары по указанным ID не найдены."]
    if result.missing:
        lines.append("Не найдены ID: " + ", ".join(result.missing))
    if result.ambiguous:
        lines.append("В каталоге несколько товаров с одинаковым ID: " + ", ".join(result.ambiguous)
                     + ". Обратитесь к менеджеру для уточнения.")
    lines.append("Листайте карточки или введите другие ID." if products
                 else "Введите другие ID или выберите поиск по названию.")
    if products:
        set_search_results(user_id, products)
    for part in split_text("\n".join(lines)):
        await message.answer(part, reply_markup=id_search_menu, parse_mode=None)
    if products:
        await send_product(message, products[0], index=0, total=len(products))


def product_whatsapp_url(product):
    phone = re.sub(r"[^0-9]", "", MANAGER_WHATSAPP or "")
    whatsapp_text = (
        "Здравствуйте! Хочу приобрести этот товар.\n\n"
        f"ID товара: {get_product_id(product)}\n"
        f"Название: {get_product_name(product)}\n"
        f"Производитель: {str(product.get('Производитель', 'не указан')).strip()}\n"
        f"Цвет: {str(product.get('Цвет', 'не указан')).strip()}\n"
        f"Размеры: {str(product.get('Размер', 'не указан')).strip()}\n"
        f"Фото: {str(product.get('Фото', 'не указан')).strip()}"
    )
    return f"https://wa.me/{phone}?text={quote(whatsapp_text, safe='')}"


def product_options(product_id, user_id, *, personal, product=None):
    favorite = False
    store = get_favorites_store()
    if personal and store is not None:
        try:
            favorite = store.contains(user_id, product_id)
        except sqlite3.Error:
            logging.getLogger(__name__).exception("Favorites state read failed")
    from services.publication_sheets import PUBLICATION_LINK, publication_links
    has_publication = bool(product and publication_links(product.get(PUBLICATION_LINK)))
    return {"admin": personal and is_admin(user_id), "favorite": favorite, "personal": personal,
            "has_publication": has_publication}


async def send_product(
    target,
    product,
    index=0,
    total=1,
    user_id=None,
    *,
    keyboard=None,
    track_search=True,
    force_card=False,
):


    # бот печатает...
    await typing(target)

    if user_id is None:
        user_id = target.from_user.id

    session = get_session(user_id)
    search_card = track_search and keyboard is None and bool((session or {}).get("search_results"))
    if search_card and session.get("search_view", "cards") == "list" and not force_card:
        await send_results_list(target, user_id, index // 10)
        return
    if search_card and session.get("search_view") == "models" and not force_card:
        await send_models(target, user_id)
        return

    product_id = get_product_id(product)

    if not product_id:
        product_id = str(index)

    text = format_product(
        product, viewer_id=user_id if target.chat.type == "private" else None
    )
    keyboard = keyboard if keyboard is not None else product_keyboard(
        product_id,
        index=index,
        total=total,
        whatsapp_url=product_whatsapp_url(product),
        **product_options(product_id, user_id, personal=target.chat.type == "private", product=product),
    )
    if search_card:
        from services.product_similar import return_button
        back = return_button(session)
        if back:
            keyboard.inline_keyboard.append([back])
        from services.model_groups import group_models, PAGE_SIZE
        groups = group_models(session["search_results"])
        group_index = next((number for number, group in enumerate(groups) if index in group.indices), 0)
        view_buttons = [InlineKeyboardButton(
            text="📋 К списку" if session.get("search_view") == "list" else "📋 Список",
            callback_data=f"results:list:{index // 10}",
        )]
        if any(len(group.indices) > 1 for group in groups):
            view_buttons.append(InlineKeyboardButton(text="🧩 По моделям", callback_data=f"models:page:{group_index // PAGE_SIZE}"))
        keyboard.inline_keyboard.insert(2, view_buttons)
        if session.get("search_view") == "models" and index in groups[group_index].indices:
            indices = groups[group_index].indices
            position = indices.index(index)
            keyboard.inline_keyboard[1] = [
                InlineKeyboardButton(text="⬅️ Предыдущий", callback_data=f"models:card:{indices[(position - 1) % len(indices)]}"),
                InlineKeyboardButton(text=f"{position + 1}/{len(indices)}", callback_data="ignore"),
                InlineKeyboardButton(text="➡️ Следующий", callback_data=f"models:card:{indices[(position + 1) % len(indices)]}"),
            ]
            keyboard.inline_keyboard.insert(3, [InlineKeyboardButton(
                text="↩️ Варианты этой модели", callback_data=f"models:group:{group_index}:{position // PAGE_SIZE}")])

    media_messages = await send_card_media(target, product, text, keyboard)
    if media_messages:
        sent = media_messages[0]
        if len(media_messages) > 1:
            # Telegram не поддерживает inline-кнопки у альбомов.
            # Описание остаётся подписью альбома, здесь только управление.
            sent = await target.answer(
                "\u2063",  # Невидимый символ: Telegram требует непустой текст.
                parse_mode=None, reply_markup=keyboard,
            )
        if track_search:
            remember_product_message(user_id, sent)
        return

    # Без доступных медиа сохраняем текст карточки и все действия.
    sent = await send_card_text(target, text, reply_markup=keyboard)
    if track_search:
        remember_product_message(user_id, sent)


# ==========================================================
# КНОПКА «СЛЕДУЮЩИЙ ВАРИАНТ»
# ==========================================================

@router.callback_query(
    F.data.startswith("product:next:")
)
async def next_product(
    callback: CallbackQuery
):
    if not await check_product_message(callback):
        return

    # бот печатает...
    await typing(callback)


    user_id = callback.from_user.id

    products = get_search_results(
        user_id
    )

    if not products:

        await callback.message.answer(
            "Поиск завершён. Запустите подбор заново.",
            parse_mode=None,
        )

        return

    try:

        current_index = int(
            callback.data.split(":")[-1]
        )

    except ValueError:

        current_index = 0

    next_index = (current_index + 1) % len(products)

    if next_index >= len(products):

        next_index = 0

    await send_current_product(callback, next_index)


# ==========================================================
# КНОПКА «ПОДРОБНЕЕ»
# ==========================================================
@router.callback_query(
    F.data.startswith("product:details:")
)
async def product_details(
    callback: CallbackQuery
):
    if not await check_product_message(callback):
        return
    # бот печатает...
    await typing(callback)

    user_id = callback.from_user.id

    product_id = callback.data.split(":", 2 )[-1]

    products = get_search_results(
        user_id
    )

    product = find_current_product(
        products,
        product_id
    )

    if not product:

        await callback.message.answer(
            "Товар больше недоступен.",
            parse_mode=None,
        )

        return

    text = format_product_details(
        product,
        viewer_id=user_id if getattr(getattr(callback.message, "chat", None), "type", None) == "private" else None,
    )

    # ------------------------------------------------------
    # Получаем все фотографии товара
    # ------------------------------------------------------

    failed_media = await send_detail_media(callback.message, product)
    if failed_media:
        await callback.message.answer(
            "Не удалось показать некоторые фото или видео (№ "
            + ", ".join(map(str, failed_media)) + "). Описание товара показано ниже.",
            parse_mode=None,
        )

    # ------------------------------------------------------
    # Отправляем описание товара
    # ------------------------------------------------------

    await send_card_text(callback.message, text)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❤️ Оформить заказ",
                    url=product_whatsapp_url(product)
                )
            ],
            *product_action_rows(get_product_id(product), **product_options(
                get_product_id(product), user_id, personal=callback.message.chat.type == "private", product=product)),
            [
                InlineKeyboardButton(
                    text="↩️ Вернуться к товарам",
                    callback_data="product:return"
                )
            ]
        ]
    )

    sent = await callback.message.answer(
        "Вернуться к списку товаров?",
        reply_markup=keyboard
    )
    remember_product_message(user_id, sent)

# ==========================================================
# КНОПКА «ХОЧУ ЭТОТ»
# ==========================================================
# Совместимость с callback-кнопками в ранее отправленных карточках.
@router.callback_query(
    F.data.startswith("product:buy:")
)
async def product_buy(
    callback: CallbackQuery
):
    if not await check_product_message(callback):
        return
    # бот печатает...
    await typing(callback)

    user_id = callback.from_user.id

    product_id = callback.data.split(
        ":",
        2
    )[-1]

    products = get_search_results(
        user_id
    )

    product = find_current_product(
        products,
        product_id
    )

    if not product:
        await callback.message.answer(
            "Товар больше недоступен.",
            parse_mode=None,
        )
        return

    whatsapp_url = product_whatsapp_url(product)

    # ------------------------------------------------------
    # Кнопка WhatsApp
    # ------------------------------------------------------

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📱 Написать в WhatsApp",
                    url=whatsapp_url
                )
            ],
            [
                InlineKeyboardButton(
                    text="↩️ Вернуться к товарам",
                    callback_data="product:return"
                )
            ]
        ]
    )

    sent = await send_card_text(
        callback.message,
        format_product(
            product, viewer_id=user_id if callback.message.chat.type == "private" else None
        ) + "\n\nНажмите кнопку ниже — WhatsApp откроется "
        "с уже подготовленным сообщением о выбранном товаре.",
        reply_markup=keyboard,
    )
    remember_product_message(user_id, sent)

@router.callback_query(F.data == "product:new_search")
async def product_new_search(callback: CallbackQuery):

    # Подтверждаем нажатие до остальных запросов к Telegram.
    await answer_product_callback(callback)

    await typing(callback)

    user_id = callback.from_user.id

    from handlers.unified_search import begin_search
    await begin_search(callback.message, user_id=user_id)


# ==========================================================
# ГЛАВНОЕ МЕНЮ
# ==========================================================



# ==========================================================
# ПОИСК ТОВАРА В СОХРАНЕННОЙ ВЫДАЧЕ
# ==========================================================

def find_current_product(products, product_id):
    """Старые кнопки проверяются по стабильному ID, а не позиции в каталоге."""
    previous = find_product(products, product_id)
    if previous is None:
        return None
    stable_id = get_product_id(previous)
    if not stable_id:
        return None
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        return None
    matches = [item for item in catalog.to_dict("records")
               if get_product_id(item) == stable_id]
    # Не выбираем произвольный товар при дублирующихся ID.
    return matches[0] if len(matches) == 1 else None


def find_product(products, product_id):

    for product in products:

        current_id = get_product_id(
            product
        )

        if str(current_id) == str(product_id) or product_callback_id(current_id) == str(product_id):

            return product

    # Если ID не найден,
    # пробуем индекс.
    try:

        index = int(product_id)

        if 0 <= index < len(products):

            return products[index]

    except (ValueError, TypeError):

        pass

    return None


@router.callback_query(F.data == "product:return")
async def return_to_products(callback: CallbackQuery):
    if not await check_product_message(callback):
        return

    # бот печатает...
    await typing(callback)

    user_id = callback.from_user.id

    products = get_search_results(user_id)

    if not products:
        await callback.message.answer(
            "Список товаров уже недоступен.",
            parse_mode=None,
        )
        return

    index = get_search_index(user_id)

    if index >= len(products):
        index = 0

    await send_current_product(callback, index)


@router.callback_query(F.data.startswith("product:prev:"))
async def prev_product(callback: CallbackQuery):
    if not await check_product_message(callback):
        return

    # бот печатает...
    await typing(callback)

    user_id = callback.from_user.id

    products = get_search_results(user_id)

    if not products:
        await callback.message.answer(
            "Поиск завершён.",
            parse_mode=None,
        )
        return

    try:
        current_index = int(callback.data.split(":")[-1])
    except ValueError:
        current_index = 0

    prev_index = (current_index - 1) % len(products)

    if prev_index < 0:
        prev_index = len(products) - 1

    # ВАЖНО: сохраняем текущий индекс
    await send_current_product(callback, prev_index)
