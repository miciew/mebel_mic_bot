"""Кнопки уточнения текущего поиска без повторного разбора исходного текста."""
import asyncio
from copy import deepcopy
import secrets

from aiogram import F, Router
from aiogram.filters import Filter
from aiogram.types import CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.main_menu import REFINE_SEARCH, LEGACY_REFINE_SEARCH
from services.catalog import get_catalog
from services.conversation import get_session, clear_current_question, save_retry_context, set_search_results
from services.search_refinement import BUDGETS, FIELDS, PANEL_FIELDS, changed_query, facet_options, parse_budget
from services.unified_search import execute_search
from services.voice_commands import requested_screen

router = Router(name="search_refinement")
PAGE_SIZE = 8
BUDGET_PROMPT = "💰 Бюджет поиска"
MODEL_PROMPT = "🏷 Модель поиска"


def personal(message, owner):
    return isinstance(message, Message) and message.chat.type == "private" and message.chat.id == owner


def fresh_state(session):
    state = {"token": secrets.token_hex(6), "revision": session.get("search_revision", 0),
             "query": deepcopy(session["query"])}
    session["refinement"] = state
    return state


def current_state(session, token):
    state = (session or {}).get("refinement")
    if (not state or state["token"] != token or state["revision"] != session.get("search_revision", 0)
            or state["query"] != session["query"]):
        raise ValueError(f"Условия поиска изменились. Откройте «{REFINE_SEARCH}» заново.")
    if any(session.get(key) for key in ("pending_dimensions", "pending_unified_dimensions", "pending_name_choice")):
        raise ValueError("Сначала ответьте на уточняющий вопрос бота или начните новый поиск.")
    return state


def button(text, state, action):
    return InlineKeyboardButton(text=text, callback_data=f"rf:{state['token']}:{action}")


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def offer_refinement(message, owner=None):
    owner = message.from_user.id if owner is None else owner
    session = get_session(owner)
    if not personal(message, owner) or not session or not session.get("query"):
        return
    state = fresh_state(session)
    query = session["query"]
    budget = " · ".join(part for part in (
        f"от {query['min_price']:g}" if query.get("min_price") is not None else "",
        f"до {query['max_price']:g}" if query.get("max_price") is not None else "",
    ) if part) or "любой"
    labels = {"name": query.get("name") or "любая",
              "sub_category": query.get("sub_category") or query.get("subcategory") or "любая",
              "color": query.get("color") or "любой", "budget": budget}
    rows = [[button(f"{FIELDS[field]}: {str(labels[field])[:48]}", state, f"open:{field}") for field in fields]
            for fields in PANEL_FIELDS]
    rows.extend([
        [button("🧹 Снять фильтры", state, "reset"), button("📋 Показать варианты", state, "show")],
        [InlineKeyboardButton(text="🔄 Новый поиск", callback_data="product:new_search"),
         InlineKeyboardButton(text="🏠 Главное меню", callback_data="product:menu")],
    ])
    await message.answer("⚙️ Изменение поиска\nВыберите условие, которое хотите изменить. "
                         "Остальные условия сохраняются.", parse_mode=None, reply_markup=markup(rows))


