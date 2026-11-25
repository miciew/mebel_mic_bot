"""Избранное клиента: устойчивые кнопки и актуальный каталог без поисковой сессии."""
import asyncio
import logging
import secrets
import sqlite3
import time

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.dynamic import product_action_rows, product_callback_id, product_keyboard
from keyboards.main_menu import CLEAR_FAVORITES, FAVORITES, favorites_menu_for
from services.catalog import get_catalog
from services.favorites import get_favorites_store
from services.formatter import format_product_details, get_product_id
from services.product_detail_media import send_detail_media
from services.product_lookup import product_from_callback
from services.text_delivery import send_card_text

router = Router(name="favorites")
logger = logging.getLogger(__name__)
UNAVAILABLE = "Избранное временно недоступно. Попробуйте позже."
_clear_confirmations = {}


def saved_identifier(store, owner, token):
    matches = [identifier for identifier in store.identifiers(owner) if product_callback_id(identifier) == token]
    return matches[0] if len(matches) == 1 else None


async def current_favorites_menu(owner):
    store = get_favorites_store()
    try:
        has_favorites = store is not None and bool(await asyncio.to_thread(store.identifiers, owner))
    except sqlite3.Error:
        logger.exception("Favorites menu read failed")
        has_favorites = False
    return favorites_menu_for(owner, has_favorites=has_favorites)


def unavailable_keyboard(identifier, index, total):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Убрать из избранного", callback_data=f"fav:remove:{product_callback_id(identifier)}")],
        [InlineKeyboardButton(text="⬅️ Предыдущий", callback_data=f"fav:page:{(index - 1) % total}"),
         InlineKeyboardButton(text=f"{index + 1}/{total}", callback_data="ignore"),
         InlineKeyboardButton(text="➡️ Следующий", callback_data=f"fav:page:{(index + 1) % total}")],
    ])


async def show_favorites(message, owner, index=0):
    from handlers.dialog import product_options, product_whatsapp_url, send_product

    keyboard = favorites_menu_for(owner)
    store = get_favorites_store()
    if store is None:
        await message.answer(UNAVAILABLE, reply_markup=keyboard)
        return
    try:
        identifiers = store.identifiers(owner)
    except sqlite3.Error:
        logger.exception("Favorites read failed")
        await message.answer(UNAVAILABLE, reply_markup=keyboard)
        return
    keyboard = favorites_menu_for(owner, has_favorites=bool(identifiers))
    if not identifiers:
        await message.answer("В избранном пока пусто. Нажмите «В избранное» под понравившимся товаром.",
                             reply_markup=keyboard)
        return
    index = max(0, min(index, len(identifiers) - 1))
    identifier = identifiers[index]
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        await message.answer("Каталог временно недоступен. Ваше избранное сохранено; попробуйте позже.",
                             reply_markup=keyboard)
        return
    product = product_from_callback(catalog, product_callback_id(identifier))
    await message.answer(f"⭐ Избранное: {index + 1}/{len(identifiers)}", parse_mode=None,
                         reply_markup=keyboard)
    if product is None:
        await message.answer(f"Избранное: {index + 1}/{len(identifiers)}\nТовар ID {identifier} сейчас недоступен.\n"
                             "Он останется в списке, пока вы сами его не уберёте.", parse_mode=None,
                             reply_markup=unavailable_keyboard(identifier, index, len(identifiers)))
        return
    options = product_options(get_product_id(product), owner, personal=True, product=product)
    options["favorite"] = True
    markup = product_keyboard(get_product_id(product), index, len(identifiers),
                              whatsapp_url=product_whatsapp_url(product), view="favorites", **options)
    await send_product(message, product, index, len(identifiers), user_id=owner,
                       keyboard=markup, track_search=False)


@router.message(Command("favorites"))
@router.message(F.text == FAVORITES)
async def favorites_menu(message: Message):
    if not message.from_user or message.chat.type != "private" or message.chat.id != message.from_user.id:
        await message.answer("Избранное доступно в личном чате с ботом.")
        return
    await show_favorites(message, message.from_user.id)


@router.message(F.text == CLEAR_FAVORITES)
async def request_clear_favorites(message: Message):
    if not message.from_user or message.chat.type != "private" or message.chat.id != message.from_user.id:
        await message.answer("Избранное доступно в личном чате с ботом.")
        return
    owner = message.from_user.id
    now = time.monotonic()
    for user_id, (_, expires) in list(_clear_confirmations.items()):
        if user_id == owner or expires <= now:
            _clear_confirmations.pop(user_id, None)
    store = get_favorites_store()
    try:
        if store is None:
            await message.answer(UNAVAILABLE, reply_markup=favorites_menu_for(owner))
            return
        identifiers = await asyncio.to_thread(store.identifiers, owner)
    except sqlite3.Error:
        logger.exception("Favorites read failed")
        await message.answer(UNAVAILABLE, reply_markup=favorites_menu_for(owner))
        return
    if not identifiers:
        await message.answer("Избранное уже пусто.", reply_markup=favorites_menu_for(owner))
        return
    token = secrets.token_hex(8)
    await message.answer("Вы уверены?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да", callback_data=f"fav:clear:yes:{token}"),
        InlineKeyboardButton(text="Нет", callback_data=f"fav:clear:no:{token}"),
    ]]))
    _clear_confirmations[owner] = (token, time.monotonic() + 300)


