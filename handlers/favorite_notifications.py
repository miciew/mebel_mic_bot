"""Включение рассылки только явным действием владельца личного избранного."""
import asyncio
import logging
import sqlite3

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.main_menu import FAVORITE_NOTIFICATIONS

router = Router(name="favorite_notifications")
logger = logging.getLogger(__name__)
UNAVAILABLE = "Настройки уведомлений временно недоступны. Попробуйте позже."


def allowed(owner, message):
    return isinstance(message, Message) and message.chat.type == "private" and message.chat.id == owner


async def show(message, owner, service):
    if service is None:
        await message.answer(UNAVAILABLE)
        return
    try:
        enabled = await asyncio.to_thread(service.store.enabled, owner)
    except sqlite3.Error:
        logger.exception("Favorite notification settings read failed")
        await message.answer(UNAVAILABLE)
        return
    await message.answer(
        "🔔 Уведомления об избранном\n\n"
        + ("Подписка включена." if enabled else "Подписка выключена.")
        + "\nБот сообщит о снижении цены и появлении в наличии товаров из вашего избранного. "
          "Отслеживаются изменения после включения подписки. Отключить её можно здесь или в уведомлении.",
        parse_mode=None, reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔕 Отключить уведомления" if enabled else "🔔 Включить уведомления",
                                  callback_data="fn:off" if enabled else "fn:on")],
            [InlineKeyboardButton(text="⭐ К избранному", callback_data="fav:list")],
        ]))


@router.message(Command("favorite_notifications"))
@router.message(F.text == FAVORITE_NOTIFICATIONS)
async def settings(message: Message, favorite_notifier=None):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Настройки уведомлений доступны в личном чате с ботом.")
        return
    await show(message, message.from_user.id, favorite_notifier)


@router.callback_query(F.data.startswith("fn:"))
async def callback(callback: CallbackQuery, favorite_notifier=None):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message):
        await callback.answer("Доступно только в своём личном чате", show_alert=True)
        return
    if favorite_notifier is None:
        await callback.answer(UNAVAILABLE, show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    if action not in ("on", "off", "settings"):
        await callback.answer("Неизвестное действие", show_alert=True)
        return
    await callback.answer()
    if action != "settings":
        try:
            await favorite_notifier.set_subscription(owner, action == "on")
        except sqlite3.Error:
            logger.exception("Favorite notification settings update failed")
            await message.answer(UNAVAILABLE)
            return
    await show(message, owner, favorite_notifier)
