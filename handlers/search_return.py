"""Возврат к прежней выдаче после сохранения или отмены правок товара."""
from copy import deepcopy

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from handlers.admin_search import search_presentation
from keyboards.main_menu import search_menu
from services.admin_access import allowed
from services.catalog import get_catalog
from services.conversation import clear_session, create_session, set_search_results, set_search_index
from services.formatter import format_search_summary
from services.search_return import return_products

router = Router(name="search_return")


def return_keyboard(draft):
    if not draft.get("search_return"):
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="↩️ К результатам поиска", callback_data=f"sr:{draft['token']}")]])


@router.callback_query(F.data.startswith("sr:"))
async def return_to_search(callback: CallbackQuery, admin_workflows=None,
                           product_editor=None, media_addition=None, product_creator=None,
                           product_override=None, acknowledged=False):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    if admin_workflows and admin_workflows.active(owner, message.chat.id):
        from handlers.admin_mode import pending
        await callback.answer()
        await pending(message, owner, admin_workflows)
        return
    services = (product_editor, media_addition, product_creator)
    if any((draft := service.store.get(owner)) and draft["stage"] not in ("complete", "cancelled")
           for service in services if service):
        await callback.answer("Сначала завершите текущую операцию", show_alert=True)
        return
    token = callback.data[3:]
    draft = next((draft for service in (product_editor, media_addition) if service
                  and (draft := service.store.get(owner)) and draft["token"] == token
                  and draft["chat"] == message.chat.id), None)
    context = draft.get("search_return") if draft else None
    if not context:
        await callback.answer("Возврат устарел. Откройте поиск заново.", show_alert=True)
        return
    try:
        products, index = return_products(context, get_catalog(), product_override)
    except ValueError as error:
        await callback.answer(str(error), show_alert=True)
        return
    if not acknowledged:
        await callback.answer()
    administrative = context["mode"] == "admin"
    if admin_workflows:
        if administrative:
            admin_workflows.store.set_mode(owner, message.chat.id, "admin")
            admin_workflows.store.view(owner, message.chat.id, "product_search", input_mode=True)
        else:
            admin_workflows.leave(owner, message.chat.id)
    clear_session(owner)
    session = create_session(owner)
    session["query"] = deepcopy(context["query"])
    session["search_mode"] = context["search_mode"]
    session["search_view"] = context.get("search_view", "cards")
    if context.get("similar_return"):
        session["similar_return"] = deepcopy(context["similar_return"])
    if context.get("photo_file_id"):
        session["photo_file_id"] = context["photo_file_id"]
    set_search_results(owner, products)
    set_search_index(owner, index)
    scope = search_presentation.set((owner, message.chat.id) if administrative else None)
    try:
        await message.answer(format_search_summary(session["query"], len(products)),
                             parse_mode=None, reply_markup=search_menu)
        from handlers.dialog import send_product
        await send_product(message, products[index], index, len(products), user_id=owner)
    finally:
        search_presentation.reset(scope)
