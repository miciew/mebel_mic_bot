"""Команды публикации перехватываются до общего обработчика диалога."""
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from config import is_admin
from services.channel_publisher import ChannelPublisher
from services.publication_media import split_text

router = Router()


@router.message(Command("republish"))
async def republish(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    arguments = (message.text or "").split()
    if len(arguments) != 2:
        await message.answer("Укажите ID товара: /republish M0001")
        return
    try:
        token, draft = await channel_publisher.prepare_republish(message.bot, arguments[1], owner=message.from_user.id)
        channel_publisher.store.select_republish(token, "all")
        text = (f"Повторная публикация ID #{draft['identifier']}\n"
                f"Фото и видео: {len(draft['photos'])}\n\n" + draft["text"])
        for part in split_text(text):
            await message.answer(part, parse_mode=None)
        buttons = [[InlineKeyboardButton(text="Опубликовать повторно", callback_data=f"repub:confirm:{token}:all")]]
        buttons.append([InlineKeyboardButton(text="Отмена", callback_data=f"repub:cancel:{token}")])
        await message.answer("Каналы из настроек таблицы: " + ", ".join(c["title"] for c in draft["channels"]) +
                             "\nПодтвердите повторную публикацию (подтверждение действует 10 минут).", parse_mode=None,
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    except Exception as error:
        await message.answer("Повтор не подготовлен: " + channel_publisher._reason(error), parse_mode=None)


@router.callback_query(F.data.startswith("repub:"))
async def republish_callback(callback: CallbackQuery, channel_publisher: ChannelPublisher):
    if not is_admin(callback.from_user.id):
        await callback.answer("Доступно только администратору", show_alert=True)
        return
    if callback.message is None:
        await callback.answer("Откройте чат с ботом и выполните /republish заново.", show_alert=True)
        return
    await callback.answer()
    try:
        parts = (callback.data or "").split(":")
        action, token = parts[1:3]
        if action == "cancel":
            channel_publisher.republish_draft(token, callback.from_user.id)
            channel_publisher.store.cancel_republish(token)
            await callback.message.answer("Повторная публикация отменена.")
        elif action == "select":
            raise ValueError("Каналы теперь определяются автоматически. Выполните /republish заново.")
        elif action == "confirm":
            if parts[3] != "all":
                raise ValueError("Это старое подтверждение с ручным выбором канала. Выполните /republish заново.")
            result = await channel_publisher.confirm_republish(callback.bot, token, parts[3], owner=callback.from_user.id)
            await callback.message.answer(result, parse_mode=None)
        else:
            raise ValueError("Неизвестное действие")
    except Exception as error:
        await callback.message.answer("Повтор остановлен: " + channel_publisher._reason(error), parse_mode=None)


@router.message(Command("publish"))
async def publish(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    result = await channel_publisher.publish(message.bot)
    await message.answer(result, parse_mode=None)


@router.message(Command("publish_id"))
async def publish_by_id(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    arguments = (message.text or "").split()
    if len(arguments) != 2:
        await message.answer("Укажите ID товара: /publish_id M0001")
        return
    result = await channel_publisher.publish_id(message.bot, arguments[1])
    await message.answer(result, parse_mode=None)


@router.message(Command("publish_preview"))
async def preview(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    try:
        result = await channel_publisher.preview(message.bot)
    except Exception as error:
        result = "Предпросмотр остановлен: " + channel_publisher._reason(error)
    for part in split_text(result):
        await message.answer(part, parse_mode=None)


@router.message(Command("publish_resolve"))
async def resolve(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    try:
        _, identifier, channel, part, result = (message.text or "").split()
        await channel_publisher.resolve(identifier, int(channel), int(part), result)
        await message.answer("Результат проверки сохранён. Для продолжения используйте /publish.")
    except Exception as error:
        await message.answer(
            "Не удалось подтвердить результат: " + channel_publisher._reason(error) +
            "\nФормат: /publish_resolve ID КАНАЛ ЧАСТЬ absent"
            "\nabsent — только если убедились, что эта часть не отправлена."
            "\nЕсли отправлена — вместо absent перечислите ID её сообщений через запятую.", parse_mode=None)
