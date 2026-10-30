"""Telegram UX заказа: ввод → service → отображение; финансовых правил здесь нет."""
import asyncio
import logging
import re
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from keyboards.admin_menu import EXIT_ADMIN, NEW_ORDER, ORDERS, SECTIONS
from services.admin_access import allowed
from services.crm.customer_edit import format_customer_edit
from services.crm.customer_fields import CustomerError
from services.crm.customer_status import BLACKLIST, NEW
from services.crm.drafts import DraftError
from services.crm.order_fields import DETAIL_LABELS, ITEM_LABELS, form, totals
from services.crm.schema import ConflictError, SchemaError, UNAVAILABLE
from .admin_mode import InAdmin
from .customers import output, keyboard, profile, reference

router = Router(name="orders")
logger = logging.getLogger(__name__)
PAGE = 8


def rub(value):
    return f"{value:,} ₽".replace(",", " ") if type(value) is int else "—"


def catalog_button(product, selected):
    def short(value, limit):
        text = " ".join(str(value or "—").split())
        return text if len(text) <= limit else text[:limit - 1] + "…"
    size = str(product.get("size") or "").strip()
    if re.fullmatch(r"\d+(?:[.,]\d+)?", size):
        size += "см"
    prefix = "✅ " if selected else "⬜ "
    identifier, color, size = short(product["id"], 24), short(product.get("color"), 16), short(size, 20)
    price = rub(product.get("price"))
    name_limit = max(4, 100 - len(prefix + identifier + color + size + price) - 12)
    return prefix + " · ".join((identifier, short(product.get("name"), name_limit), color, size, price))


def catalog_screen(payload, prefix, page):
    groups, products = payload["catalog_groups"], payload["products"]
    entries = [(group_index, index) for group_index, group in enumerate(groups) for index in (group["indexes"] or [None])]
    check_page(page, len(entries))
    selected = set(payload.get("selected_products", []))
    lines = [f"Запросов: {len(groups)} · Товаров: {len(products)} · Выбрано: {len(selected)}",
             "Отметьте товары и нажмите «Добавить выбранные». Единственные совпадения уже отмечены."]
    rows, previous = [], None
    for group_index, index in entries[page * PAGE:(page + 1) * PAGE]:
        group = groups[group_index]
        if group_index != previous:
            title = group["query"][:160]
            lines.append(("🔎 " if group["indexes"] else "❌ Не найдено: ") + title)
            previous = group_index
        if index is not None:
            rows.append([(catalog_button(products[index], index in selected), prefix + f"toggle:{index}:{page}")])
    rows += navigation(prefix, "page", page, len(entries))
    if selected:
        rows.append([(f"✅ Добавить выбранные — {len(selected)}", prefix + "add_selected")])
    rows += [[("◀️ В корзину", prefix + "back")], [("❌ Отменить заказ", prefix + "cancel")]]
    return "\n\n".join(lines), rows


async def edit_form(message, text, rows):
    """Инструкция отдельно: форму можно целиком скопировать и отправить обратно."""
    await message.answer("Скопируйте форму ниже, исправьте и отправьте обратно. Сохраните все заголовки, "
                         "включая пустые поля; комментарий оставьте последним. Можно отправить несколько сообщений по порядку.", parse_mode=None)
    chunks, part = [], ""
    for line in text.split("\n"):
        if len(line.encode("utf-16-le")) > 7000:
            await message.answer_document(BufferedInputFile(text.encode("utf-8"), filename="order_fields.txt"))
            return await output(message, "Скопируйте форму из файла и отправьте исправленный текст.", rows)
        candidate = part + "\n" + line if part else line
        if len(candidate.encode("utf-16-le")) > 7000:
            chunks.append(part)
            part = line
        else:
            part = candidate
    chunks.append(part)
    for index, chunk in enumerate(chunks):
        await message.answer(chunk, parse_mode=None, reply_markup=keyboard(rows) if index == len(chunks) - 1 else None)


def permitted(owner, message, workflow):
    return bool(workflow and allowed(owner, message) and workflow.store.session(owner, message.chat.id)["mode"] == "admin")


