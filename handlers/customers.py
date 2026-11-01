"""Telegram-интерфейс клиентов: ввод, вызов сервиса, отображение результата."""
import asyncio
import logging
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Filter
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.admin_menu import CUSTOMERS, EXIT_ADMIN, SECTIONS
from services.admin_access import allowed
from services.crm.customer_fields import CustomerError, FIELDS, LABELS, REQUIRED, format_date
from services.crm.customer_status import BLACKLIST
from services.crm.customer_workflow import KINDS
from services.crm.customer_edit import format_customer_edit
from services.crm.drafts import DraftError
from services.crm.schema import ConflictError, SchemaError, UNAVAILABLE
from .admin_mode import InAdmin

router = Router(name="customers")
logger = logging.getLogger(__name__)
PAGE = 8


def edit_rows(prefix):
    return [[("Применить изменения", prefix + "apply_edit")],
            [("Назад без изменений", prefix + "discard_edit")], [("❌ Отмена", prefix + "cancel")]]


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=data) for label, data in row] for row in rows])


async def output(message, text, rows):
    # Большой адрес/комментарий не должен делать подтверждение недоступным.
    while len(text) > 3500:
        split = text.rfind("\n", 0, 3500)
        split = split if split > 0 else 3500
        await message.answer(text[:split], parse_mode=None)
        text = text[split:].lstrip("\n")
    await message.answer(text, parse_mode=None, reply_markup=keyboard(rows))


def reference(customer):
    return f"{customer['name']}\n{customer['phone']}\n{customer['customer_id']}"


def search_summary(customer):
    def value(key):
        return " ".join(str(customer.get(key) or "").split()) or "пусто"

    birthday = customer.get("birth_date")
    birthday = birthday.strftime("%d.%m.%Y") if birthday else "пусто"
    return (f"{value('name')} {birthday}\n{value('phone')}\n"
            f"Прописка: {value('registration_address')}\n"
            f"Фактический адрес: {value('actual_address')}")


def profile(values, status, guarantor=None):
    return (f"{values.get('name') or '—'}\n{format_date(values.get('birth_date'))}\n\n"
            f"Основной телефон:\n{values.get('phone') or '—'}\n\n"
            f"Доп. телефоны:\n{values.get('extra_phones') or '—'}\n\nСтатус:\n{status}\n\n"
            f"Серия паспорта: {values.get('passport_series') or '—'}\nНомер паспорта: {values.get('passport_number') or '—'}\n\n"
            f"Адрес прописки:\n{values.get('registration_address') or '—'}\n\n"
            f"Фактический адрес:\n{values.get('actual_address') or '—'}\n\n"
            f"Поручитель:\n{reference(guarantor) if guarantor else '—'}\n\n"
            f"Комментарий:\n{values.get('comment') or '—'}")


async def home(message, owner, workflow):
    workflow.store.clear_input(owner, message.chat.id)
    await output(message, "👥 Клиенты", [[("➕ Новый клиент", "cu:new"), ("🔎 Найти клиента", "cu:find")],
                                       [("◀️ Админка", "am:home")]])


async def show_card(message, owner, workflow, identifier):
    card = await asyncio.to_thread(workflow.customers.card, identifier)
    customer = card["customer"]
    workflow.store.clear_input(owner, message.chat.id)
    token = workflow.store.view(owner, message.chat.id, "card", {"customer_id": identifier})
    prefix = f"cu:{token}:"
    balance = f"{card['balance']:,} ₽".replace(",", " ") if card["balance"] is not None else "Требуется пересчёт"
    text = f"👤 {identifier}\n\n" + profile(customer, customer["status"], card["guarantor"])
    text += f"\n\nЗаказов: {len(card['orders'])}\nАктивных: {card['active_count']}\nОстаток по активным: {balance}"
    await output(message, text, [[("📦 Заказы", prefix + "orders"), ("✏️ Изменить", prefix + "edit")],
        [("👥 Поручитель", prefix + "guarantor"), ("🔄 Статус", prefix + "status")],
        [("🕓 История", prefix + "history"), ("➕ Новый заказ", prefix + "order")], [("◀️ Клиенты", "cu:home"), ("◀️ Админка", "am:home")]])


