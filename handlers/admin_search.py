"""Представление общего поиска внутри административного режима."""
from contextvars import ContextVar

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from config import ITEM_MENU_CATALOG, ITEM_MENU_SEARCH
from keyboards.admin_menu import admin_menu
from keyboards.main_menu import ADMIN, FAVORITES

# Область ограничена конкретной обработкой, пользователем и чатом. Фоновые
# уведомления и параллельные клиентские запросы не получают административный UI.
search_presentation = ContextVar("admin_search_presentation", default=None)


def search_markup(markup):
    if isinstance(markup, ReplyKeyboardMarkup):
        labels = {button.text for row in markup.keyboard for button in row}
        if ITEM_MENU_SEARCH in labels and ITEM_MENU_CATALOG in labels:
            return admin_menu
        rows = []
        for row in markup.keyboard:
            buttons = [KeyboardButton(text=ADMIN) if button.text == "🏠 Главное меню" else button
                       for button in row if button.text != FAVORITES]
            if buttons:
                rows.append(buttons)
        if not any(button.text == ADMIN for row in rows for button in row):
            rows.append([KeyboardButton(text=ADMIN)])
        return markup.model_copy(update={"keyboard": rows})
    if isinstance(markup, InlineKeyboardMarkup):
        rows = []
        for row in markup.inline_keyboard:
            buttons = []
            for button in row:
                callback = button.callback_data or ""
                if callback.startswith("fav:"):
                    continue
                if callback == "product:menu":
                    button = button.model_copy(update={"text": "◀️ Админка", "callback_data": "am:home"})
                buttons.append(button)
            if buttons:
                rows.append(buttons)
        return markup.model_copy(update={"inline_keyboard": rows})
    return markup


class AdminSearchPresentation(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        scope = search_presentation.get()
        if scope and getattr(method, "chat_id", None) == scope[1]:
            markup = getattr(method, "reply_markup", None)
            if markup is not None:
                method = method.model_copy(update={"reply_markup": search_markup(markup)})
        return await make_request(bot, method)