async def home(message, owner, workflow):
    workflow.store.clear_input(owner, message.chat.id)
    await output(message, "📦 Заказы", [[("🔎 Найти заказ", "oc:find"), ("➕ Новый заказ", "oc:new")],
        [("📋 Все заказы", "oc:all")], [("◀️ Админка", "am:home")]])


def item_text(item, number):
    price = item.get("unit_price")
    total = item["quantity"] * price - item["discount"] if type(price) is int else None
    return (f"{number}. {item['name'] or 'Название не указано'}\n"
            f"{item.get('product_id') or 'Ручная позиция'}\n"
            f"Цвет: {item['color'] or '—'} · Размер: {item['size'] or '—'}\n"
            f"{item['quantity']} × {rub(price)} · Скидка: {rub(item['discount'])}\n"
            f"Итого: {rub(total)}\nКомментарий: {item['comment'] or '—'}")


def navigation(prefix, action, page, count):
    rows = []
    if page:
        rows.append(("⬅️", prefix + f"{action}:{page - 1}"))
    if (page + 1) * PAGE < count:
        rows.append(("➡️", prefix + f"{action}:{page + 1}"))
    return [rows] if rows else []


def check_page(page, count):
    if page < 0 or page > max(0, (count - 1) // PAGE):
        raise DraftError("Страница недоступна.")


async def show_results(message, owner, workflow, token, page=0):
    view = workflow.store.get_view(owner, message.chat.id, token)
    if view["action"] != "order_results":
        raise DraftError("Откройте поиск заказов заново.")
    identifiers = view["payload"]["identifiers"]
    check_page(page, len(identifiers))
    snapshot = await asyncio.to_thread(workflow.orders.snapshot)
    prefix = f"oc:{token}:"
    rows, lines = [], [f"Заказов: {len(identifiers)}"]
    for index in range(page * PAGE, min(len(identifiers), (page + 1) * PAGE)):
        order = snapshot.records["orders"].get(identifiers[index])
        if not order:
            raise CustomerError("Список заказов изменился. Повторите поиск.")
        customer = workflow.orders.customers.get(snapshot, order["customer_id"])
        label = f"{customer['name']} · {order['notebook'] or order['order_id']} · {rub(order['total'])}"
        lines.append(label)
        rows.append([(label[:100], prefix + f"pick:{index}")])
    rows += navigation(prefix, "page", page, len(identifiers))
    rows += [[("🔎 Найти заказ", "oc:find"), ("➕ Новый заказ", "oc:new")], [("◀️ Заказы", "oc:home")]]
    await output(message, "\n\n".join(lines), rows)


async def show_card(message, owner, workflow, identifier, *, section="card", page=0):
    card = await asyncio.to_thread(workflow.orders.card, identifier)
    order, customer = card["order"], card["customer"]
    token = workflow.store.view(owner, message.chat.id, "order_card", {"order_id": identifier})
    prefix = f"oc:{token}:"
    back = [[("◀️ Заказ", prefix + "open"), ("◀️ Заказы", "oc:home")], [("◀️ Админка", "am:home")]]
    if section in ("items", "history"):
        values = card[section]
        check_page(page, len(values))
        selected = values[page * PAGE:(page + 1) * PAGE]
        text = ("\n\n".join(item_text(item, page * PAGE + index + 1) for index, item in enumerate(selected))
                if section == "items" else "\n\n".join(
                    f"{event['at'].astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y %H:%M')} · {event['actor_name']}\n"
                    f"{event['action']}\n{event['new_value']}" for event in selected))
        return await output(message, ("📦 Товары заказа\n\n" if section == "items" else "🕓 История заказа\n\n") + (text or "Записей нет."),
                            navigation(prefix, section, page, len(values)) + back)
    text = (f"📦 {identifier}\nТетрадь: {order['notebook'] or '—'}\n\n{reference(customer)}\n\n"
            f"Статус: {order['status']}\nОплата: {order['payment_status'] or 'Оплата не настроена'}\n\n"
            f"Без скидок: {rub(order['subtotal'])}\nСкидка: {rub(order['discount'])}\nИтого: {rub(order['total'])}\n\n"
            f"Доп. номера заказа:\n{order['extra_phones'] or '—'}\n\nКомментарий менеджера:\n{order['comment']}")
    await output(message, text, [[("📦 Товары", prefix + "items:0"), ("🕓 История", prefix + "history:0")],
        [("👤 Клиент", prefix + "customer"), ("➕ Новый заказ", "oc:new")],
        [("◀️ Заказы", "oc:home"), ("◀️ Админка", "am:home")]])


async def show_draft(message, draft, workflow, *, page=0, intro=True, edit=False):
    if draft["stage"] == "catalog_results" and "catalog_groups" not in draft["payload"]:
        draft = await workflow.catalog_search(draft, draft["payload"].get("catalog_query", ""))
        page = 0
    if draft["stage"] in ("customer_candidates", "data_result") and not draft["payload"].get("customer_match"):
        # Уже открытый до обновления поиск также получает новый приоритет номера.
        if draft["payload"].get("customer_id") or draft["stage"] == "customer_candidates":
            draft = await workflow.find_customer(draft)
            page = 0
    payload, stage = draft["payload"], draft["stage"]
    prefix = f"od:{draft['token']}:{draft['revision']}:"
    cancel = [[("❌ Отменить заказ", prefix + "cancel")]]
    if stage == "complete":
        await message.answer("✅ Заказ оформлен. Оплата не настроена.")
        return await show_card(message, draft["owner"], workflow, payload["order_id"])
    if stage == "saving":
        return await output(message, "⚠️ Сохранение заказа не завершено.\nЧерновик сохранён. Не создавайте заказ повторно.",
            [[("🔄 Повторить сохранение", prefix + "save")], [("🏠 Админка", "am:home")]])
    if stage == "data":
        if intro:
            await message.answer("Пришлите данные заказа одним или несколькими сообщениями в любом порядке. "
                "Бот выделит клиента, тетрадь, дополнительные номера и комментарий; посторонние поля пропустит. "
                "Повторное указание поля заменит его значение. Когда закончите, нажмите «Готово».\n\n"
                "Например, отдельными сообщениями:\nКлиент: +79281234567\nКомментарий: кухня и стол\nТетрадь: 154", parse_mode=None)
        text = "Текущие данные:\n\n" + form(payload["details"], DETAIL_LABELS)
        text += f"\n\nСообщений сохранено: {len(payload.get('data_messages', []))}."
        if payload.get("data_error"):
            text += "\n\n" + payload["data_error"]
        elif payload.get("data_messages") and not payload.get("last_detail_fields"):
            text += "\n\nВ последнем сообщении поля заказа не найдены. Текст сохранён; можно отправить продолжение с подписями полей."
        text += "\n\nМожно добавить или исправить поля. Поиск клиента начнётся после «Готово»."
        return await output(message, text, [[("Готово", prefix + "ready")]] + cancel)
    if stage in ("data_result", "customer_candidates", "customer_guarantor"):
        if stage == "data_result":
            customer = payload["customer"]
            text = reference(customer) if payload.get("customer_id") else f"Новый клиент:\n{customer['name']}\n{customer['phone']}"
            if payload.get("customer_match") == "additional_phone":
                text += "\n\nСовпадение по дополнительному телефону"
            text += "\n\n" + form(payload["details"], DETAIL_LABELS)
            blocked = customer.get("status") == BLACKLIST
            if blocked:
                text += "\n\n🔴 Клиент в чёрном списке. Новый заказ запрещён до снятия статуса через карточку клиента."
            rows = [] if blocked else [[("📦 Добавить товары", prefix + "cart")]]
            if not payload.get("customer_id"):
                rows.append([("✏️ Данные нового клиента", prefix + "edit_customer")])
            return await output(message, text, rows + [[("✏️ Данные заказа / другой клиент", prefix + "details")]] + cancel)
        identifiers = payload.get("guarantors" if stage == "customer_guarantor" else "candidates", [])
        check_page(page, len(identifiers))
        snapshot = await asyncio.to_thread(workflow.orders.snapshot)
        rows = []
        for index in range(page * PAGE, min(len(identifiers), (page + 1) * PAGE)):
            customer = workflow.orders.customers.get(snapshot, identifiers[index])
            rows.append([(f"{customer['name']} · {customer['phone']}"[:100], prefix + f"{'guarantor' if stage == 'customer_guarantor' else 'customer'}:{index}")])
        rows += navigation(prefix, "page", page, len(identifiers))
        if stage == "customer_guarantor":
            text = "Выберите поручителя нового клиента:"
            rows += [[("✏️ Исправить клиента", prefix + "edit_customer")]]
        else:
            text = "Выберите клиента:" if identifiers else "Клиент не найден. Уточните поиск или добавьте нового."
            if identifiers and payload.get("customer_match") == "additional_phone":
                text = "Совпадение по дополнительному телефону\nНомер: " + payload["details"]["customer_query"] + "\n\n" + text
            rows += [[("➕ Создать клиента", prefix + "new_customer")], [("🔎 Другой поиск", prefix + "details")]]
        return await output(message, text, rows + cancel)
    if stage in ("customer_input", "manual", "customer_edit", "item_edit"):
        editing = stage in ("customer_edit", "item_edit")
        rows = [[("Применить изменения" if editing else "Готово", prefix + "ready")],
                [("Назад без изменений" if editing else "Отменить добавление", prefix + "back")]] + cancel
        if stage == "customer_edit":
            text = format_customer_edit(
                payload["new_customer"], pending_guarantor=payload.get("pending_guarantor", ""))
            return await edit_form(message, text, rows)
        elif stage == "item_edit":
            group, index = payload["edit_target"]
            return await edit_form(message, form(payload[group][index], ITEM_LABELS), rows)
        elif stage == "customer_input":
            text = ("Пришлите данные нового клиента одним или несколькими сообщениями, затем нажмите «Готово».\n"
                    "Обязательны ФИО и основной телефон. Можно добавить дату рождения, паспорт, адреса и поручителя.\n"
                    f"Телефон из поиска: {payload['new_customer'].get('phone') or '—'}")
        else:
            text = ("Пришлите одну или несколько ручных позиций текстом, затем нажмите «Готово». "
                    "Укажите название, количество, цену за единицу, скидку в рублях и комментарий каждой позиции.\n\n"
                    "Например: стол заказной белый 120×80, 1 шт, цена 18000, скидка 1000, "
                    "комментарий: изготовление по размерам клиента.")
        return await output(message, text, rows)
    if stage == "customer_preview":
        guarantor = None
        if payload["new_customer"].get("guarantor_id"):
            snapshot = await asyncio.to_thread(workflow.orders.snapshot)
            guarantor = workflow.orders.customers.get(snapshot, payload["new_customer"]["guarantor_id"])
        text = "Проверьте нового клиента\n\n" + profile(payload["new_customer"], NEW, guarantor)
        text += "\n\nКлиент будет создан вместе с заказом после финального подтверждения."
        if payload.get("customer_error"):
            text += "\n\n" + payload["customer_error"]
        if payload.get("customer_warnings"):
            text += "\n\n" + "\n".join(payload["customer_warnings"])
        return await output(message, text, [[("✅ Использовать клиента", prefix + "accept_customer")],
            [("✏️ Изменить данные", prefix + "edit_customer")], [("Назад без создания клиента", prefix + "back")]] + cancel)
    if stage in ("cart", "manual_preview"):
        group = "items" if stage == "cart" else "pending_items"
        items = payload.get(group, [])
        check_page(page, len(items))
        rows, lines = [], ["📦 Товары заказа" if stage == "cart" else "Проверьте ручные позиции"]
        for index in range(page * PAGE, min(len(items), (page + 1) * PAGE)):
            lines.append(item_text(items[index], index + 1))
            rows.append([(f"✏️ {index + 1}. {items[index]['name'] or 'Заполнить'}"[:100], prefix + f"edit:{group}:{index}"),
                         (f"🗑 {index + 1}", prefix + f"remove:{group}:{index}")])
        try:
            amounts = totals(items)
            lines.append(f"Без скидок: {rub(amounts['subtotal'])}\nСкидка: {rub(amounts['discount'])}\nИтого: {rub(amounts['total'])}")
        except CustomerError as error:
            lines.append(str(error))
        rows += navigation(prefix, "page", page, len(items))
        if stage == "cart":
            rows += [[("🔎 Из каталога", prefix + "catalog"), ("✍️ Вручную", prefix + "manual")],
                     [("➡️ Проверить заказ", prefix + "review")], [("◀️ Данные заказа", prefix + "details")]]
        else:
            rows += [[("✅ Добавить позиции", prefix + "accept_items")], [("Отказаться от добавления", prefix + "back")]]
        return await output(message, "\n\n".join(lines), rows + cancel)
    if stage in ("catalog", "catalog_results"):
        if stage == "catalog_results":
            text, rows = catalog_screen(payload, prefix, page)
            if edit:
                try:
                    return await message.edit_text(text, parse_mode=None, reply_markup=keyboard(rows))
                except TelegramBadRequest as error:
                    if "message is not modified" not in str(error).casefold():
                        raise
                    return
            return await output(message, text, rows)
        text = ("Введите ID, название или поисковый запрос. Можно отправить несколько запросов — каждый с новой строки; "
                "список ID также можно разделять запятыми.\n\n"
                "Например:\nMIC00077, MIC00002\nстул сканди зелёный\nшкаф 6 дв\n\n"
                "Бот покажет результаты для каждого запроса и предложит добавить выбранные товары вместе.")
        return await output(message, text, [[("◀️ В корзину", prefix + "back")]] + cancel)
    if stage == "review":
        customer, amounts = payload["customer"], payload["amounts"]
        text = (f"Проверьте заказ\n\nКлиент: {customer['name']}\nТелефон: {customer['phone']}\n"
            f"{'Новый клиент будет создан вместе с заказом.' if not payload.get('customer_id') else ''}\n\n"
            f"Тетрадь: {payload['details'].get('notebook') or '—'}\nДоп номера: {payload['details'].get('extra_phones') or '—'}\n\n"
            f"Позиций: {len(payload['items'])}\nБез скидок: {rub(amounts['subtotal'])}\n"
            f"Скидка: {rub(amounts['discount'])}\nИтого: {rub(amounts['total'])}\n\nОплата не настроена\n\n"
            f"Комментарий менеджера:\n{payload['details']['comment']}")
        return await output(message, text, [[("✅ ОФОРМИТЬ ЗАКАЗ", prefix + "save")],
            [("✏️ Данные заказа", prefix + "details"), ("📦 Товары", prefix + "cart")],
            [("🔄 Обновить проверку", prefix + "review")]] + cancel)
    raise DraftError("Продолжите актуальный черновик заказа через админку.")


async def failure(message, owner, workflow, error):
    text = str(error) if isinstance(error, (CustomerError, DraftError, ConflictError)) else UNAVAILABLE if isinstance(error, SchemaError) else "Действие не завершено. Черновик сохранён; повторите позже."
    if not isinstance(error, (CustomerError, DraftError, ConflictError, SchemaError)):
        logger.warning("Сценарий заказа недоступен (%s)", type(error).__name__)
    await message.answer(text, parse_mode=None)
    draft = workflow.store.active(owner, message.chat.id)
    if draft and draft["kind"] == "create_order":
        try:
            await show_draft(message, draft, workflow, intro=False)
        except Exception as display_error:
            logger.warning("Не удалось показать черновик заказа (%s)", type(display_error).__name__)


@router.message(F.text == NEW_ORDER, InAdmin())
async def new_order(message: Message, order_workflow=None):
    if order_workflow is None:
        return await message.answer("Раздел заказов временно недоступен.")
    try:
        draft = await order_workflow.start(message.from_user.id, message.chat.id, message.from_user.full_name)
        await show_draft(message, draft, order_workflow)
    except Exception as error:
        await failure(message, message.from_user.id, order_workflow, error)


@router.message(F.text == ORDERS, InAdmin())
async def orders_home(message: Message, order_workflow=None):
    if order_workflow is None:
        return await message.answer("Раздел заказов временно недоступен.")
    await home(message, message.from_user.id, order_workflow)


@router.callback_query(F.data.startswith("oc:"))
async def navigate(callback: CallbackQuery, order_workflow=None, customer_workflow=None):
    owner, message, workflow = callback.from_user.id, callback.message, order_workflow
    if not permitted(owner, message, workflow):
        return await callback.answer("Доступно администратору в личном чате через админку.", show_alert=True)
    await callback.answer()
    try:
        parts = callback.data.split(":")
        action = parts[1]
        workflow.store.clear_input(owner, message.chat.id)
        if len(parts) == 2:
            if action == "home":
                return await home(message, owner, workflow)
            if action == "new":
                return await show_draft(message, await workflow.start(owner, message.chat.id, callback.from_user.full_name), workflow)
            if action == "find":
                workflow.store.view(owner, message.chat.id, "order_search", input_mode=True)
                return await output(message, "Введите ID заказа, тетрадь, ФИО или любой телефон клиента/заказа.", [[("◀️ Заказы", "oc:home")]])
            if action == "all":
                orders = await asyncio.to_thread(workflow.orders.search)
                token = workflow.store.view(owner, message.chat.id, "order_results", {"identifiers": [order["order_id"] for order in orders]})
                return await show_results(message, owner, workflow, token)
        view = workflow.store.get_view(owner, message.chat.id, parts[1])
        action = parts[2]
        if view["action"] == "order_results":
            index = int(parts[3])
            if action == "page":
                return await show_results(message, owner, workflow, view["token"], index)
            if action != "pick" or not 0 <= index < len(view["payload"]["identifiers"]):
                raise DraftError("Выберите заказ из списка.")
            return await show_card(message, owner, workflow, view["payload"]["identifiers"][index])
        if view["action"] != "order_card":
            raise DraftError("Откройте карточку заказа заново.")
        identifier = view["payload"]["order_id"]
        if action == "customer" and customer_workflow:
            from .customers import show_card as customer_card
            card = await asyncio.to_thread(workflow.orders.card, identifier)
            return await customer_card(message, owner, customer_workflow, card["customer"]["customer_id"])
        if action not in ("open", "items", "history"):
            raise DraftError("Неизвестная кнопка заказа.")
        await show_card(message, owner, workflow, identifier, section="card" if action == "open" else action,
                        page=int(parts[3]) if len(parts) == 4 else 0)
    except Exception as error:
        await failure(message, owner, workflow, error)


@router.callback_query(F.data.startswith("od:"))
async def draft_action(callback: CallbackQuery, order_workflow=None):
    owner, message, workflow = callback.from_user.id, callback.message, order_workflow
    if not permitted(owner, message, workflow):
        return await callback.answer("Доступно администратору в личном чате через админку.", show_alert=True)
    await callback.answer()
    try:
        _, token, revision, action, *arguments = callback.data.split(":")
        draft = workflow.current(owner, message.chat.id, token, int(revision), replay=action == "save")
        if action == "save":
            draft = await workflow.commit(draft)
        elif action == "cancel":
            workflow.store.cancel(owner, message.chat.id, token, draft["revision"])
            await message.answer("Создание заказа отменено.")
            return await home(message, owner, workflow)
        elif action == "details":
            draft = workflow.change_details(draft)
        elif action == "find_customer":
            draft = await workflow.ready(draft) if draft["stage"] == "data" else await workflow.find_customer(draft)
        elif action == "customer":
            draft = await workflow.choose_customer(draft, int(arguments[0]))
        elif action == "new_customer":
            draft = workflow.begin_customer(draft)
        elif action == "edit_customer":
            draft = workflow.edit_customer(draft)
        elif action == "accept_customer":
            draft = await workflow.accept_customer(draft)
        elif action == "guarantor":
            draft = await workflow.choose_guarantor(draft, int(arguments[0]))
        elif action == "cart":
            draft = await workflow.cart(draft)
        elif action in ("manual", "catalog"):
            draft = workflow.begin_add(draft, action)
        elif action == "product":
            draft = await workflow.add_catalog(draft, int(arguments[0]))
        elif action == "toggle":
            draft = workflow.toggle_product(draft, int(arguments[0]))
            return await show_draft(message, draft, workflow, page=int(arguments[1]), edit=True)
        elif action == "add_selected":
            draft = await workflow.add_selected(draft)
        elif action == "edit":
            draft = workflow.edit_item(draft, arguments[0], int(arguments[1]))
        elif action == "remove":
            draft = workflow.remove_item(draft, arguments[0], int(arguments[1]))
        elif action == "ready":
            await message.answer("Проверяю данные…")
            draft = await workflow.ready(draft)
        elif action == "accept_items":
            draft = workflow.accept_items(draft)
        elif action == "back":
            draft = workflow.back(draft)
        elif action == "review":
            draft = await workflow.review(draft)
        elif action == "page":
            return await show_draft(message, draft, workflow, page=int(arguments[0]), edit=draft["stage"] == "catalog_results")
        else:
            raise DraftError("Неизвестная кнопка черновика.")
        await show_draft(message, draft, workflow)
    except Exception as error:
        await failure(message, owner, workflow, error)


class OrderInput(Filter):
    async def __call__(self, message: Message, order_workflow=None):
        if message.text in SECTIONS or message.text in (EXIT_ADMIN, "🛠 Админка", "🏠 Главное меню"):
            return False
        if not message.from_user or not permitted(message.from_user.id, message, order_workflow):
            return False
        draft = order_workflow.store.active(message.from_user.id, message.chat.id)
        selected = order_workflow.store.input(message.from_user.id, message.chat.id)
        return bool(draft and draft["kind"] == "create_order" or selected and selected["action"] == "order_search")


@router.message(OrderInput())
async def input_message(message: Message, order_workflow):
    workflow, owner = order_workflow, message.from_user.id
    try:
        draft = workflow.store.active(owner, message.chat.id)
        if message.text == "/cancel":
            if draft:
                workflow.store.cancel(owner, message.chat.id, draft["token"], draft["revision"])
            return await home(message, owner, workflow)
        if not message.text:
            return await message.answer("Пришлите данные заказа текстом. Фото и документы пока не обрабатываются.")
        if not draft:
            orders = await asyncio.to_thread(workflow.orders.search, message.text)
            workflow.store.clear_input(owner, message.chat.id)
            token = workflow.store.view(owner, message.chat.id, "order_results", {"identifiers": [order["order_id"] for order in orders]})
            return await show_results(message, owner, workflow, token)
        draft = workflow.current(owner, message.chat.id, draft["token"], draft["revision"])
        stage = draft["stage"]
        if stage == "data":
            if message.text.strip().casefold() in ("готово", "/done"):
                draft = await workflow.ready(draft)
            else:
                draft = workflow.collect_details(draft, message.message_id, message.text)
            return await show_draft(message, draft, workflow, intro=False)
        elif stage in ("catalog", "catalog_results"):
            draft = await workflow.catalog_search(draft, message.text)
        elif stage in ("manual", "customer_input", "customer_edit", "item_edit"):
            if message.text.strip().casefold() in ("готово", "/done", "применить изменения"):
                draft = await workflow.ready(draft)
            else:
                draft = workflow.collect(draft, message.message_id, message.text)
                prefix = f"od:{draft['token']}:{draft['revision']}:"
                return await output(message, "Текст принят. Можно отправить продолжение или применить данные.",
                    [[("Применить изменения" if stage.endswith("edit") else "Готово", prefix + "ready")],
                     [("Назад без изменений" if stage.endswith("edit") else "Отменить добавление", prefix + "back")],
                     [("❌ Отменить заказ", prefix + "cancel")]])
        else:
            await message.answer("Используйте кнопки заказа для изменения данных.")
        await show_draft(message, draft, workflow)
    except Exception as error:
        await failure(message, owner, workflow, error)
