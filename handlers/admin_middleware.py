"""Права и единственный административный workflow до любых клиентских роутеров."""
import logging
import sqlite3

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from config import is_admin, ITEM_MENU_SEARCH, ITEM_MENU_PHOTO_SEARCH
from keyboards.admin_menu import ADMIN_TITLE, DELIVERY, EXIT_ADMIN, SECTIONS, admin_menu
from keyboards.main_menu import ADMIN, CHECK_CATALOG, DIAGNOSTICS, REFINE_SEARCH, LEGACY_REFINE_SEARCH, REFINE_SEARCH_ALIASES
from services.admin_access import allowed
from services.crm.drafts import DraftError, WorkflowBusy
from services.conversation import clear_session
from services.search_return import capture_search
from keyboards.dynamic import RESTART_SEARCH
from .admin_search import search_presentation
from . import admin_mode

logger = logging.getLogger(__name__)
ENTRY_COMMANDS = {"/add_product": "add_product", "/edit_product": "edit_product",
                  "/add_media": "add_media", "/main_photo": "main_photo"}
ADMIN_COMMANDS = frozenset((*ENTRY_COMMANDS, "/admin", "/exit_admin", "/check_catalog", "/diagnostics", "/status",
                            "/publish", "/publish_id", "/publish_preview", "/publish_resolve", "/republish", "/publication_links",
                            "/clear_cache", "/reindex_photos", "/photo_index_status"))
ADMIN_PREFIXES = ("am:", "ap:", "adm:", "add:", "edt:", "med:", "gal:", "chk:", "diag:", "repub:", "pl:", "cu:", "cd:", "oc:", "od:", "sr:")
CONTINUATIONS = {"add:": "add_product", "edt:": "edit_product", "med:": "add_media", "gal:": "gallery"}
RESERVED_CLIENT = frozenset(("🔎 Поиск мебели", "🔎 Подобрать мебель", "📚 Каталог", "⭐ Избранное",
    "💳 Условия рассрочки", "📱 Менеджер", "📷 Поиск по фото", "🔄 Новый поиск", REFINE_SEARCH, LEGACY_REFINE_SEARCH,
    "🔎 Поиск по названию", "🔢 Поиск по ID", "📋 Показать варианты", "🔔 Уведомления избранного",
    "🔗 Поделиться подборкой", "📁 Мои подборки", "Очистить избранное", *REFINE_SEARCH_ALIASES))
SEARCH_ENTRIES = frozenset((ITEM_MENU_SEARCH, "🔎 Подобрать мебель", ITEM_MENU_PHOTO_SEARCH,
                            "🔎 Поиск по названию", "🔢 Поиск по ID", "🔄 Новый поиск", RESTART_SEARCH))
SEARCH_INPUTS = SEARCH_ENTRIES | {*REFINE_SEARCH_ALIASES, "📋 Показать варианты"}


def command(message):
    text = (message.text or message.caption or "").split(maxsplit=1)
    return text[0].split("@", 1)[0].lower() if text and text[0].startswith("/") else ""


def entry(event):
    if isinstance(event, Message):
        return ENTRY_COMMANDS.get(command(event))
    data = event.data or ""
    if data.startswith("adm:"):
        action = data.split(":")[1]
        return {"edit": "edit_product", "price": "edit_product", "wholesale": "edit_product",
                "media": "add_media", "main": "main_photo", "gallery": "gallery"}.get(action)
    if data.startswith("chk:"):
        parts = data.split(":")
        if len(parts) > 2:
            return {"edit": "edit_product", "media": "add_media"}.get(parts[2])
    return None


def explicit_admin(event):
    if isinstance(event, CallbackQuery):
        return (event.data or "").startswith(ADMIN_PREFIXES)
    return command(event) in ADMIN_COMMANDS or event.text in (
        {ADMIN, EXIT_ADMIN, CHECK_CATALOG, DIAGNOSTICS} | (SECTIONS - {DELIVERY}))


def repeat_entry(message, workflow, requested):
    if not isinstance(message, Message) or workflow.kind != requested:
        return False
    args = (message.text or message.caption or "").split(maxsplit=1)
    return len(args) == 1 or (requested != "add_product"
        and args[1].strip().casefold() == str(workflow.draft.get("identifier", "")).casefold())


