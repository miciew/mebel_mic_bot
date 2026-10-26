"""Админские действия из карточки открывают существующие черновики."""
from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from config import is_admin
from handlers import add_media, edit_product
from services.catalog import get_catalog
from services.formatter import get_product_id
from services.product_errors import STAGE
from services.product_lookup import product_from_callback

router = Router(name="product_actions")


@router.callback_query(F.data.startswith("adm:"))
async def open_action(callback: CallbackQuery, media_addition=None, product_editor=None, product_creator=None):
    from handlers.dialog import answer_product_callback

    owner = callback.from_user.id
    message = callback.message
    if (not is_admin(owner) or not isinstance(message, Message) or message.chat.type != "private"
            or message.chat.id != owner):
        await answer_product_callback(callback, "Доступно только администратору в личном чате", show_alert=True)
        return
    parts = callback.data.split(":", 2)
    action = parts[1] if len(parts) == 3 else ""
    if action not in ("media", "main", "edit"):
        await answer_product_callback(callback, "Неизвестное действие", show_alert=True)
        return
    product = product_from_callback(get_catalog(), parts[2], public=False)
    if product is None:
        await answer_product_callback(callback, "Товар недоступен или его ID неоднозначен", show_alert=True)
        return
    await answer_product_callback(callback)
    await begin_action(callback, get_product_id(product), action, media_addition, product_editor, product_creator)


async def begin_action(callback, identifier, action, media_addition=None, product_editor=None, product_creator=None):
    """Общий вход из клиентской карточки и отчёта по полной таблице."""
    owner, message = callback.from_user.id, callback.message
    if (not is_admin(owner) or not isinstance(message, Message) or message.chat.type != "private"
            or message.chat.id != owner or action not in ("media", "main", "edit")):
        return
    service = product_editor if action == "edit" else media_addition
    if service is None:
        await message.answer("Редактирование временно недоступно")
        return
    STAGE.set("open_product_edit" if action == "edit" else "open_main_photo" if action == "main" else "open_media_draft")
    other_services = (product_creator, media_addition if action == "edit" else product_editor)
    async with service.lock:
        try:
            with service.store.exclusive():
                for other in other_services:
                    draft = other.store.get(owner) if other is not None else None
                    if draft and draft["stage"] not in ("complete", "cancelled"):
                        raise ValueError("Сначала завершите текущий черновик товара или отправьте /cancel.")
                if action == "edit":
                    draft = await service.begin(owner, message.chat.id, identifier)
                    await edit_product.show(message, draft)
                else:
                    draft = await service.begin(owner, message.chat.id, identifier,
                                                mode="main_photo" if action == "main" else "append")
                    await add_media.show(message, draft)
        except Exception as error:
            report = edit_product.report_error if action == "edit" else add_media.report_error
            await report(message, service, error, owner)
