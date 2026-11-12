"""Похожие товары из карточки, без изменения каталога и без AI-запросов."""
from copy import deepcopy
import secrets
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from services.catalog import get_catalog
from services.conversation import create_session, get_session, clear_session, set_search_results, set_search_index
from services.formatter import get_product_id, get_product_name
from services.product_lookup import product_from_callback
from services.product_similar import similar_query, similar_results
from services.search_return import capture_search, return_products
from keyboards.dynamic import product_callback_id

router = Router(name="product_similar")
logger = logging.getLogger(__name__)


def current_source(identifier):
    product = product_from_callback(get_catalog(), product_callback_id(identifier))
    if product is None:
        raise ValueError("Исходный товар недоступен или его ID повторяется")
    return product


async def offer_similar(callback):
    owner, message = callback.from_user.id, callback.message
    source = product_from_callback(get_catalog(), callback.data.split(":", 2)[2])
    if source is None:
        raise ValueError("Товар недоступен или его ID повторяется")
    session = create_session(owner)
    identifier = get_product_id(source)
    origin = capture_search(owner, identifier, message_id=message.message_id)
    original_query = deepcopy(session["query"]) if origin else {}
    if origin is None:
        origin = {"query": {"ids": [identifier]}, "identifiers": [identifier], "selected": identifier,
                  "index": 0, "search_mode": "unified", "search_view": "cards"}
    token = secrets.token_hex(8)
    state = {"token": token, "source": identifier, "origin": origin, "query": original_query,
             "revision": session.get("search_revision", 0), "stage": "menu"}
    session["similar_menu"] = state
    lines = [f"Похожие товары для «{get_product_name(source)[:200]}»", "Выберите способ подбора:"]
    rows = []
    for mode, label in (("visual", "📷 Похожие внешне"), ("sizes", "📐 Близкие по размерам (±15 см)"),
                        ("cheaper", "💰 Дешевле")):
        try:
            similar_query(source, original_query, mode)
        except ValueError as error:
            lines.append(f"{label}: {error}.")
        else:
            rows.append([InlineKeyboardButton(text=label, callback_data=f"similar:{mode}:{token}")])
    await message.answer("\n".join(lines), parse_mode=None,
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)


async def restore_origin(callback, session, state):
    from handlers.dialog import send_product
    products, index = return_products(state["origin"], get_catalog())
    revision = session.get("search_revision", 0)
    clear_session(callback.from_user.id)
    session = create_session(callback.from_user.id)
    session["query"] = deepcopy(state["origin"]["query"])
    session["search_view"] = state["origin"].get("search_view", "cards")
    session["search_mode"] = state["origin"].get("search_mode", "unified")
    if state["origin"].get("photo_file_id"):
        session["photo_file_id"] = state["origin"]["photo_file_id"]
    else:
        session.pop("photo_file_id", None)
    session["search_revision"] = revision + 1
    if state["origin"].get("similar_return"):
        session["similar_return"] = deepcopy(state["origin"]["similar_return"])
    set_search_results(callback.from_user.id, products)
    set_search_index(callback.from_user.id, index)
    if get_product_id(products[index]) != state["origin"]["selected"]:
        await callback.message.answer("Исходный товар больше недоступен. Возвращаю прежние результаты поиска.")
    await send_product(callback.message, products[index], index, len(products), user_id=callback.from_user.id,
                       force_card=True)


@router.callback_query(F.data.startswith("similar:"))
async def similar_callback(callback: CallbackQuery, photo_search=None):
    from handlers.dialog import answer_product_callback
    owner, message = callback.from_user.id, callback.message
    if not message or message.chat.type != "private" or message.chat.id != owner:
        await answer_product_callback(callback, "Откройте товар в личном чате с ботом", show_alert=True)
        return
    session = get_session(owner)
    parts = callback.data.split(":", 2)
    if len(parts) != 3:
        await answer_product_callback(callback, "Кнопка недоступна", show_alert=True)
        return
    action, token = parts[1:]
    state = (session or {}).get("similar_return" if action == "back" else "similar_menu")
    if action != "open" and (not state or state["token"] != token or (
        action == "back" and session["query"].get("similar_token") != token) or (
        action != "back" and (state.get("stage") != "menu" or state["revision"] != session.get("search_revision", 0)))):
        await answer_product_callback(callback, "Этот подбор устарел. Откройте похожие товары заново.", show_alert=True)
        return
    await answer_product_callback(callback)
    try:
        if action == "open":
            await offer_similar(callback)
            return
        if get_session(owner) is not session:
            return
        if action == "back":
            if session.get("similar_return") is state and session["query"].get("similar_token") == token:
                await restore_origin(callback, session, state)
            return
        if action not in ("sizes", "visual", "cheaper"):
            raise ValueError("Неизвестный режим похожих товаров")
        if (session.get("similar_menu") is not state or state["revision"] != session.get("search_revision", 0)
                or state["stage"] != "menu"):
            return
        source = current_source(state["source"])
        query = similar_query(source, state["query"], action)
        query["similar_token"] = token
        state["stage"] = "working"
        from services.waiting import start_search_progress, search_stage
        start_search_progress()
        search_stage("Подбираю товары…", slow_text="Сравниваю товары с исходной фотографией…" if action == "visual" else None)
        result = await similar_results(get_catalog(), query, photo_search)
        if (get_session(owner) is not session or session.get("similar_menu") is not state
                or session.get("search_revision", 0) != state["revision"]):
            return
        current_source(state["source"])
        session["query"] = query
        session["search_revision"] += 1
        session["search_mode"] = "unified"
        state["stage"] = "complete"
        session["similar_return"] = {"token": token, "origin": deepcopy(state["origin"])}
        from handlers.unified_search import present_results
        await present_results(message, result, user_id=owner)
    except Exception as error:
        logger.warning("Подбор похожих товаров: %s", type(error).__name__)
        from services.photo_search import PhotoSearchUnavailable
        if state and state.get("stage") == "working":
            state["stage"] = "menu"
        if isinstance(error, (ValueError, PhotoSearchUnavailable)):
            text = str(error)
        else:
            text = "Не удалось подобрать похожие товары. Попробуйте позже."
        await message.answer(text, parse_mode=None)