async def show_options(message, owner, field, page=0):
    session = get_session(owner)
    original_query = deepcopy(session["query"])
    revision = session.get("search_revision", 0)
    if field not in FIELDS:
        raise ValueError("Неизвестный фильтр.")
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        raise ValueError("Каталог временно недоступен. Условия поиска сохранены.")
    if field == "name":
        state = fresh_state(session)
        state["field"], state["choices"] = "name", [None]
        sent = await message.answer(MODEL_PROMPT + "\nПришлите название модели следующим сообщением.\n"
                                    "Например: Марсель. Остальные условия сохранятся.\n"
                                    "Чтобы убрать ограничение по модели, нажмите «Любая модель».",
                                    parse_mode=None, reply_markup=markup([
                                        [button("Любая модель", state, "pick:name:0")],
                                        [button("↩️ К условиям поиска", state, "home")],
                                    ]))
        state["model_prompt"] = sent.message_id
        return
    if field in ("sub_category", "color"):
        values = await asyncio.to_thread(facet_options, catalog, original_query, field)
        choices = [None, *values]
        labels = ["Любая подкатегория" if field == "sub_category" else "Любой цвет", *values]
    elif field == "budget":
        choices = [None, *((None, amount) for amount in BUDGETS)]
        labels = ["Любой бюджет", *(f"До {amount:,} ₽".replace(",", " ") for amount in BUDGETS)]
    # Не устанавливаем панель для запроса, который успел измениться во время чтения каталога.
    if (get_session(owner) is not session or session.get("search_revision", 0) != revision
            or session["query"] != original_query):
        return
    state = fresh_state(session)
    state["field"], state["choices"] = field, choices
    pages = max(1, (len(choices) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    rows = [[button(labels[index][:100], state, f"pick:{field}:{index}")]
            for index in range(page * PAGE_SIZE, min((page + 1) * PAGE_SIZE, len(choices)))]
    nav = []
    if page:
        nav.append(button("⬅️ Назад", state, f"page:{field}:{page - 1}"))
    if page + 1 < pages:
        nav.append(button("Далее ➡️", state, f"page:{field}:{page + 1}"))
    if nav:
        rows.append(nav)
    if field == "budget":
        rows.append([button("✏️ Свой бюджет", state, "custom")])
    rows.append([button("↩️ К условиям поиска", state, "home")])
    await message.answer(f"{FIELDS[field]} · Страница {page + 1}/{pages}\n"
                         "Выберите новое значение или снимите это условие.", parse_mode=None, reply_markup=markup(rows))


async def ask_budget(message, owner):
    session = get_session(owner)
    state = fresh_state(session)
    sent = await message.answer(BUDGET_PROMPT + "\nОтветьте на это сообщение суммой или диапазоном.\n"
                                "Например: до 60000, от 30000 до 60000, от 50 тыс.\n"
                                f"Для отмены нажмите «{REFINE_SEARCH}».",
                                reply_markup=ForceReply(force_reply=True, selective=True,
                                                        input_field_placeholder="до 60000 / от 30000 до 60000"))
    state["budget_prompt"] = sent.message_id


async def apply_refinement(message, owner, query, photo_search):
    session = get_session(owner)
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        raise ValueError("Каталог временно недоступен. Условия поиска сохранены.")
    if query.get("photo") and photo_search is None:
        raise ValueError("Поиск по фото сейчас недоступен. Условия поиска сохранены.")
    save_retry_context(owner)
    session["query"] = query
    session["search_revision"] = session.get("search_revision", 0) + 1
    session.pop("refinement", None)
    session["search_mode"] = "unified"
    session["keyboard_question"] = None
    clear_current_question(owner)
    set_search_results(owner, [])
    if query.get("photo"):
        from handlers.photo_search import search_photo
        await search_photo(message, photo_search, reuse_photo=True, user_id=owner)
    else:
        from handlers.unified_search import present_results
        result = execute_search(catalog, query)
        await present_results(message, result, user_id=owner)


@router.message(F.text.in_({REFINE_SEARCH, LEGACY_REFINE_SEARCH}))
async def open_refinement(message: Message):
    if not message.from_user:
        return
    owner = message.from_user.id
    if not personal(message, owner):
        await message.answer("Изменение поиска доступно в личном чате с ботом.")
        return
    session = get_session(owner)
    if not session or not session.get("query"):
        await message.answer("Сначала укажите категорию, модель, артикул или отправьте фотографию.")
        return
    await offer_refinement(message, owner)


class ModelReply(Filter):
    async def __call__(self, message: Message):
        text = message.text or ""
        if (not message.from_user or not personal(message, message.from_user.id) or not text
                or text.startswith("/") or requested_screen(text) is not None or text.startswith("⬅")):
            return False
        reply = message.reply_to_message
        if (reply and reply.from_user and reply.from_user.id == message.bot.id
                and (reply.text or "").startswith(MODEL_PROMPT)):
            return True
        session = get_session(message.from_user.id)
        state = (session or {}).get("refinement", {})
        try:
            current_state(session, state.get("token"))
        except ValueError:
            return False
        return state.get("field") == "name" and bool(state.get("model_prompt"))


@router.message(ModelReply())
async def model_reply(message: Message, photo_search=None):
    owner = message.from_user.id
    session = get_session(owner)
    state = (session or {}).get("refinement", {})
    try:
        current_state(session, state.get("token"))
        if state.get("field") != "name" or not state.get("model_prompt"):
            raise ValueError(f"Запрос модели устарел. Откройте «{REFINE_SEARCH}» заново.")
        if message.reply_to_message and state["model_prompt"] != message.reply_to_message.message_id:
            raise ValueError(f"Запрос модели устарел. Откройте «{REFINE_SEARCH}» заново.")
        query = changed_query(session["query"], "name", message.text)
        await apply_refinement(message, owner, query, photo_search)
    except (ValueError, TypeError) as error:
        await message.answer(str(error), parse_mode=None)


class BudgetReply(Filter):
    async def __call__(self, message: Message):
        reply = message.reply_to_message
        return bool(message.from_user and personal(message, message.from_user.id) and reply and reply.from_user
                    and reply.from_user.id == message.bot.id and (reply.text or "").startswith(BUDGET_PROMPT)
                    and not (message.text or "").startswith("/"))


@router.message(BudgetReply())
async def budget_reply(message: Message, photo_search=None):
    owner = message.from_user.id
    session = get_session(owner)
    state = (session or {}).get("refinement", {})
    try:
        current_state(session, state.get("token"))
        if state.get("budget_prompt") != message.reply_to_message.message_id:
            raise ValueError(f"Запрос бюджета устарел. Откройте «{REFINE_SEARCH}» заново.")
    except ValueError as error:
        await message.answer(str(error), parse_mode=None)
        return
    try:
        budget = parse_budget(message.text)
    except (ValueError, TypeError):
        await message.answer("Не удалось распознать бюджет. Укажите неотрицательную сумму или диапазон "
                             "с нижней границей не больше верхней.")
        await ask_budget(message, owner)
        return
    try:
        await apply_refinement(message, owner, changed_query(session["query"], "budget", budget), photo_search)
    except ValueError as error:
        await message.answer(str(error), parse_mode=None)


@router.callback_query(F.data.startswith("rf:"))
async def refine_callback(callback: CallbackQuery, photo_search=None):
    owner, message = callback.from_user.id, callback.message
    if not personal(message, owner):
        await callback.answer("Доступно только в своём личном чате", show_alert=True)
        return
    parts = callback.data.split(":")
    session = get_session(owner)
    try:
        if len(parts) < 3:
            raise ValueError(f"Кнопка устарела. Откройте «{REFINE_SEARCH}» заново.")
        state = current_state(session, parts[1])
    except ValueError as error:
        await callback.answer(str(error), show_alert=True)
        return
    await callback.answer()
    action = parts[2]
    try:
        if get_session(owner) is not session:
            raise ValueError("Этот поиск уже завершён. Начните новый поиск.")
        state = current_state(session, parts[1])
        if action == "home" and len(parts) == 3:
            await offer_refinement(message, owner)
        elif action in ("open", "page") and len(parts) == (4 if action == "open" else 5):
            await show_options(message, owner, parts[3], int(parts[4]) if action == "page" else 0)
        elif action == "custom" and len(parts) == 3:
            await ask_budget(message, owner)
        elif action in ("show", "reset") and len(parts) == 3:
            query = changed_query(session["query"], "reset") if action == "reset" else deepcopy(session["query"])
            await apply_refinement(message, owner, query, photo_search)
        elif action == "pick" and len(parts) == 5:
            field, index = parts[3], int(parts[4])
            if state.get("field") != field or not 0 <= index < len(state.get("choices", [])):
                raise ValueError("Вариант устарел. Откройте список условий заново.")
            value = state["choices"][index]
            if value is not None and field in ("sub_category", "color"):
                catalog = get_catalog()
                if catalog is None or catalog.empty:
                    raise ValueError("Каталог временно недоступен. Условия поиска сохранены.")
                if value not in facet_options(catalog, session["query"], field):
                    raise ValueError("Ассортимент изменился. Откройте список условий заново.")
            await apply_refinement(message, owner, changed_query(session["query"], field, value), photo_search)
        else:
            raise ValueError(f"Неизвестная кнопка. Откройте «{REFINE_SEARCH}» заново.")
    except (ValueError, TypeError) as error:
        await message.answer(str(error), parse_mode=None)