@router.callback_query(F.data.startswith("fav:clear:"))
async def clear_favorites_action(callback: CallbackQuery, favorite_notifier=None):
    from handlers.dialog import answer_product_callback

    owner, message = callback.from_user.id, callback.message
    if not isinstance(message, Message) or message.chat.type != "private" or message.chat.id != owner:
        await answer_product_callback(callback, "Избранное доступно только в личном чате", show_alert=True)
        return
    parts = callback.data.split(":")
    request = _clear_confirmations.get(owner)
    if (len(parts) != 4 or parts[2] not in ("yes", "no") or request is None
            or request[0] != parts[3] or request[1] <= time.monotonic()):
        await answer_product_callback(callback, "Подтверждение устарело. Нажмите «Очистить избранное» заново.", show_alert=True)
        return
    # Подтверждение одноразовое: старое «Да» не удалит товары, добавленные позднее.
    _clear_confirmations.pop(owner, None)
    await answer_product_callback(callback)
    try:
        await message.edit_reply_markup(reply_markup=None)
    except Exception as error:
        logger.warning("Favorites confirmation refresh failed: %s", type(error).__name__)
    if parts[2] == "no":
        await message.answer("Очистка избранного отменена.", reply_markup=await current_favorites_menu(owner))
        return
    store = get_favorites_store()
    if store is None:
        await message.answer(UNAVAILABLE, reply_markup=favorites_menu_for(owner))
        return
    try:
        if favorite_notifier is None:
            await asyncio.to_thread(store.clear, owner)
        else:
            await favorite_notifier.clear_favorites(owner)
    except sqlite3.Error:
        logger.exception("Favorites clear failed")
        await message.answer(UNAVAILABLE, reply_markup=favorites_menu_for(owner))
        return
    await message.answer("Избранное очищено.", reply_markup=favorites_menu_for(owner))


@router.callback_query(F.data.startswith("fav:"))
async def favorites_action(callback: CallbackQuery, favorite_notifier=None):
    from handlers.dialog import answer_product_callback, product_options, product_whatsapp_url

    owner = callback.from_user.id
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != "private" or message.chat.id != owner:
        await answer_product_callback(callback, "Избранное доступно только в личном чате", show_alert=True)
        return
    store = get_favorites_store()
    if store is None:
        await answer_product_callback(callback, UNAVAILABLE, show_alert=True)
        return
    parts = callback.data.split(":", 2)
    action = parts[1]
    token = parts[2] if len(parts) == 3 else ""
    if action in ("list", "page"):
        try:
            index = int(token) if action == "page" else 0
        except ValueError:
            await answer_product_callback(callback, "Откройте избранное заново", show_alert=True)
            return
        await answer_product_callback(callback)
        await show_favorites(message, owner, index)
        return
    if action not in ("add", "remove", "details"):
        await answer_product_callback(callback, "Неизвестное действие", show_alert=True)
        return
    try:
        if action == "add":
            product = product_from_callback(get_catalog(), token)
            if product is None:
                await answer_product_callback(callback, "Товар недоступен или его ID неоднозначен", show_alert=True)
                return
            if favorite_notifier is None:
                store.add(owner, get_product_id(product))
            else:
                await favorite_notifier.add_favorite(owner, get_product_id(product))
        else:
            identifier = saved_identifier(store, owner, token)
            if identifier is None:
                await answer_product_callback(callback, "Товар уже убран из избранного", show_alert=True)
                return
            if action == "remove":
                if favorite_notifier is None:
                    store.remove(owner, identifier)
                else:
                    await favorite_notifier.remove_favorite(owner, identifier)
            else:
                product = product_from_callback(get_catalog(), product_callback_id(identifier))
                if product is None:
                    await answer_product_callback(callback, "Товар сейчас недоступен. Он сохранён в избранном.", show_alert=True)
                    return
    except sqlite3.Error:
        logger.exception("Favorites operation failed")
        await answer_product_callback(callback, UNAVAILABLE, show_alert=True)
        return
    if action == "details":
        await answer_product_callback(callback)
        failed = await send_detail_media(message, product)
        if failed:
            await message.answer("Не удалось показать некоторые фото или видео. Описание показано ниже.")
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❤️ Оформить заказ", url=product_whatsapp_url(product))],
            *product_action_rows(get_product_id(product), **product_options(get_product_id(product), owner, personal=True, product=product)),
            [InlineKeyboardButton(text="↩️ Вернуться в избранное", callback_data="fav:list")],
        ])
        await send_card_text(message, format_product_details(product, viewer_id=owner), reply_markup=markup)
        return
    await answer_product_callback(callback, "Добавлено в избранное" if action == "add" else "Убрано из избранного")
    # Сохраняем навигацию исходной карточки, в том числе открытой до перезапуска бота.
    if message.reply_markup:
        rows = []
        for row in message.reply_markup.inline_keyboard:
            buttons = []
            for button in row:
                if button.callback_data in (f"fav:add:{token}", f"fav:remove:{token}"):
                    button = button.model_copy(update={
                        "text": "❤️ Убрать из избранного" if action == "add" else "🤍 В избранное",
                        "callback_data": f"fav:{'remove' if action == 'add' else 'add'}:{token}",
                    })
                buttons.append(button)
            rows.append(buttons)
        try:
            await message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        except Exception as error:
            # Запись уже подтверждена: сбой обновления старой кнопки не теряет избранное.
            logger.warning("Favorites button refresh failed: %s", type(error).__name__)
        if action == "remove" and any(
                (button.callback_data or "").startswith("fav:page:") or button.callback_data == "fav:list"
                for row in message.reply_markup.inline_keyboard for button in row):
            keyboard = await current_favorites_menu(owner)
            if not any(button.text == CLEAR_FAVORITES for row in keyboard.keyboard for button in row):
                await message.answer("⭐ Избранное", reply_markup=keyboard)
