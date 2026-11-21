"""Администраторский сценарий создания товара в личном чате."""
from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, CallbackQuery

from config import is_admin
from services.product_creation import ProductCreation
from services.product_parser import EDIT_FIELDS, format_product_edit, missing_important_fields
from services.product_pricing import includes_mattress
from services.product_errors import STAGE, log_product_error
from services.publication_media import split_text

router = Router(name="add_product")


def keyboard(draft):
    prefix = f"add:{draft['token']}:{draft['revision']}:"
    actions = [("Готово", "ready")] if draft["stage"] == "collecting" else []
    if draft["stage"] == "editing":
        actions += [("Применить изменения", "apply_edit"), ("Назад без изменений", "discard_edit")]
    if draft["stage"] == "review":
        actions += ([("Добавить как отдельный вариант", "variant")] if draft["duplicates"]
                    else [("Сохранить товар", "save")])
        actions += [("Сохранить и опубликовать", "variant_publish" if draft["duplicates"] else "save_publish")]
        actions += [("Изменить описание", "edit"), ("Заменить описание и медиа", "reset")]
    if draft["stage"] == "saving":
        actions += [("Повторить сохранение", "save")]
    actions += [("Отмена", "cancel")]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=prefix + action)] for text, action in actions])


async def show(message, draft):
    if draft["stage"] == "complete":
        await message.answer(f"✅ Товар сохранён. ID: {draft['identifier']}\n"
                             f"Фото и видео: {len(draft['media'])}. Ссылки записаны в поле «Фото».", parse_mode=None)
        if draft.get("publish_requested"):
            await message.answer(f"Продолжить или проверить публикацию: /publish_id {draft['identifier']}")
        return
    if draft["stage"] == "editing":
        if includes_mattress(draft["product"]):
            await message.answer(
                "Для кроватей и спален укажите исходную «Опт цена» товара. "
                "Вручную заданная «Цена» сохраняется. Пересчёт с матрасом и наценкой 30% "
                "выполняется только при изменении «Опт цена». "
                "Размер спального места укажите в описании, например «Спальное место: 160*200 см»; "
                "без размера используется 180*200 см.", parse_mode=None)
        await message.answer(
            "Скопируйте весь текст полей ниже, исправьте и отправьте обратно. "
            "Длинный текст можно отправить несколькими сообщениями по порядку. "
            "Сохраните все заголовки; «Описание» оставьте последним. "
            + ("При изменении оптовой цены розничная пересчитывается с матрасом. " if includes_mattress(draft["product"])
               else "Цены принимаются как указаны, без повторной наценки. ")
            + "Затем нажмите «Применить изменения». "
            "Для повторной попытки отправьте полный текст, начиная с «Категория:».", parse_mode=None)
        # Разделяем по строкам, чтобы скопированные части можно было соединить переносом.
        lines, part = [], ""
        for line in format_product_edit(draft["product"]).split("\n"):
            chunks = split_text(line) or [""]
            if len(chunks) > 1:
                # Для очень длинной строки файл сохраняет текст без вставленных переносов.
                from aiogram.types import BufferedInputFile
                await message.answer_document(BufferedInputFile(
                    format_product_edit(draft["product"]).encode("utf-8"), filename="product.txt"))
                await message.answer("Скопируйте текст из файла.", reply_markup=keyboard(draft))
                return
            candidate = part + "\n" + line if part else line
            if len(candidate.encode("utf-16-le")) // 2 > 4000:
                lines.append(part)
                part = line
            else:
                part = candidate
        lines.append(part)
        for i, part in enumerate(lines):
            await message.answer(part, parse_mode=None,
                                 reply_markup=keyboard(draft) if i == len(lines) - 1 else None)
        return
    if draft["stage"] == "collecting":
        text = ("Пришлите описание товара и фото/видео (можно альбомом или несколькими сообщениями). "
                "Подписи к файлам входят в описание. Затем нажмите «Готово» или отправьте это слово.\n"
                "Фото: JPEG/PNG/WEBP до 10 МБ; видео: MP4 до 20 МБ. До 30 файлов.\n"
                f"Принято файлов: {len(draft['media'])}.")
    elif draft["stage"] == "saving":
        text = (f"Сохранение ID: {draft['identifier']} не завершено. "
                "Повторная попытка продолжит этот же товар.\n"
                f"Публичных ссылок получено: {sum(bool(m.get('url')) for m in draft['media'])}/{len(draft['media'])}.")
        text += (f"\nЦена: {draft['product'].get('Цена', '')}"
                 f"\nОпт цена: {draft['product'].get('Опт цена', '')}")
    else:
        missing = missing_important_fields(draft["product"])
        text = "Проверьте данные товара:\n\n" + "\n".join(
            f"⚠️ {field}: пусто" if field in missing else f"{field}: {draft['product'][field]}"
            for field in EDIT_FIELDS if field in draft["product"] or field in missing)
        if missing:
            text += "\n\n⚠️ Не заполнены важные поля: " + ", ".join(missing) + "."
            text += "\nМожно дополнить через «Изменить описание» или сохранить товар с текущими данными."
        text += f"\n\nФото и видео: {len(draft['media'])}. ID будет взят из свободной строки таблицы."
        if draft["duplicates"]:
            text += "\n\n⚠️ Найдены возможные дубликаты (включая скрытые товары):"
            for match in draft["duplicates"][:20]:
                details = "\n".join(
                    f"{k}:\n{str(v)[:500]}" if k == "Описание" else f"{k}: {str(v)[:500]}"
                    for k, v in match["details"].items() if v)
                text += f"\n\nID: {match['id']}\n{details}"
            if len(draft["duplicates"]) > 20:
                text += f"\nВсего совпадений: {len(draft['duplicates'])}."
            text += ("\n\nЕсли это другой вариант по размерам, цвету, комплектации, механизму или дверям, подтвердите отдельный вариант. "
                     "«Сохранить и опубликовать» также подтверждает добавление отдельного варианта.")
    parts = split_text(text)
    for i, part in enumerate(parts):
        await message.answer(part, parse_mode=None, reply_markup=keyboard(draft) if i == len(parts) - 1 else None)