async def show_results(message, owner, workflow, token, page=0):
    view = workflow.store.get_view(owner, message.chat.id, token)
    if view["action"] != "results":
        raise DraftError("Откройте поиск заново.")
    identifiers = view["payload"]["identifiers"]
    if page < 0 or page > max(0, (len(identifiers) - 1) // PAGE):
        raise DraftError("Страница недоступна.")
    snapshot = await asyncio.to_thread(workflow.customers.snapshot)
    rows, lines = [], [f"Найдено клиентов: {len(identifiers)}"]
    for index in range(page * PAGE, min(len(identifiers), (page + 1) * PAGE)):
        customer = workflow.customers.get(snapshot, identifiers[index])
        lines.append(f"{index + 1}] {search_summary(customer)}")
        rows.append([(f"{index + 1}. {customer['name']} · {customer['phone']}"[:100], f"cu:{token}:pick:{index}")])
    navigation = []
    if page:
        navigation.append(("⬅️", f"cu:{token}:page:{page - 1}"))
    if (page + 1) * PAGE < len(identifiers):
        navigation.append(("➡️", f"cu:{token}:page:{page + 1}"))
    if navigation:
        rows.append(navigation)
    rows += [[("🔎 Найти клиента", "cu:find"), ("➕ Новый клиент", "cu:new")], [("◀️ Клиенты", "cu:home")]]
    await output(message, "\n\n".join(lines), rows)


async def show_draft(message, draft, workflow, *, page=0):
    draft = workflow.migrate(draft)
    owner, payload = draft["owner"], draft["payload"]
    prefix = f"cd:{draft['token']}:{draft['revision']}:"
    stage = draft["stage"]
    if stage == "editing":
        await message.answer("Скопируйте весь текст полей ниже, исправьте и отправьте обратно. "
            "Можно отправить несколько сообщений по порядку. Сохраните все заголовки, включая пустые поля; "
            "«Комментарий» оставьте последним. Для очистки необязательного поля оставьте значение пустым. "
            "В поле «Поручитель» можно указать ID, телефон или ФИО клиента. Затем нажмите «Применить изменения».", parse_mode=None)
        form = format_customer_edit(workflow.values(payload), pending_guarantor=payload.get("pending_guarantor", ""))
        chunks, part = [], ""
        for line in form.split("\n"):
            if len(line.encode("utf-16-le")) // 2 > 3500:
                await message.answer_document(BufferedInputFile(form.encode("utf-8"), filename="customer.txt"))
                return await output(message, "Скопируйте текст формы из файла и отправьте исправленный вариант.", edit_rows(prefix))
            candidate = part + "\n" + line if part else line
            if len(candidate.encode("utf-16-le")) // 2 > 3500:
                chunks.append(part)
                part = line
            else:
                part = candidate
        chunks.append(part)
        for index, chunk in enumerate(chunks):
            await message.answer(chunk, parse_mode=None,
                                 reply_markup=keyboard(edit_rows(prefix)) if index == len(chunks) - 1 else None)
        return
    if stage == "collecting":
        text = ("Пришлите данные клиента текстом или голосом — одним или несколькими сообщениями.\n\n"
                "Например:\nИванов Иван Иванович 12.03.1980 89281234567\n"
                "Прописка: Москва, ул. Примерная, 1\nДоп телефон: 89181111111\n\n"
                "Можно указать серию и номер паспорта, фактический адрес, поручителя и комментарий.\n"
                "Обязательны ФИО и основной телефон. Затем нажмите «Готово»: бот разберёт текст и покажет поля для проверки.")
        text += f"\n\nСообщений принято: {len(payload.get('messages', []))}."
        if payload.get("validation_error"):
            text += "\n\n" + payload["validation_error"]
        if payload.get("parse_warnings"):
            text += "\n\n" + "\n".join(payload["parse_warnings"])
        return await output(message, text, [[("Готово", prefix + "ready")], [("❌ Отмена", prefix + "cancel")]])
    if stage == "complete":
        await message.answer("✅ Клиент создан." if draft["kind"] == "create_customer" else "✅ Изменения сохранены.")
        return await show_card(message, owner, workflow, payload["customer_id"])
    if stage == "saving":
        return await output(message, "⚠️ Сохранение клиента не завершено.\nЧерновик сохранён. Не создавайте клиента повторно.",
                            [[("🔄 Повторить сохранение", prefix + "save")], [("◀️ Админка", "am:home")]])
    if stage == "field":
        key = payload["field"]
        hints = {"birth_date": "Формат: ДД.ММ.ГГГГ, например 12.03.1980.",
                 "phone": "Например: +7 (928) 123-45-67.",
                 "extra_phones": "Можно указать несколько номеров, каждый с новой строки.",
                 "guarantor_id": "Введите ID, телефон или ФИО существующего клиента. Затем выберите его из списка.",
                 "passport_series": "Введите 4 цифры текстом.", "passport_number": "Введите 6 цифр текстом."}
        current = workflow.values(payload).get(key)
        display = format_date(current) if key == "birth_date" else str(current or "—")
        text = f"{'Новый клиент' if draft['kind'] == 'create_customer' else 'Изменение клиента'}\n\n{LABELS[key]}\n"
        if key == "guarantor_id" and current:
            snapshot = await asyncio.to_thread(workflow.customers.snapshot)
            display = reference(workflow.customers.get(snapshot, current))
        text += f"\nТекущее значение:\n{display}\n\n{hints.get(key, 'Введите значение текстом.')}"
        rows = []
        if key not in REQUIRED:
            rows.append([("Без поручителя" if key == "guarantor_id" else "Очистить поле", prefix + "skip")])
        rows.append([("◀️ К данным", prefix + "text")])
        return await output(message, text, rows + [[("❌ Отмена", prefix + "cancel")]])
    if stage == "guarantor_results":
        identifiers = payload["candidates"]
        if page < 0 or page > max(0, (len(identifiers) - 1) // PAGE):
            raise DraftError("Страница недоступна.")
        snapshot = await asyncio.to_thread(workflow.customers.snapshot)
        rows, lines = [], ["Выберите поручителя:"]
        for index in range(page * PAGE, min(len(identifiers), (page + 1) * PAGE)):
            customer = workflow.customers.get(snapshot, identifiers[index])
            lines.append(reference(customer))
            rows.append([(f"{index + 1}. {customer['name']} · {customer['phone']}"[:100], prefix + f"guarantor:{index}")])
        navigation = []
        if page:
            navigation.append(("⬅️", prefix + f"page:{page - 1}"))
        if (page + 1) * PAGE < len(identifiers):
            navigation.append(("➡️", prefix + f"page:{page + 1}"))
        if navigation:
            rows.append(navigation)
        rows += [[("🔎 Другой запрос", prefix + "guarantor_search")], [("❌ Отмена", prefix + "cancel")]]
        return await output(message, "\n\n".join(lines), rows)
    if stage not in ("review", "text_review"):
        raise DraftError("Продолжите актуальную операцию через админку.")
    values = workflow.values(payload)
    guarantor = None
    if values.get("guarantor_id"):
        snapshot = await asyncio.to_thread(workflow.customers.snapshot)
        guarantor = workflow.customers.get(snapshot, values["guarantor_id"])
    text = "Проверьте клиента\n\n" + profile(values, workflow.status(draft), guarantor)
    if payload.get("status_target"):
        text += "\n\nИзменение статуса:\n" + payload["original"]["status"] + " → " + payload["preview_status"]
    if payload.get("parse_warnings"):
        text += "\n\nУточнения:\n" + "\n".join(payload["parse_warnings"])
    if payload.get("validation_error"):
        text += "\n\n" + payload["validation_error"] + "\nНажмите «Изменить данные» и исправьте заполненную форму."
    label = "✅ Создать клиента" if draft["kind"] == "create_customer" else "✅ Сохранить изменения"
    rows = [[(label, prefix + "save")]] if stage == "review" else [[("🔄 Проверить данные", prefix + "review")]]
    if not payload.get("status_target"):
        rows += [[("✏️ Изменить данные", prefix + "text")]]
        if payload.get("pending_guarantor"):
            rows += [[("🔎 Уточнить поручителя", prefix + "field:guarantor_id")]]
    rows += [[("🔄 Обновить проверку", prefix + "refresh")], [("❌ Отмена", prefix + "cancel")]]
    await output(message, text, rows)


async def failure(message, owner, workflow, error):
    if isinstance(error, (CustomerError, DraftError, ConflictError)):
        text = str(error)
    elif isinstance(error, SchemaError):
        text = UNAVAILABLE
    else:
        logger.warning("Сценарий клиента недоступен (%s)", type(error).__name__)
        text = "Не удалось выполнить действие. Черновик сохранён; повторите позже."
    await message.answer(text, parse_mode=None)
    draft = workflow.store.active(owner, message.chat.id)
    if draft and draft["kind"] in KINDS:
        try:
            await show_draft(message, draft, workflow)
        except Exception as display_error:
            logger.warning("Не удалось показать черновик клиента (%s)", type(display_error).__name__)


def permitted(owner, message, workflow):
    return bool(allowed(owner, message) and workflow
                and workflow.store.session(owner, message.chat.id)["mode"] == "admin")


@router.message(F.text == CUSTOMERS, InAdmin())
async def customers_home(message: Message, customer_workflow=None):
    if customer_workflow is None:
        return await message.answer("Раздел клиентов временно недоступен.")
    await home(message, message.from_user.id, customer_workflow)


class VoiceCustomerCommand(Filter):
    async def __call__(self, message: Message, voice_expected=None, voice_customer_command=None):
        return bool(voice_expected) and voice_customer_command is not None


@router.message(VoiceCustomerCommand(), InAdmin())
async def new_customer_voice(message: Message, voice_customer_command, customer_workflow=None):
    owner, workflow = message.from_user.id, customer_workflow
    if not permitted(owner, message, workflow):
        return await message.answer("Создание клиента временно недоступно. Откройте админку и повторите команду.")
    try:
        draft = await workflow.start(owner, message.chat.id, message.from_user.full_name)
        if voice_customer_command.strip():
            draft = workflow.collect_text(draft, message.message_id, voice_customer_command)
            await message.answer("Разбираю данные клиента и проверяю поля…")
            draft = await workflow.prepare_text(draft)
        await show_draft(message, draft, workflow)
    except Exception as error:
        await failure(message, owner, workflow, error)


@router.callback_query(F.data.startswith("cu:"))
async def navigation(callback: CallbackQuery, customer_workflow=None, order_workflow=None):
    owner, message, workflow = callback.from_user.id, callback.message, customer_workflow
    if not permitted(owner, message, workflow):
        return await callback.answer("Доступно администратору в личном чате через админку.", show_alert=True)
    await callback.answer()
    try:
        parts = callback.data.split(":")
        action = parts[1]
        if action == "home" and len(parts) == 2:
            return await home(message, owner, workflow)
        if action == "new" and len(parts) == 2:
            draft = await workflow.start(owner, message.chat.id, callback.from_user.full_name)
            return await show_draft(message, draft, workflow)
        if action == "find" and len(parts) == 2:
            workflow.store.view(owner, message.chat.id, "customer_search", input_mode=True)
            return await output(message, "Введите ID, основной или дополнительный телефон, ФИО либо ФИО и дату рождения.\nНапример: Иванов Иван 12.03.1980",
                                [[("◀️ Клиенты", "cu:home")]])
        if len(parts) < 3:
            raise DraftError("Неизвестная кнопка клиента.")
        view = workflow.store.get_view(owner, message.chat.id, action)
        workflow.store.clear_input(owner, message.chat.id)
        action, payload = parts[2], view["payload"]
        if view["action"] == "results":
            if len(parts) != 4:
                raise DraftError("Выберите клиента из списка.")
            index = int(parts[3])
            if action == "page":
                return await show_results(message, owner, workflow, view["token"], index)
            if action != "pick" or not 0 <= index < len(payload["identifiers"]):
                raise DraftError("Выберите клиента из списка.")
            return await show_card(message, owner, workflow, payload["identifiers"][index])
        if view["action"] != "card":
            raise DraftError("Откройте карточку клиента заново.")
        identifier = payload["customer_id"]
        if action == "order" and order_workflow:
            from .orders import show_draft as show_order
            draft = await order_workflow.start(owner, message.chat.id, callback.from_user.full_name, customer_id=identifier)
            return await show_order(message, draft, order_workflow)
        if action in ("edit", "assign", "blacklist", "unblacklist"):
            draft = await workflow.start(owner, message.chat.id, callback.from_user.full_name, identifier=identifier,
                                         status_target=action if action in ("blacklist", "unblacklist") else None)
            if action == "assign":
                draft = await workflow.choose_field(draft, "guarantor_id")
            return await show_draft(message, draft, workflow)
        if action == "open":
            return await show_card(message, owner, workflow, identifier)
        card = await asyncio.to_thread(workflow.customers.card, identifier)
        prefix = f"cu:{view['token']}:"
        back = [[("◀️ Клиент", prefix + "open"), ("◀️ Админка", "am:home")]]
        if action == "status":
            black = card["customer"]["status"] == BLACKLIST
            await output(message, "Статус клиента:\n" + card["customer"]["status"] + "\n\nОстальные статусы рассчитываются автоматически по заказам.",
                [[("Снять чёрный список" if black else "🔴 В чёрный список", prefix + ("unblacklist" if black else "blacklist"))]] + back)
        elif action == "guarantor":
            await output(message, "Поручитель:\n" + (reference(card["guarantor"]) if card["guarantor"] else "Не назначен"),
                [[("✏️ Изменить поручителя", prefix + "assign")]] + back)
        elif action == "orders":
            if order_workflow:
                from .orders import show_results as show_orders
                token = workflow.store.view(owner, message.chat.id, "order_results",
                    {"identifiers": [o["order_id"] for o in card["orders"]]})
                return await show_orders(message, owner, order_workflow, token)
            lines = [f"{o['order_id']}\n{o['status']}\nИтого: {o.get('total') or 0} ₽" for o in card["orders"]]
            await output(message, "📦 Заказы клиента\n\n" + ("\n\n".join(lines) if lines else "Заказов пока нет."), back)
        elif action == "history":
            page = int(parts[3]) if len(parts) == 4 else 0
            history = card["history"]
            if page < 0 or page > max(0, (len(history) - 1) // PAGE):
                raise DraftError("Страница недоступна.")
            lines = []
            for event in history[page * PAGE:(page + 1) * PAGE]:
                text = f"{event['at'].astimezone(ZoneInfo('Europe/Moscow')):%d.%m.%Y %H:%M} · {event['actor_name']} ({event['actor_id']})\n{event['action']}"
                if event["field"]:
                    passport = event["field"] in ("Серия паспорта", "Номер паспорта", "passport_series", "passport_number")
                    text += f"\n{event['field']}: " + ("изменено" if passport else f"{event['old_value'] or '—'} → {event['new_value'] or '—'}")
                lines.append(text)
            rows = []
            if page:
                rows.append(("⬅️", prefix + f"history:{page - 1}"))
            if (page + 1) * PAGE < len(history):
                rows.append(("➡️", prefix + f"history:{page + 1}"))
            await output(message, "🕓 История клиента\n\n" + ("\n\n".join(lines) if lines else "История пуста."), ([rows] if rows else []) + back)
        else:
            raise DraftError("Неизвестное действие клиента.")
    except Exception as error:
        await failure(message, owner, workflow, error)


@router.callback_query(F.data.startswith("cd:"))
async def draft_action(callback: CallbackQuery, customer_workflow=None):
    owner, message, workflow = callback.from_user.id, callback.message, customer_workflow
    if not permitted(owner, message, workflow):
        return await callback.answer("Доступно администратору в личном чате через админку.", show_alert=True)
    await callback.answer()
    try:
        parts = callback.data.split(":")
        if len(parts) not in (4, 5):
            raise DraftError("Неизвестная кнопка черновика.")
        _, token, revision, action, *arguments = parts
        draft = workflow.current(owner, message.chat.id, token, int(revision), replay=action == "save")
        migrated = workflow.migrate(draft)
        if migrated["revision"] != draft["revision"]:
            return await show_draft(message, migrated, workflow)
        if action == "save":
            draft = await workflow.commit(draft)
        elif action == "ready":
            if draft["stage"] == "editing":
                draft = await workflow.apply_edit(draft)
            else:
                await message.answer("Разбираю данные клиента и проверяю поля…")
                draft = await workflow.prepare_text(draft)
        elif action == "text":
            draft = workflow.edit_text(draft)
        elif action == "apply_edit":
            draft = await workflow.apply_edit(draft)
        elif action == "discard_edit":
            draft = workflow.discard_edit(draft)
            if draft["stage"] == "cancelled":
                return await show_card(message, owner, workflow, draft["payload"]["customer_id"])
        elif action == "cancel":
            workflow.store.cancel(owner, message.chat.id, token, draft["revision"])
            await message.answer("Операция отменена.")
            return await home(message, owner, workflow)
        elif action in ("review", "refresh"):
            if draft["payload"].get("input_version", 0) >= 2:
                draft = await workflow.check_text(draft, refresh=action == "refresh")
            else:
                draft = await workflow.review(draft, refresh=action == "refresh")
        elif action == "fields":
            draft = await workflow.fields(draft)
        elif action == "field" and len(arguments) == 1:
            draft = await workflow.choose_field(draft, arguments[0])
        elif action == "skip":
            draft = await workflow.input(draft, "", skip=True)
        elif action == "guarantor" and len(arguments) == 1:
            draft = await workflow.guarantor(draft, int(arguments[0]))
        elif action == "guarantor_search" and draft["stage"] == "guarantor_results":
            draft = workflow.save(draft, draft["payload"], "field")
        elif action == "page" and len(arguments) == 1 and draft["stage"] == "guarantor_results":
            return await show_draft(message, draft, workflow, page=int(arguments[0]))
        else:
            raise DraftError("Неизвестное действие черновика.")
        await show_draft(message, draft, workflow)
    except Exception as error:
        await failure(message, owner, workflow, error)


class CustomerInput(Filter):
    async def __call__(self, message: Message, customer_workflow=None):
        if message.text in SECTIONS or message.text in (EXIT_ADMIN, "🛠 Админка", "🏠 Главное меню"):
            return False
        if message.text and message.text.startswith("/") and message.text not in ("/cancel", "/done"):
            return False
        if not message.from_user or not permitted(message.from_user.id, message, customer_workflow):
            return False
        draft = customer_workflow.store.active(message.from_user.id, message.chat.id)
        search = customer_workflow.store.input(message.from_user.id, message.chat.id)
        return bool(draft and draft["kind"] in KINDS or search and search["action"] == "customer_search")


@router.message(CustomerInput())
async def input_message(message: Message, customer_workflow):
    owner, workflow = message.from_user.id, customer_workflow
    try:
        draft = workflow.store.active(owner, message.chat.id)
        if message.text == "/cancel":
            if draft:
                workflow.store.cancel(owner, message.chat.id, draft["token"], draft["revision"])
            return await home(message, owner, workflow)
        if not message.text:
            return await message.answer("Введите данные текстом. Фотографии и файлы паспорта не обрабатываются.")
        if message.text == "/done" and not draft:
            return await message.answer("Используйте кнопки текущей операции.")
        if draft:
            draft = workflow.current(owner, message.chat.id, draft["token"], draft["revision"])
            draft = workflow.migrate(draft)
            if draft["stage"] == "editing":
                action = message.text.strip().casefold()
                if action in ("готово", "/done", "применить изменения"):
                    draft = await workflow.apply_edit(draft)
                    return await show_draft(message, draft, workflow)
                draft = workflow.collect_edit(draft, message.message_id, message.text)
                prefix = f"cd:{draft['token']}:{draft['revision']}:"
                return await output(message, "Текст правок принят. Можно отправить продолжение или применить изменения.", edit_rows(prefix))
            if draft["payload"].get("input_version", 0) >= 2 and draft["stage"] == "collecting":
                action = message.text.strip().casefold()
                if action in ("готово", "/done"):
                    await message.answer("Разбираю данные клиента и проверяю поля…")
                    draft = await workflow.prepare_text(draft)
                    return await show_draft(message, draft, workflow)
                if action == "отмена":
                    workflow.store.cancel(owner, message.chat.id, draft["token"], draft["revision"])
                    return await home(message, owner, workflow)
                draft = workflow.collect_text(draft, message.message_id, message.text)
                prefix = f"cd:{draft['token']}:{draft['revision']}:"
                return await output(message, "Текст принят. Можно отправить продолжение или нажать «Готово».",
                    [[("Готово", prefix + "ready")], [("❌ Отмена", prefix + "cancel")]])
            if draft["stage"] in ("review", "text_review"):
                await message.answer("Для исправления полей нажмите «Изменить данные» и отправьте исправленную форму.")
                return await show_draft(message, draft, workflow)
            draft = await workflow.input(draft, message.text)
            return await show_draft(message, draft, workflow)
        results = await asyncio.to_thread(workflow.customers.search, message.text)
        workflow.store.clear_input(owner, message.chat.id)
        token = workflow.store.view(owner, message.chat.id, "results", {"identifiers": [c["customer_id"] for c in results]})
        await show_results(message, owner, workflow, token)
    except Exception as error:
        await failure(message, owner, workflow, error)