class AdminWorkflowMiddleware(BaseMiddleware):
    def __init__(self, service, publication_store=None):
        self.service = service
        self.publication_store = publication_store

    @staticmethod
    async def deny(event, text):
        if isinstance(event, CallbackQuery):
            await event.answer(text[:180], show_alert=True)
        else:
            await event.answer(text, parse_mode=None)

    async def search(self, handler, event, data, owner, message):
        def prepare():
            selected = self.service.store.input(owner, message.chat.id)
            if not selected or selected["action"] != "product_search":
                self.service.store.view(owner, message.chat.id, "product_search", input_mode=True)
                clear_session(owner)

        if data.get("voice_expected"):
            # Голос мог ждать owner-lock. Сначала VoiceDispatchGuard повторно
            # проверит контекст; устаревшая команда не должна менять даже ввод.
            data = dict(data, prepare_admin_search=prepare)
        else:
            prepare()
        scope = search_presentation.set((owner, message.chat.id))
        try:
            return await handler(event, data)
        finally:
            search_presentation.reset(scope)

    async def __call__(self, handler, event, data):
        if not isinstance(event, (Message, CallbackQuery)):
            return await handler(event, data)
        message = event.message if isinstance(event, CallbackQuery) else event
        user = event.from_user
        administrative = explicit_admin(event)
        if not user or not isinstance(message, Message) or message.chat.type != "private" or message.chat.id != user.id:
            if administrative:
                return await self.deny(event, "Доступно только администратору в личном чате")
            return await handler(event, data)
        owner = user.id
        known = self.service.store.known(owner)
        if not is_admin(owner):
            if administrative or known and (self.service.store.session(owner, owner)["mode"] == "admin"
                                             or self.service.store.active(owner, owner)):
                return await self.deny(event, "Доступ администратора недоступен. Обратитесь к администратору салона.")
            return await handler(event, data)
        lock = self.service.lock(owner)
        # Обычные сообщения/элементы альбома ждут своей очереди, чтобы не терять
        # файлы. Параллельные команды начала и callback-кнопки нужно повторить.
        if lock.locked() and (isinstance(event, CallbackQuery) or administrative):
            return await self.deny(event, "Предыдущее действие ещё выполняется. Дождитесь завершения.")
        try:
            async with lock:
                with self.service.store.owner_lock(owner):
                    # Повторяем проверку после ожиданий и перед передачей обработчику.
                    if not allowed(owner, message):
                        return await self.deny(event, "Доступно только администратору в личном чате")
                    return await self.dispatch(handler, event, data, owner, message, administrative)
        except (sqlite3.Error, WorkflowBusy) as error:
            logger.warning("Административная операция недоступна (%s)", type(error).__name__)
            await self.deny(event, "Не удалось открыть операцию. Черновики сохранены; повторите позже.")
        except DraftError as error:
            await self.deny(event, str(error))

    async def dispatch(self, handler, event, data, owner, message, administrative):
        active = self.service.active(owner, message.chat.id)
        in_admin = self.service.store.session(owner, message.chat.id)["mode"] == "admin"
        if not in_admin and not administrative and not active:
            return await handler(event, data)
        text = event.text if isinstance(event, Message) else ""
        cmd = command(event) if isinstance(event, Message) else ""
        callback_data = (event.data or "") if isinstance(event, CallbackQuery) else ""
        if not active and callback_data.startswith("adm:") and entry(event):
            data["search_return_context"] = capture_search(owner, callback_data.split(":", 2)[-1],
                message_id=message.message_id, mode="admin" if in_admin else "client")
        # Старое подтверждение выхода не должно снова вводить пользователя в админку.
        if callback_data.startswith("ap:"):
            return await handler(event, data)
        if (data.get("voice_expected") and data.get("voice_customer_command") is not None and not in_admin):
            return await self.deny(event, "Сначала откройте админку и повторите голосовую команду.")
        if not in_admin:
            self.service.store.set_mode(owner, message.chat.id, "admin")
            clear_session(owner)
            if text != ADMIN and cmd != "/admin":
                await message.answer(ADMIN_TITLE, reply_markup=admin_menu)
        management = (text in (ADMIN, EXIT_ADMIN, "🏠 Главное меню") or cmd in ("/admin", "/exit_admin", "/start")
                      or callback_data in ("am:home", "am:exit"))
        if callback_data == "product:menu":
            await event.answer()
            return await admin_mode.home(message, owner, self.service)
        if management:
            return await handler(event, data)
        if (data.get("voice_expected") and data.get("voice_customer_command") is not None
                and not data.get("voice_pending")):
            if active:
                return await admin_mode.pending(message, owner, self.service)
            return await handler(event, data)
        if active and callback_data.startswith(("cu:", "cd:", "oc:", "od:")):
            continuation = (len(active) == 1 and (
                callback_data.startswith("cd:") and active[0].kind in ("create_customer", "edit_customer")
                or callback_data.startswith("od:") and active[0].kind == "create_order"))
            if not continuation:
                await event.answer("У вас уже есть незавершённая операция")
                return await admin_mode.pending(message, owner, self.service)
        requested = entry(event)
        if active and requested and not (len(active) == 1 and repeat_entry(event, active[0], requested)):
            if isinstance(event, CallbackQuery):
                await event.answer("У вас уже есть незавершённая операция")
            return await admin_mode.pending(message, owner, self.service)
        if requested and not active:
            self.service.store.clear_input(owner, message.chat.id)
        selected_input = self.service.store.input(owner, message.chat.id)
        searching = bool(selected_input and selected_input["action"] == "product_search")
        search_entry = text in SEARCH_ENTRIES or callback_data == "product:new_search" or data.get("voice_new_search")
        search_callback = callback_data.startswith(("product:", "results:", "models:", "similar:", "pl:", "rf:", "nx:", "mc:")) or callback_data == "ignore"
        if active and (search_entry or search_callback or callback_data.startswith("sr:")):
            if isinstance(event, CallbackQuery):
                await event.answer("У вас уже есть незавершённая операция")
            return await admin_mode.pending(message, owner, self.service)
        search_input = (isinstance(event, Message) and not administrative and not cmd and text not in SECTIONS
                        and text not in RESERVED_CLIENT - SEARCH_INPUTS)
        if not active and (search_entry or searching and (search_callback or search_input)):
            return await self.search(handler, event, data, owner, message)
        # При открытии другого административного раздела старый поиск больше
        # не перехватывает ввод клиента/заказа или сообщения из главного меню.
        if searching and (administrative or text in SECTIONS):
            self.service.store.clear_input(owner, message.chat.id)
            clear_session(owner)
        readonly = (text in (CHECK_CATALOG, DIAGNOSTICS) or cmd in ("/check_catalog", "/diagnostics", "/status")
                    or callback_data.startswith(("chk:", "diag:")))
        if readonly:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            if active and callback_data.startswith(("repub:", "pl:")):
                await event.answer("Сначала завершите текущую операцию")
                return await admin_mode.pending(message, owner, self.service)
            continuation = next((kind for prefix, kind in CONTINUATIONS.items() if callback_data.startswith(prefix)), None)
            if active and continuation:
                expected = "add_media" if active[0].kind == "main_photo" else active[0].kind
                if len(active) != 1 or continuation != expected:
                    await event.answer("У вас уже есть незавершённая операция")
                    return await admin_mode.pending(message, owner, self.service)
            if callback_data.startswith(ADMIN_PREFIXES):
                return await handler(event, data)
            return await self.deny(event, "Вы в административном режиме. Используйте меню админки или выйдите из неё.")
        if active:
            customer_input = len(active) == 1 and active[0].kind in ("create_customer", "edit_customer", "create_order")
            if (len(active) != 1 or not (active[0].legacy or customer_input) or text in RESERVED_CLIENT or text in SECTIONS
                    or cmd and cmd not in (("/cancel", "/done") if customer_input else (*ENTRY_COMMANDS, "/cancel", "/done"))):
                return await admin_mode.pending(message, owner, self.service)
            return await handler(event, data)
        if (isinstance(event, Message) and self.publication_store is not None
                and self.publication_store.publication_link_edit(owner)):
            return await handler(event, data)
        if text in SECTIONS or cmd in ADMIN_COMMANDS:
            return await handler(event, data)
        selected_input = self.service.store.input(owner, message.chat.id)
        if selected_input and selected_input["action"] in ("customer_search", "order_search") and not cmd and text not in RESERVED_CLIENT:
            return await handler(event, data)
        await message.answer("Выберите действие в административном меню.", reply_markup=admin_menu)
