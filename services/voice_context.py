"""Текущий раздел определяется показанным меню, независимо от сохранённого поиска."""
from collections import OrderedDict, deque
from contextvars import ContextVar
from dataclasses import dataclass, field

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

from config import ITEM_MENU_CATALOG, ITEM_MENU_SEARCH
from keyboards.admin_menu import EXIT_ADMIN
from keyboards.main_menu import MY_COLLECTIONS, SHOW_RESULTS

interaction = ContextVar("voice_interaction", default=None)


@dataclass
class Screen:
    name: str = "home"
    revision: int = 0
    seen_voice: deque = field(default_factory=lambda: deque(maxlen=64))


class VoiceContexts:
    def __init__(self, limit=10000):
        self.items = OrderedDict()
        self.limit = limit

    def get(self, key):
        if key not in self.items:
            self.items[key] = Screen()
        self.items.move_to_end(key)
        while len(self.items) > self.limit:
            self.items.popitem(last=False)
        return self.items[key]

    def begin(self, key):
        state = self.get(key)
        state.revision += 1
        return state


class ScreenObserver(BaseRequestMiddleware):
    def __init__(self, contexts):
        self.contexts = contexts

    async def __call__(self, make_request, bot, method):
        result = await make_request(bot, method)
        scope = interaction.get()
        if not scope or getattr(method, "chat_id", None) != scope[0][1]:
            return result
        key, state, revision, requested = scope
        if self.contexts.items.get(key) is not state or state.revision != revision:
            return result
        markup = getattr(method, "reply_markup", None)
        screen = None
        if isinstance(markup, ReplyKeyboardMarkup):
            labels = {button.text for row in markup.keyboard for button in row}
            if EXIT_ADMIN in labels:
                screen = "admin"
            elif SHOW_RESULTS in labels:
                screen = "search"
            elif MY_COLLECTIONS in labels:
                screen = "favorites"
            elif ITEM_MENU_SEARCH in labels and ITEM_MENU_CATALOG in labels:
                screen = "home"
        elif isinstance(markup, InlineKeyboardMarkup):
            callbacks = [button.callback_data or "" for row in markup.inline_keyboard for button in row]
            if any(value.startswith("bc:") for value in callbacks):
                screen = "catalog"
            elif any(value.startswith("rf:") for value in callbacks):
                screen = "search"
            elif any(value.startswith("sh:") for value in callbacks):
                screen = "collections"
            elif any(value.startswith("fav:page:") for value in callbacks):
                screen = "favorites"
            elif any(value.startswith(("product:next:", "product:prev:")) for value in callbacks):
                screen = "search"
        # Ссылки на WhatsApp не меняют reply-клавиатуру, но являются отдельным разделом.
        if screen is None and requested and getattr(method, "__api_method__", "").startswith("send"):
            screen = requested
        if screen:
            state.name = screen
        return result
