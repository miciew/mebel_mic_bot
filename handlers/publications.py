"""Команды публикации перехватываются до общего обработчика диалога."""
import asyncio
from aiogram import Router, F
from aiogram.filters import Command, BaseFilter
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from config import is_admin
from services.channel_publisher import ChannelPublisher
from services.publication_media import split_text
from services.admin_access import allowed
from services.publication_sheets import PUBLICATION_LINK, publication_links, valid_publication_link, product_id
from keyboards.dynamic import product_callback_id

router = Router()


class PendingPublicationLink(BaseFilter):
    async def __call__(self, message: Message, channel_publisher: ChannelPublisher):
        return bool(message.from_user and channel_publisher.store.publication_link_edit(message.from_user.id))


def publication_keyboard(identifier, return_markup=None, *, product=None):
    token = product_callback_id(identifier)
    rows = [[InlineKeyboardButton(text="📢 Опубликовать обновлённый альбом", callback_data=f"repub:open:{token}")],
            [InlineKeyboardButton(text="🔗 Публикации в каналах", callback_data=f"pl:open:{token}")]]
    if not publication_links((product or {}).get(PUBLICATION_LINK)):
        rows = [row for row in rows if not any(button.callback_data == f"pl:open:{token}" for button in row)]
    rows.append([InlineKeyboardButton(text="🔗 Изменить ссылку на публикацию", callback_data=f"pl:add:{token}")])
    if return_markup:
        rows.extend(return_markup.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def callback_identifier(publisher, token):
    products = await asyncio.to_thread(publisher.sheets.all_products)
    matches = [product_id(product) for product in products if product_callback_id(product_id(product)) == token]
    if len(matches) != 1:
        raise ValueError("Товар отсутствует или ID повторяется")
    return matches[0]


async def show_publication_links(message, publisher, owner, identifier, page=0):
    product = await asyncio.to_thread(publisher.sheets.current, identifier)
    links = publication_links(product.get(PUBLICATION_LINK))
    token = publisher.store.create_link_view(owner, identifier, links)
    page = max(0, min(page, max(0, (len(links) - 1) // 10)))
    text = f"🔗 Публикации товара #{identifier}\n\n"
    rows = []
    for index in range(page * 10, min((page + 1) * 10, len(links))):
        link = links[index]
        text += f"{index + 1}] {link[:240]}\n"
        buttons = []
        if valid_publication_link(link):
            buttons.append(InlineKeyboardButton(text=f"↗️ Открыть {index + 1}", url=link))
        buttons.append(InlineKeyboardButton(text=f"🗑 Удалить ссылку {index + 1}",
                                           callback_data=f"pl:remove:{token}:{index}"))
        rows.append(buttons)
    if not links:
        text += "Ссылок пока нет.\n"
    text += "\nУдаление ссылки меняет только поле таблицы. Пост в канале остаётся."
    navigation = []
    if page:
        navigation.append(InlineKeyboardButton(text="⬅️", callback_data=f"pl:page:{token}:{page - 1}"))
    if (page + 1) * 10 < len(links):
        navigation.append(InlineKeyboardButton(text="➡️", callback_data=f"pl:page:{token}:{page + 1}"))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="🔄 Обновить список", callback_data=f"pl:page:{token}:{page}")])
    await message.answer(text, parse_mode=None, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(Command("publication_links"))
async def publication_links_command(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Доступно только администратору в личном чате")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Укажите ID товара: /publication_links MIC00077")
        return
    try:
        await show_publication_links(message, channel_publisher, message.from_user.id, parts[1])
    except Exception as error:
        await message.answer(channel_publisher._reason(error), parse_mode=None)


@router.callback_query(F.data.startswith("pl:"))
async def publication_links_callback(callback: CallbackQuery, channel_publisher: ChannelPublisher):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    try:
        if channel_publisher.lock.locked():
            raise ValueError("Дождитесь завершения текущей публикации")
        async with channel_publisher.lock:
            with channel_publisher.store.exclusive():
                parts = callback.data.split(":")
                if len(parts) == 3 and parts[1] == "open":
                    identifier = await callback_identifier(channel_publisher, parts[2])
                    await show_publication_links(message, channel_publisher, owner, identifier)
                    return
                if len(parts) == 3 and parts[1] == "add":
                    identifier = await callback_identifier(channel_publisher, parts[2])
                    channel_publisher.store.create_publication_link_edit(owner, identifier)
                    await message.answer(f"Пришлите ссылку на публикацию товара #{identifier}. "
                                         "Принимаются ссылки вида https://t.me/канал/123.", parse_mode=None)
                    return
                if len(parts) != 4 or parts[1] not in ("remove", "page"):
                    raise ValueError("Неизвестное действие со ссылкой")
                view = channel_publisher.store.link_view(parts[2], owner)
                index = int(parts[3])
                if index < 0:
                    raise ValueError("Некорректный номер")
                if parts[1] == "remove":
                    if index >= len(view["links"]):
                        raise ValueError("Ссылка не найдена. Обновите список.")
                    await asyncio.to_thread(channel_publisher.sheets.remove_publication_link,
                                            view["identifier"], view["links"][index])
                    await message.answer("Ссылка удалена из поля таблицы. Публикация в канале не удалялась.")
                    index //= 10
                await show_publication_links(message, channel_publisher, owner, view["identifier"], index)
    except Exception as error:
        await message.answer(channel_publisher._reason(error), parse_mode=None)


@router.message(F.text, PendingPublicationLink())
async def add_publication_link(message: Message, channel_publisher: ChannelPublisher):
    owner = message.from_user.id if message.from_user else None
    pending = channel_publisher.store.publication_link_edit(owner) if owner else None
    if not pending:
        return
    if not allowed(owner, message):
        channel_publisher.store.finish_publication_link_edit(owner, pending["token"])
        await message.answer("Доступно только администратору в личном чате.")
        return
    link = (message.text or "").strip()
    if link.casefold() in ("/cancel", "отмена"):
        channel_publisher.store.finish_publication_link_edit(owner, pending["token"])
        await message.answer("Добавление ссылки отменено.")
        return
    if not valid_publication_link(link):
        await message.answer("Ссылка не распознана. Пришлите ссылку на публикацию в формате "
                             "https://t.me/канал/123 или отправьте /cancel.")
        return
    try:
        added = await asyncio.to_thread(
            channel_publisher.sheets.add_publication_link, pending["product_id"], link,
        )
        channel_publisher.store.finish_publication_link_edit(owner, pending["token"])
        if added:
            await message.answer(f"Ссылка на публикацию товара #{pending['product_id']} добавлена в таблицу.")
        else:
            await message.answer("Эта ссылка уже записана для товара.")
    except Exception as error:
        await message.answer(channel_publisher._reason(error), parse_mode=None)


@router.message(Command("republish"))
async def republish(message: Message, channel_publisher: ChannelPublisher):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("Команда доступна только администратору.")
        return
    arguments = (message.text or "").split()
    if len(arguments) != 2:
        await message.answer("Укажите ID товара: /republish M0001")
        return
    await offer_republish(message, channel_publisher, arguments[1], message.from_user.id)


async def offer_republish(message, channel_publisher, identifier, owner):
    try:
        token, draft = await channel_publisher.prepare_republish(message.bot, identifier, owner=owner)
        channel_publisher.store.select_republish(token, "all")
        text = (f"Повторная публикация ID #{draft['identifier']}\n"
                f"Фото и видео: {len(draft['photos'])}\n\n" + draft["text"])
        for part in split_text(text):
            await message.answer(part, parse_mode=None)
        buttons = [[InlineKeyboardButton(text="Опубликовать повторно", callback_data=f"repub:confirm:{token}:all")]]
        buttons.append([InlineKeyboardButton(text="Отмена", callback_data=f"repub:cancel:{token}")])
        await message.answer("Каналы из настроек таблицы: " + ", ".join(c["title"] for c in draft["channels"]) +
                             "\nПосле успешной публикации старые сообщения младше 48 часов будут удалены автоматически. "
                             "Более старые посты нужно удалить вручную.\n"
                             "Подтвердите повторную публикацию (подтверждение действует 10 минут).", parse_mode=None,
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
        if action == "open":
            if not allowed(callback.from_user.id, callback.message):
                raise ValueError("Доступно только в личном чате администратора")
            identifier = await callback_identifier(channel_publisher, token)
            await offer_republish(callback.message, channel_publisher, identifier, callback.from_user.id)
        elif action == "cancel":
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