def allowed(message):
    return (message.from_user and is_admin(message.from_user.id) and message.chat.type == "private"
            and message.chat.id == message.from_user.id)


async def acknowledge_files(message, creator, draft, owner):
    previous = draft.get("receipt_message_id")
    receipt = await message.answer(
        f"Принято. Файлов: {len(draft['media'])}.", reply_markup=keyboard(draft))
    draft["receipt_message_id"] = receipt.message_id
    creator.store.put(owner, draft)
    if previous and previous != receipt.message_id:
        try:
            await message.bot.delete_message(chat_id=draft["chat"], message_id=previous)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError):
            # Сбой уборки чата не должен мешать приёму файлов и описания.
            pass


@router.message(Command("add_product"))
async def begin(message: Message, product_creator: ProductCreation):
    STAGE.set("open_draft")
    if not allowed(message):
        await message.answer("Добавлять товары может только администратор в личном чате с ботом.")
        return
    owner = message.from_user.id
    async with product_creator.lock:
        try:
            with product_creator.store.exclusive():
                draft = product_creator.store.get(owner)
                if not draft or draft["stage"] in ("complete", "cancelled"):
                    draft = product_creator.store.create(owner, message.chat.id)
                await show(message, draft)
        except Exception as error:
            log_product_error(error)
            await message.answer(product_creator.reason(error), parse_mode=None)


class ActiveDraft(Filter):
    async def __call__(self, message: Message, product_creator: ProductCreation):
        if not allowed(message):
            return False
        command = (message.text or "").split(maxsplit=1)
        if command and command[0].split("@")[0] == "/publish_id":
            return False
        draft = product_creator.store.get(message.from_user.id)
        return bool(draft and draft["chat"] == message.chat.id and draft["stage"] not in ("complete", "cancelled"))


