"""Галерея администратора: существующие файлы, главное фото и удаление ссылки."""
from html import escape
import logging

from aiogram import F, Router
from aiogram.filters import Filter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo, Message

from handlers.admin_search import search_presentation
from services.admin_access import allowed
from services.conversation import clear_session, create_session, set_search_results
from services.product_card_media import send_card_media
from services.product_gallery import ProductGallery

logger = logging.getLogger(__name__)
router = Router(name="product_gallery")


def keyboard(draft, *, photo=False):
    prefix = f"gal:{draft['token']}:{draft['revision']}:"
    def button(text, action):
        return InlineKeyboardButton(text=text, callback_data=prefix + action)
    rows = []
    if draft["stage"] == "saving":
        rows.append([button("🔄 Повторить сохранение", "retry")])
    elif draft["stage"] == "conflict":
        rows.append([button("🔄 Обновить галерею", "refresh")])
    elif draft["stage"] == "confirm_delete":
        rows.append([button("Да, удалить", "delete_yes"), button("Нет", "keep")])
    elif draft["gallery_links"]:
        rows.append([button("◀️", "prev"), button(f"{draft['gallery_index'] + 1}/{len(draft['gallery_links'])}", "noop"),
                     button("▶️", "next")])
        actions = []
        if photo:
            actions.append(button("⭐ Главное фото" if draft["gallery_index"] == 0 else "⭐ Сделать главным",
                                  "noop" if draft["gallery_index"] == 0 else "main"))
        actions.append(button("🗑 Удалить", "delete"))
        rows.append(actions)
        rows.append([button("🔄 Обновить галерею", "refresh")])
    rows.append([button("↩️ К товару", "back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


class GalleryTarget:
    """При перелистывании заменяется один предпросмотр галереи."""
    def __init__(self, message):
        self.message, self.bot = message, message.bot

    async def send(self, media, video, **kwargs):
        if (self.message.photo or self.message.video) and not self.message.media_group_id:
            return await self.message.edit_media(
                media=(InputMediaVideo if video else InputMediaPhoto)(media=media,
                    caption=kwargs.get("caption"), parse_mode="HTML"), reply_markup=kwargs.get("reply_markup"))
        sender = self.message.answer_video if video else self.message.answer_photo
        return await sender(**({"video": media} if video else {"photo": media}), **kwargs)

    async def answer_photo(self, photo, **kwargs):
        return await self.send(photo, False, **kwargs)

    async def answer_video(self, video, **kwargs):
        return await self.send(video, True, **kwargs)


async def show(message, draft):
    links, index = draft["gallery_links"], draft["gallery_index"]
    title = " ".join(str(draft["product"].get(field, "") or "").strip() for field in ("Категория", "Название")).strip()
    text = f"🖼 Галерея\nТовар {draft['identifier']}: {title}"
    if not links:
        await message.answer(text + "\n\nГалерея пуста.", parse_mode=None, reply_markup=keyboard(draft))
        return
    text += f"\nФайл {index + 1}/{len(links)}"
    if draft["stage"] == "confirm_delete":
        text += "\n\nУдалить этот файл из товара?"
        if len(links) == 1:
            text += "\nЭто последний файл — галерея станет пустой."
    elif draft["stage"] == "saving":
        text += "\n\nСохранение не подтверждено. Повторите сохранение для проверки результата."
    elif draft["stage"] == "conflict":
        text += "\n\nСписок файлов изменён другим сотрудником. Обновите галерею."
    sent = await send_card_media(GalleryTarget(message), {"Фото": links[index]}, escape(text), keyboard(draft))
    if sent:
        if sent[0].photo and draft["stage"] == "browsing":
            try:
                await sent[0].edit_reply_markup(reply_markup=keyboard(draft, photo=True))
            except Exception as error:
                logger.warning("Кнопки галереи: %s", type(error).__name__)
                await message.answer("Выберите действие с фотографией.", reply_markup=keyboard(draft, photo=True))
    else:
        await message.answer(text + "\n\nФайл недоступен для просмотра. Ссылку можно удалить из товара.",
                             parse_mode=None, reply_markup=keyboard(draft))


async def back(callback, draft, admin_workflows, product_editor, media_addition, product_creator):
    if draft.get("search_return"):
        from handlers.search_return import return_to_search
        await return_to_search(callback.model_copy(update={"data": f"sr:{draft['token']}"}),
            admin_workflows=admin_workflows, product_editor=product_editor, media_addition=media_addition,
            product_creator=product_creator, product_override=draft["product"], acknowledged=True)
        return
    owner, message = callback.from_user.id, callback.message
    clear_session(owner)
    session = create_session(owner)
    session.update(search_mode="unified", query={"ids": [draft["identifier"]]})
    set_search_results(owner, [draft["product"]])
    if admin_workflows:
        admin_workflows.store.view(owner, message.chat.id, "product_search", input_mode=True)
    scope = search_presentation.set((owner, message.chat.id))
    try:
        from handlers.dialog import send_product
        await send_product(message, draft["product"], user_id=owner)
    finally:
        search_presentation.reset(scope)


@router.callback_query(F.data.startswith("gal:"))
async def callback(callback: CallbackQuery, media_addition=None, admin_workflows=None,
                   product_editor=None, product_creator=None):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message) or media_addition is None:
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    service = ProductGallery(media_addition)
    from handlers.dialog import answer_product_callback
    await answer_product_callback(callback)
    async with media_addition.lock:
        with service.store.exclusive():
            try:
                _, token, revision, action = callback.data.split(":")
                draft = service.current(owner, token, int(revision))
                if action == "back":
                    draft = await service.close(owner, draft)
                    await back(callback, draft, admin_workflows, product_editor, media_addition, product_creator)
                    return
                if action == "noop":
                    return
                if action in ("prev", "next"):
                    draft = service.move(owner, draft, -1 if action == "prev" else 1)
                elif action == "delete":
                    draft = service.confirm_delete(owner, draft)
                elif action == "keep":
                    draft = service.keep(owner, draft)
                elif action == "delete_yes":
                    draft = await service.delete(owner, draft)
                elif action == "main":
                    draft = await service.make_main(owner, draft)
                elif action == "retry":
                    draft = await service.retry(owner, draft)
                elif action == "refresh":
                    draft = await service.refresh(owner, draft)
                else:
                    raise ValueError("Неизвестное действие галереи")
                await show(message, draft)
            except Exception as error:
                await message.answer(media_addition.reason(error), parse_mode=None)
                draft = service.store.get(owner)
                if draft and draft.get("mode") == "gallery" and draft["stage"] not in ("complete", "cancelled"):
                    await show(message, draft)


class ActiveGallery(Filter):
    async def __call__(self, message: Message, media_addition=None):
        if not message.from_user or not allowed(message.from_user.id, message) or media_addition is None:
            return False
        draft = media_addition.store.get(message.from_user.id)
        return bool(draft and draft.get("mode") == "gallery" and draft["stage"] not in ("complete", "cancelled"))


@router.message(ActiveGallery())
async def input_message(message: Message, media_addition):
    async with media_addition.lock:
        with media_addition.store.exclusive():
            service = ProductGallery(media_addition)
            draft = service.current(message.from_user.id)
            if (message.text or "").casefold() in ("/cancel", "отмена"):
                try:
                    draft = await service.close(message.from_user.id, draft, cancelled=True)
                    from handlers.search_return import return_keyboard
                    await message.answer("Галерея закрыта. Сохранённые изменения остаются у товара.",
                                         reply_markup=return_keyboard(draft))
                except Exception as error:
                    await message.answer(media_addition.reason(error), parse_mode=None)
                return
            await message.answer("Для управления существующими файлами используйте кнопки галереи.")
            await show(message, draft)
