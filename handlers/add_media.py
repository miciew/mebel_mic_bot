"""Добавление медиа и /main_photo ID → одно фото. Только администратор, личный чат."""
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.filters import Command, CommandObject, Filter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import is_admin
from services.media_addition import MediaAddition
from services.product_errors import STAGE, log_product_error
from services.product_sheets import media_links
from handlers.search_return import return_keyboard

router = Router(name="add_media")


def allowed(message):
    return (message.from_user and is_admin(message.from_user.id) and message.chat.type == "private"
            and message.chat.id == message.from_user.id)


def keyboard(draft):
    prefix = f"med:{draft['token']}:{draft['revision']}:"
    buttons = []
    waiting_for_main_photo = (draft.get("mode") == "main_photo"
                              and draft["stage"] == "collecting" and not draft["media"])
    if not waiting_for_main_photo:
        buttons.append(InlineKeyboardButton(text="Готово", callback_data=prefix + "save"))
    buttons.append(InlineKeyboardButton(text="Отмена", callback_data=prefix + "cancel"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


async def show(message, draft):
    if draft.get("mode") == "gallery":
        from handlers.product_gallery import show as show_gallery
        await show_gallery(message, draft)
        return
    main_photo = draft.get("mode") == "main_photo"
    if draft["stage"] == "complete":
        if main_photo:
            text = (f"✅ Главное фото товара ID {draft['identifier']} обновлено. "
                    f"Всего файлов: {draft['total']}.")
        else:
            text = (f"✅ Добавлено {len(draft['media'])} файлов к товару ID {draft['identifier']}. "
                    f"Всего у товара: {draft['total']}.")
        if not draft.get("cache_refreshed"):
            text += "\nКаталог обновится при следующем автоматическом обновлении."
        from handlers.publications import publication_keyboard
        await message.answer(text, parse_mode=None,
                             reply_markup=publication_keyboard(draft["identifier"], return_keyboard(draft),
                                                               product=draft.get("product")))
        return
    if draft["stage"] == "cancelled":
        text = "Добавление медиа отменено."
        if any(item.get("url") for item in draft["media"]):
            text += " Уже загруженные файлы сохранены в Dropbox."
        await message.answer(text, parse_mode=None, reply_markup=return_keyboard(draft))
        return
    text = f"{draft['product'].get('Категория', '')} «{draft['product']['Название']}», ID {draft['identifier']}.\n"
    if draft["stage"] == "saving":
        text += ("Сохранение не завершено. Нажмите «Готово», чтобы продолжить.\n"
                 f"Загружено файлов: {sum(bool(item.get('url')) for item in draft['media'])}/{len(draft['media'])}.")
    elif main_photo and not draft["media"]:
        text += ("Пришлите одну фотографию отдельным сообщением. Она автоматически станет главным фото.\n"
                 "Фото JPEG/PNG/WEBP до 10 МБ; без альбома и видео.")
    elif main_photo:
        text += ("Главное фото ещё не сохранено. Нажмите «Готово», чтобы повторить сохранение, "
                 "или /cancel для отмены.")
    else:
        text += (f"Сейчас {len(media_links(draft['product']))} файлов. Принято новых: {len(draft['media'])}.\n"
                 "Пришлите фото или видео, можно альбомом. Затем нажмите «Готово».\n"
                 "Фото JPEG/PNG/WEBP до 10 МБ, видео MP4 до 20 МБ. Всего до 30 файлов у товара.")
    await message.answer(text, parse_mode=None, reply_markup=keyboard(draft))


async def report_error(message, service, error, owner):
    log_product_error(error)
    await message.answer(service.reason(error), parse_mode=None)
    draft = service.store.get(owner)
    if draft and draft["stage"] not in ("complete", "cancelled"):
        await message.answer("Загрузка сохранена.", reply_markup=keyboard(draft))


@router.message(Command("add_media"))
async def begin(message: Message, command: CommandObject, media_addition: MediaAddition, product_creator=None):
    if not allowed(message):
        await message.answer("Добавлять медиа может только администратор в личном чате с ботом.")
        return
    owner = message.from_user.id
    STAGE.set("open_media_draft")
    async with media_addition.lock:
        try:
            with media_addition.store.exclusive():
                if product_creator is not None:
                    product_draft = product_creator.store.get(owner)
                    if product_draft and product_draft["stage"] not in ("complete", "cancelled"):
                        raise ValueError("Сначала завершите добавление товара или отправьте /cancel.")
                identifier = (command.args or "").strip()
                if len(identifier.split()) > 1 or len(identifier) > 100:
                    raise ValueError("Укажите один ID товара: /add_media 125")
                draft = await media_addition.begin(owner, message.chat.id, identifier,
                                                   mode="append" if identifier else None)
                await show(message, draft)
        except Exception as error:
            await report_error(message, media_addition, error, owner)


@router.message(Command("main_photo"))
async def main_photo(message: Message, command: CommandObject, media_addition: MediaAddition,
                     product_creator=None, product_editor=None):
    if not allowed(message):
        await message.answer("Менять главное фото может только администратор в личном чате с ботом.")
        return
    owner = message.from_user.id
    STAGE.set("open_main_photo")
    async with media_addition.lock:
        try:
            with media_addition.store.exclusive():
                identifier = (command.args or "").strip()
                if len(identifier.split()) > 1 or len(identifier) > 100:
                    raise ValueError("Укажите один ID товара: /main_photo 125")
                previous = media_addition.store.get(owner)
                has_file = bool(message.photo or message.document or message.video)
                if not identifier:
                    if (previous and previous.get("mode") == "main_photo"
                            and previous["stage"] not in ("complete", "cancelled")
                            and not has_file):
                        await show(message, media_addition.current(owner))
                        return
                    raise ValueError("Укажите ID товара: /main_photo 125. Затем пришлите одну фотографию.")
                if message.media_group_id or message.video:
                    raise ValueError("Для главного фото пришлите одну фотографию, без альбома и видео.")
                for service in (product_creator, product_editor):
                    other = service.store.get(owner) if service is not None else None
                    if other and other["stage"] not in ("complete", "cancelled"):
                        raise ValueError("Сначала завершите текущий черновик товара или отправьте /cancel.")
                # Повторная доставка того же сообщения после успешной записи — без новой загрузки.
                if (previous and previous.get("mode") == "main_photo" and previous["stage"] == "complete"
                        and previous["identifier"] == identifier
                        and any(item["message"] == message.message_id for item in previous["media"])):
                    await show(message, previous)
                    return
                draft = await media_addition.begin(owner, message.chat.id, identifier, mode="main_photo")
                if not has_file:
                    await show(message, draft)
                    return
                if not any(item["message"] == message.message_id for item in draft["media"]):
                    draft = media_addition.collect(owner, message)
                await act(message, media_addition, owner, draft, "save")
        except Exception as error:
            await report_error(message, media_addition, error, owner)


class ActiveMedia(Filter):
    async def __call__(self, message: Message, media_addition: MediaAddition):
        if not allowed(message):
            return False
        draft = media_addition.store.get(message.from_user.id)
        return bool(draft and draft.get("mode") != "gallery" and draft["chat"] == message.chat.id
                    and draft["stage"] not in ("complete", "cancelled"))


async def act(message, service, owner, draft, action):
    STAGE.set("save_media" if action == "save" else "cancel_media")
    if action == "save":
        await message.answer("Сохраняю главное фото…" if draft.get("mode") == "main_photo" else "Сохраняю медиа…")
        draft = await service.save(message.bot, owner, draft)
    elif action == "cancel":
        draft = await service.cancel(owner, draft)
    else:
        raise ValueError("Неизвестное действие")
    await show(message, draft)


@router.message(ActiveMedia())
async def collect(message: Message, media_addition: MediaAddition):
    owner = message.from_user.id
    async with media_addition.lock:
        try:
            with media_addition.store.exclusive():
                draft = media_addition.current(owner)
                text = (message.text or "").strip().casefold()
                if text.startswith("/"):
                    text = text.split("@", 1)[0]
                if text in ("готово", "/done"):
                    await act(message, media_addition, owner, draft, "save")
                elif text in ("отмена", "/cancel"):
                    await act(message, media_addition, owner, draft, "cancel")
                elif text.startswith("/"):
                    await message.answer("Сначала завершите добавление медиа или отправьте /cancel.")
                else:
                    STAGE.set("collect_media")
                    already_received_main_photo = (draft.get("mode") == "main_photo"
                        and any(item["message"] == message.message_id for item in draft["media"]))
                    if not already_received_main_photo:
                        draft = media_addition.collect(owner, message)
                    if draft.get("mode") == "main_photo":
                        await act(message, media_addition, owner, draft, "save")
                        return
                    previous = draft.get("receipt_message_id")
                    receipt = await message.answer(f"Принято {len(draft['media'])} новых файлов.",
                                                   reply_markup=keyboard(draft))
                    draft["receipt_message_id"] = receipt.message_id
                    media_addition.store.put(owner, draft)
                    if previous and previous != receipt.message_id:
                        try:
                            await message.bot.delete_message(chat_id=draft["chat"], message_id=previous)
                        except (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError):
                            pass
        except Exception as error:
            await report_error(message, media_addition, error, owner)


@router.callback_query(F.data.startswith("med:"))
async def callback(callback: CallbackQuery, media_addition: MediaAddition):
    owner = callback.from_user.id
    if (not is_admin(owner) or not callback.message or callback.message.chat.type != "private"
            or callback.message.chat.id != owner):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    async with media_addition.lock:
        try:
            with media_addition.store.exclusive():
                _, token, revision, action = callback.data.split(":")
                draft = media_addition.current(owner, token, int(revision))
                await act(callback.message, media_addition, owner, draft, action)
        except Exception as error:
            await report_error(callback.message, media_addition, error, owner)