async def act(message, creator, draft, action, owner, channel_publisher=None):
    STAGE.set(action)
    if action == "ready":
        if draft["stage"] == "editing":
            draft = await creator.apply_edit(owner, draft)
        else:
            await message.answer("Разбираю описание и проверяю каталог…")
            draft = await creator.prepare(owner, draft)
    elif action == "apply_edit":
        draft = await creator.apply_edit(owner, draft)
    elif action == "discard_edit":
        draft = creator.discard_edit(owner, draft)
    elif action in ("save", "variant", "save_publish", "variant_publish"):
        if draft["stage"] == "review" and action in ("save", "variant"):
            draft.pop("publish_requested", None)
        if action in ("save_publish", "variant_publish"):
            if channel_publisher is None:
                raise ValueError("Сервис публикации недоступен.")
            draft["publish_requested"] = True
            creator.store.put(owner, draft)
        await message.answer("Сохраняю товар…")
        draft = await creator.save(message.bot, owner, draft, allow_duplicate=action in ("variant", "variant_publish"))
        if draft["stage"] == "complete" and draft.get("publish_requested") and channel_publisher is not None:
            await show(message, draft)
            await message.answer("Публикую сохранённый товар…")
            result = await channel_publisher.publish_id(message.bot, draft["identifier"])
            await message.answer(result, parse_mode=None)
            return
    elif action in ("edit", "reset"):
        creator.edit(owner, draft, clear_media=action == "reset")
        if action == "reset":
            await message.answer("Пришлите новое полное описание и медиа заново.")
    elif action == "cancel":
        await message.answer(await creator.cancel(owner, draft), parse_mode=None)
        return
    else:
        raise ValueError("Неизвестное действие")
    await show(message, draft)


async def report_error(message, creator, error, owner):
    log_product_error(error)
    await message.answer(creator.reason(error), parse_mode=None)
    draft = creator.store.get(owner)
    if draft and draft["stage"] not in ("cancelled", "complete"):
        await message.answer("Черновик сохранён.", reply_markup=keyboard(draft))


@router.message(ActiveDraft())
async def collect(message: Message, product_creator: ProductCreation):
    STAGE.set("collect_files")
    owner = message.from_user.id
    async with product_creator.lock:
        try:
            with product_creator.store.exclusive():
                draft = product_creator.current(owner)
                text = (message.text or "").strip().casefold()
                if text.startswith("/"):
                    text = text.split("@", 1)[0]
                if text in ("готово", "/done"):
                    await act(message, product_creator, draft, "ready", owner)
                elif text in ("отмена", "/cancel"):
                    await act(message, product_creator, draft, "cancel", owner)
                elif text.startswith("/"):
                    await message.answer("Сначала завершите добавление товара или отправьте /cancel.")
                else:
                    if draft["stage"] == "editing":
                        draft = product_creator.collect_edit(owner, draft, message)
                        await message.answer("Текст правок принят. Можно отправить продолжение или применить изменения.",
                                             reply_markup=keyboard(draft))
                    else:
                        draft = product_creator.collect(owner, message)
                        await acknowledge_files(message, product_creator, draft, owner)
        except Exception as error:
            await report_error(message, product_creator, error, owner)


@router.callback_query(F.data.startswith("add:"))
async def callback(callback: CallbackQuery, product_creator: ProductCreation, channel_publisher=None):
    STAGE.set("check_callback")
    owner = callback.from_user.id
    if (not is_admin(owner) or not callback.message
            or callback.message.chat.type != "private" or callback.message.chat.id != owner):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    async with product_creator.lock:
        try:
            with product_creator.store.exclusive():
                _, token, revision, action = callback.data.split(":")
                draft = product_creator.current(owner, token, int(revision))
                await act(callback.message, product_creator, draft, action, owner, channel_publisher)
        except Exception as error:
            await report_error(callback.message, product_creator, error, owner)
