"""/edit_product ID → изменённые поля → «Готово»."""
from aiogram import F, Router
from aiogram.filters import Command, CommandObject, Filter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import is_admin
from services.product_editing import ProductEditing
from services.product_errors import STAGE, log_product_error
from services.product_parser import EDIT_FIELDS, format_product_edit
from services.product_pricing import includes_mattress
from services.publication_media import split_text
from handlers.search_return import return_keyboard

router = Router(name="edit_product")


def allowed(message):
    return (message.from_user and is_admin(message.from_user.id) and message.chat.type == "private"
            and message.chat.id == message.from_user.id)


def keyboard(draft):
    prefix = f"edt:{draft['token']}:{draft['revision']}:"
    buttons = []
    if not draft.get("price_field") or draft["changes"]:
        buttons.append(InlineKeyboardButton(text="Повторить сохранение" if draft.get("price_field") else "Готово",
                                            callback_data=prefix + "save"))
    buttons.append(InlineKeyboardButton(text="Отмена", callback_data=prefix + "cancel"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


async def show(message, draft):
    field = draft.get("price_field")
    if draft["stage"] == "complete":
        text = f"✅ Изменения товара ID {draft['identifier']} сохранены."
        if field:
            value = f"{draft['write_changes'][field]:,}".replace(",", " ")
            text = (f"✅ Товар ID {draft['identifier']}\n"
                    f"{field}: {draft['product'].get(field, '') or '(пусто)'} → {value} ₽")
        if draft.get("publication_price_updated"):
            text += "\nЦена обновлена в публикации канала."
        elif draft.get("publication_price_error"):
            text += "\nНе удалось обновить цену в публикации канала. Проверьте публикацию вручную."
        if field != "Цена" and isinstance(draft.get("write_changes", {}).get("Цена"), (int, float)):
            price = f"{draft['write_changes']['Цена']:,}".replace(",", " ")
            text += f"\nЦена: {price} ₽"
        if not draft.get("cache_refreshed"):
            text += "\nКаталог обновится при следующем автоматическом обновлении."
    elif draft["stage"] == "cancelled":
        text = "Редактирование отменено."
        if draft.get("write_changes"):
            text = ("Черновик редактирования отменён. "
                    f"Проверьте текущие значения товара командой /edit_product {draft['identifier']}.")
    elif draft["stage"] == "saving":
        text = (f"Запись правок ID {draft['identifier']} не завершена. "
                f"Нажмите «{'Повторить сохранение' if field else 'Готово'}», "
                "чтобы проверить результат и продолжить сохранение.")
    elif field:
        title = " ".join(str(draft["product"].get(key, "") or "").strip()
                         for key in ("Категория", "Название")).strip()
        label = "Текущая цена" if field == "Цена" else "Текущая опт цена"
        text = (f"Товар {draft['identifier']}: {title}\n"
                f"{label}: {draft['product'].get(field, '') or '(пусто)'} руб\n\n"
                "Пришлите новую цену.")
        if field == "Опт цена" and includes_mattress(draft["product"]):
            text += "\nПри изменении оптовой цены розничная пересчитается с простым матрасом и наценкой 30%."
        if draft["changes"]:
            value = ProductEditing.preview(draft)[field]
            text += f"\nОжидает сохранения: {value} ₽. Можно повторить сохранение или исправить сумму."
    elif draft["changes"]:
        changes = ProductEditing.preview(draft)
        text = f"Приняты изменения товара ID {draft['identifier']}:\n\n" + "\n".join(
            f"{field}: {draft['product'].get(field, '') or '(пусто)'} → {changes[field] if changes[field] != '' else '(очистить)'}"
            for field in EDIT_FIELDS if field in changes)
        text += "\n\nМожно прислать дополнительные правки или нажать «Готово»."
    else:
        text = f"Товар ID {draft['identifier']}:\n\n" + format_product_edit(draft["product"])
        text += ("\n\nПришлите только изменяемые поля: «Поле: значение». "
                 "Отсутствующее поле сохраняется, пустое очищается (например «Цвет:»). "
                 "Категория обязательна, подкатегорию можно очистить. "
                 "«Описание» оставьте последним полем сообщения. "
                 "Розничная цена сохраняется как указана. Для кроватей и спален изменение оптовой цены "
                 "пересчитывает розничную с матрасом и наценкой 30%. Затем нажмите «Готово».")
    parts = split_text(text)
    for index, part in enumerate(parts):
        await message.answer(part, parse_mode=None, reply_markup=(
            (keyboard(draft) if draft["stage"] not in ("complete", "cancelled") else return_keyboard(draft))
            if index == len(parts) - 1 else None))


async def report_error(message, service, error, owner):
    log_product_error(error)
    await message.answer(service.reason(error), parse_mode=None)
    draft = service.store.get(owner)
    if draft and draft["stage"] not in ("complete", "cancelled"):
        if draft.get("price_field"):
            await show(message, draft)
        else:
            await message.answer("Черновик правок сохранён.", reply_markup=keyboard(draft))


@router.message(Command("edit_product"))
async def begin(message: Message, command: CommandObject, product_editor: ProductEditing,
                product_creator=None, media_addition=None):
    if not allowed(message):
        await message.answer("Менять параметры товара может только администратор в личном чате с ботом.")
        return
    owner = message.from_user.id
    STAGE.set("open_product_edit")
    async with product_editor.lock:
        try:
            with product_editor.store.exclusive():
                for service in (product_creator, media_addition):
                    if service is not None:
                        draft = service.store.get(owner)
                        if draft and draft["stage"] not in ("complete", "cancelled"):
                            raise ValueError("Сначала завершите добавление товара или медиа либо отправьте /cancel.")
                identifier = (command.args or "").strip()
                if len(identifier.split()) > 1 or len(identifier) > 100:
                    raise ValueError("Укажите один ID товара: /edit_product 125")
                draft = await product_editor.begin(owner, message.chat.id, identifier)
                await show(message, draft)
        except Exception as error:
            await report_error(message, product_editor, error, owner)


class ActiveEdit(Filter):
    async def __call__(self, message: Message, product_editor: ProductEditing):
        if not allowed(message):
            return False
        draft = product_editor.store.get(message.from_user.id)
        return bool(draft and draft["chat"] == message.chat.id and draft["stage"] not in ("complete", "cancelled"))


async def act(message, service, owner, draft, action):
    STAGE.set("save_product_edit" if action == "save" else "cancel_product_edit")
    if action == "save":
        await message.answer("Сохраняю изменения…")
        draft = await service.save(owner, draft, message.bot)
    elif action == "cancel":
        draft = await service.cancel(owner, draft)
    else:
        raise ValueError("Неизвестное действие")
    await show(message, draft)


@router.message(ActiveEdit())
async def collect(message: Message, product_editor: ProductEditing):
    owner = message.from_user.id
    async with product_editor.lock:
        try:
            with product_editor.store.exclusive():
                draft = product_editor.current(owner)
                text = (message.text or "").strip().casefold()
                if text.startswith("/"):
                    text = text.split("@", 1)[0]
                if text in ("готово", "/done"):
                    await act(message, product_editor, owner, draft, "save")
                elif text in ("отмена", "/cancel"):
                    await act(message, product_editor, owner, draft, "cancel")
                elif text.startswith("/"):
                    await message.answer("Сначала завершите редактирование товара или отправьте /cancel.")
                else:
                    STAGE.set("collect_product_edit")
                    draft = product_editor.collect(owner, message)
                    if draft.get("price_field"):
                        await act(message, product_editor, owner, draft, "save")
                    else:
                        await show(message, draft)
        except Exception as error:
            await report_error(message, product_editor, error, owner)


@router.callback_query(F.data.startswith("edt:"))
async def callback(callback: CallbackQuery, product_editor: ProductEditing):
    owner = callback.from_user.id
    if (not is_admin(owner) or not callback.message or callback.message.chat.type != "private"
            or callback.message.chat.id != owner):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    async with product_editor.lock:
        try:
            with product_editor.store.exclusive():
                _, token, revision, action = callback.data.split(":")
                draft = product_editor.current(owner, token, int(revision))
                await act(callback.message, product_editor, owner, draft, action)
        except Exception as error:
            await report_error(callback.message, product_editor, error, owner)
