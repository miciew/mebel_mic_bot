"""Подсказки пустого поиска применяются только явным нажатием свежей кнопки."""
import asyncio
from copy import deepcopy
import secrets

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from services.catalog import get_catalog
from services.conversation import get_session
from services.search_explanation import explain_empty_search, relaxed_query

router = Router(name="search_explanation")


async def offer_empty_search(message, owner):
    session = get_session(owner)
    if not session:
        return
    query, revision = deepcopy(session["query"]), session.get("search_revision", 0)
    explanation = await asyncio.to_thread(explain_empty_search, get_catalog(), query)
    if get_session(owner) is not session or session["query"] != query or session.get("search_revision", 0) != revision:
        return
    token = secrets.token_hex(6)
    session["no_results_help"] = dict(explanation, token=token, query=query, revision=revision)
    rows = [[InlineKeyboardButton(text=option["label"], callback_data=f"nx:{token}:{index}")]
            for index, option in enumerate(explanation["options"])]
    await message.answer(explanation["text"], parse_mode=None,
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)


@router.callback_query(F.data.startswith("nx:"))
async def relax_search(callback: CallbackQuery, photo_search=None):
    owner, message = callback.from_user.id, callback.message
    if not message or message.chat.type != "private" or message.chat.id != owner:
        await callback.answer("Откройте поиск в личном чате", show_alert=True)
        return
    session = get_session(owner)
    state = (session or {}).get("no_results_help")
    try:
        _, token, index = callback.data.split(":")
        if (not state or token != state["token"] or state["query"] != session["query"]
                or state["revision"] != session.get("search_revision", 0)):
            raise ValueError("Условия поиска изменились. Выполните поиск заново.")
        index = int(index)
        if not 0 <= index < len(state["options"]):
            raise ValueError("Вариант поиска устарел")
        groups = state["options"][index]["groups"]
        catalog = get_catalog()
        if catalog is None or catalog.empty:
            raise ValueError("Каталог временно недоступен. Условия поиска сохранены.")
        current = await asyncio.to_thread(explain_empty_search, catalog, deepcopy(session["query"]))
        if (get_session(owner) is not session or session["query"] != state["query"]
                or session.get("search_revision", 0) != state["revision"]):
            raise ValueError("Условия поиска изменились. Выполните поиск заново.")
        if not any(option["groups"] == groups for option in current["options"]):
            raise ValueError("Ассортимент изменился. Выполните поиск заново.")
        query = relaxed_query(session["query"], groups)
    except (ValueError, TypeError) as error:
        await callback.answer(str(error), show_alert=True)
        return
    await callback.answer()
    if (get_session(owner) is not session or session["query"] != state["query"]
            or session.get("search_revision", 0) != state["revision"]):
        await message.answer("Условия поиска изменились. Используйте кнопки текущего поиска.", parse_mode=None)
        return
    from handlers.search_refinement import apply_refinement
    await apply_refinement(message, owner, query, photo_search)
