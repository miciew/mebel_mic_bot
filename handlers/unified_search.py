"""Единый вход: описание, модель, ID, фото и последующие уточнения."""
import asyncio
import re
import secrets
from copy import deepcopy
from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.formatting import Text, Bold, BlockQuote, Italic

from keyboards.dynamic import make_keyboard, RETRY_ANSWER, RESTART_SEARCH
from keyboards.main_menu import search_menu, SHOW_RESULTS, NEW_SEARCH
from services.catalog import get_catalog
from services.conversation import (
    create_session, clear_session, update_query, clear_current_question, get_session,
    save_retry_context, restore_retry_context, set_search_results,
    add_question_history, set_current_question,
)
from services.dimensions import parse_dimension_constraints, dimension_clarification, resolve_dimension_clarification
from services.formatter import format_search_summary
from services.publication_media import split_text
from services.query_parser import normalize_dimension_query
from services.unified_search import parse_search_request, candidate_catalog, execute_search, SearchRequest
from services.waiting import start_search_progress, search_stage, search_is_current

router = Router(name="model_correction")


async def offer_model_correction(message, owner):
    from services.unified_search import model_suggestions
    session = get_session(owner)
    if not session:
        return
    query = deepcopy(session["query"])
    choices = model_suggestions(get_catalog(), query)
    if not choices:
        return
    token = secrets.token_hex(6)
    session["model_correction"] = {"token": token, "query": query,
                                   "revision": session.get("search_revision", 0), "choices": choices}
    rows = [[InlineKeyboardButton(text=f"Искать: {name[:80]}", callback_data=f"mc:{token}:{index}")]
            for index, name in enumerate(choices)]
    await message.answer("Возможно, вы искали: " + ", ".join(f"«{name}»" for name in choices)
                         + "?\nНажмите на название, чтобы исправить модель. Остальные условия сохранятся.",
                         parse_mode=None, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("mc:"))
async def correct_model(callback: CallbackQuery, photo_search=None):
    from services.unified_search import model_suggestions
    owner, message = callback.from_user.id, callback.message
    if not message or message.chat.type != "private" or message.chat.id != owner:
        await callback.answer("Откройте поиск в личном чате", show_alert=True)
        return
    session = get_session(owner)
    state = (session or {}).get("model_correction")
    try:
        _, token, index = callback.data.split(":")
        if (not state or state["token"] != token or state["query"] != session["query"]
                or state["revision"] != session.get("search_revision", 0)):
            raise ValueError("Предложение устарело. Выполните поиск заново.")
        index = int(index)
        if not 0 <= index < len(state["choices"]):
            raise ValueError("Предложение недоступно")
        name = state["choices"][index]
        if name not in model_suggestions(get_catalog(), state["query"]):
            raise ValueError("Ассортимент изменился. Выполните поиск заново.")
    except (ValueError, TypeError) as error:
        await callback.answer(str(error), show_alert=True)
        return
    # Одно подтверждение: повторное нажатие не запускает вторую выдачу.
    session.pop("model_correction", None)
    await callback.answer()
    if (get_session(owner) is not session or session["query"] != state["query"]
            or session.get("search_revision", 0) != state["revision"]):
        return
    from handlers.search_refinement import apply_refinement
    try:
        await apply_refinement(message, owner, dict(state["query"], name=name), photo_search)
    except ValueError as error:
        await message.answer(str(error), parse_mode=None)


async def begin_search(message, *, user_id=None):
    user_id = message.from_user.id if user_id is None else user_id
    clear_session(user_id)
    session = create_session(user_id)
    session["search_mode"] = "unified"
    catalog = get_catalog()
    if catalog is None or catalog.empty:
        await message.answer("Каталог временно недоступен. Попробуйте позже.", reply_markup=search_menu)
        return
    from services.search import get_next_question
    question = get_next_question({})
    if question and question["field"] == "category":
        session["current_question_data"] = question
        set_current_question(user_id, "category")
        add_question_history(user_id, "category")
    text = Text(
        "Расскажите голосом или напишите, какую мебель ищете. \n"
        "Укажите ", Bold("модель или артикул либо отправьте фотографию.\n"),
        "Можно сразу добавить ", Italic(Bold("цвет, бюджет и размеры")), ".\n\n",
        "Например:\n",
        BlockQuote(
            "➖ кухня Анна белая длиной от 2 до 2,5 метров\n"
            "➖ прямая кухня цвет сатин до 150 тыс\n"
            "➖ угловая кухня белая длина от 4 до 5 метров, ширина от 1,5 до 2 метров\n"
            "➖ диван до 60000\n"
            "➖ MIC00060, MIC00070, MIC000619"
        ),
        "\n\n",
        "Для пошагового подбора напишите категорию: например,\n",
        BlockQuote("➖ диван\n➖ кухня\n➖ кровать\n➖ шкаф и так далее\n"),
    )
    await message.answer(
        text.as_markdown(),
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=search_menu,
    )


async def present_results(message, result, *, user_id=None):
    from handlers.dialog import send_product
    user_id = message.from_user.id if user_id is None else user_id
    session = create_session(user_id)
    clear_current_question(user_id)
    session["keyboard_question"] = None
    session["awaiting_no_results_action"] = not bool(result.products)
    set_search_results(user_id, result.products)
    text = format_search_summary(session["query"], len(result.products))
    if result.missing_model:
        text = f"Модель «{result.missing_model}» не найдена в каталоге.\n\n" + text
    if result.missing:
        text += "\nНе найдены ID: " + ", ".join(result.missing)
    if result.ambiguous:
        text += "\nВ каталоге несколько товаров с одинаковым ID: " + ", ".join(result.ambiguous) + ". Обратитесь к менеджеру для уточнения."
    text += "\n\nМожно изменить условия или начать новый поиск."
    for part in split_text(text):
        await message.answer(part, parse_mode=None, reply_markup=search_menu)
    if not result.products:
        from services.product_similar import return_button
        from aiogram.types import InlineKeyboardMarkup
        back = return_button(session)
        if back:
            await message.answer("Можно вернуться к исходному товару.",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=[[back]]))
    if not result.products and not result.missing_model and session["query"].get("similar_mode") != "visual":
        from handlers.search_explanation import offer_empty_search
        await offer_empty_search(message, user_id)
    if result.products:
        await send_product(message, result.products[0], index=0, total=len(result.products), user_id=user_id)
    elif result.missing_model:
        await offer_model_correction(message, user_id)


async def handle_text(message: Message, photo_search=None, *, text_override=None, request_override=None):
    from handlers.dialog import dialog, send_question, normalize_answer
    text = (message.text if text_override is None else text_override) or ""
    text = text.strip()
    user_id = message.from_user.id
    session = create_session(user_id)
    # Подсказка со старой клавиатуры действует только на первый ввод.
    legacy_hint = session.get("search_mode")
    session["search_mode"] = "unified"
    if text in (NEW_SEARCH, RESTART_SEARCH, "🔄 Начать заново"):
        await begin_search(message)
        return
    if not text or text.startswith("/"):
        await dialog(message)
        return
    if session["query"].get("ids") and not re.search(r"\w", text):
        set_search_results(user_id, [])
        await message.answer("Введите хотя бы один ID товара, например: MIC00069.", reply_markup=search_menu)
        return
    pending_choice = session.get("pending_name_choice")
    if pending_choice:
        if text in pending_choice["choices"]:
            request = pending_choice["request"]
            if text == pending_choice["choices"][0]:
                request.params.pop("name", None)
            else:
                request.params.pop("category", None)
            request.ambiguous_name = False
            session.pop("pending_name_choice", None)
            await handle_text(message, photo_search, request_override=request)
            return
        # Полноценный новый запрос также может заменить неоднозначный.
        session.pop("pending_name_choice", None)
    pending = session.get("pending_unified_dimensions")
    if pending:
        resolved = resolve_dimension_clarification(pending["text"], pending["issue"], text)
        if resolved is None:
            await message.answer(dimension_clarification(pending["issue"]))
            return
        session.pop("pending_unified_dimensions", None)
        if pending.get("photo_file_id"):
            request = parse_search_request(get_catalog(), resolved, allow_llm=False)
            request.params["photo"] = True
            await handle_text(message, photo_search, text_override=resolved, request_override=request)
        else:
            await handle_text(message, photo_search, text_override=resolved)
        return
    selected = bool(session["query"].get("name") or session["query"].get("ids") or session["query"].get("photo")
                    or session["query"].get("similar_mode"))
    if text == RETRY_ANSWER or text.startswith("⬅"):
        if not selected:
            await dialog(message)
            return
        question = restore_retry_context(user_id)
        session["search_revision"] += 1
        if question:
            await send_question(message, question)
        else:
            await message.answer("Укажите новые условия поиска или начните новый поиск.", reply_markup=search_menu)
        return
    catalog = get_catalog()
    if catalog is None or catalog.empty or "ID" not in catalog:
        set_search_results(user_id, [])
        session["search_revision"] += 1
        await message.answer("Каталог временно недоступен. Попробуйте позже.", reply_markup=search_menu)
        return
    force_results = text == SHOW_RESULTS
    current_field = session.get("current_question")
    offered = (session.get("current_question_data") or {}).get("buttons") or []
    if (current_field in ("min_price", "max_price", "price_max") or str(current_field).endswith("_cm")) and re.fullmatch(r"[\d\s.,]+", text):
        if not selected:
            await dialog(message)
            return
        if str(current_field).endswith("_cm"):
            values, _, issues = parse_dimension_constraints(text, current_field, infer_sides=True)
            request_override = SearchRequest(values, issues)
    if current_field and text in offered and not selected:
        await dialog(message)
        return
    start_search_progress()
    if force_results:
        if not session["query"]:
            await message.answer("Сначала укажите категорию, модель, артикул или отправьте фотографию.", reply_markup=search_menu)
            return
        request = SearchRequest()
    else:
        if legacy_hint == "id" and request_override is None:
            identifiers = [value.lstrip("#") for value in re.split(r"[\s,;]+", text) if value]
            if not identifiers:
                set_search_results(user_id, [])
                await message.answer("Введите хотя бы один ID товара, например: MIC00069.", reply_markup=search_menu)
                return
            request = SearchRequest({"ids": identifiers})
        else:
            request = request_override
            if request is None:
                session["search_revision"] = session.get("search_revision", 0) + 1
                revision = session["search_revision"]
                request = await asyncio.to_thread(parse_search_request, catalog, text,
                    allow_llm=current_field in (None, "category"),
                    allow_unknown_name=current_field in (None, "category") and not session.get("pending_dimensions"))
                if (not search_is_current() or get_session(user_id) is not session
                        or session.get("search_revision", 0) != revision):
                    return
        if legacy_hint == "name" and not request.params:
            from services.name_search import normalize_name
            name = normalize_name(text)
            if not name:
                set_search_results(user_id, [])
                await message.answer("Введите название буквами или цифрами.", reply_markup=search_menu)
                return
            request.params["name"] = name
        if not request.params and session["query"].get("ids") and re.fullmatch(r"[\w,;\s-]+", text):
            request.params["ids"] = [value for value in re.split(r"[\s,;]+", text) if value]
    search_stage("Подбираю товары…")
    if request.error:
        await message.answer(request.error, reply_markup=search_menu)
        return
    params = request.params
    if request.ambiguous_name:
        choices = [f"Подобрать: {params['category']}", f"Искать модель: {params['name']}"]
        session["pending_name_choice"] = {"request": request, "choices": choices}
        await message.answer("Это категория мебели или название модели?", reply_markup=make_keyboard(choices))
        return
    new_selector = bool(params.get("name") or params.get("ids"))
    category_changed = bool(params.get("category") and session["query"].get("category")
                            and params["category"].casefold() != str(session["query"]["category"]).casefold())
    model_changed = bool(params.get("name") and params.get("name") != session["query"].get("name"))
    new_search = bool(params.get("ids") or model_changed or category_changed)
    # Обычный ответ на вопрос обрабатывается существующим разбором цены/цвета/размеров.
    if not selected and not new_selector and not force_results:
        if session.get("pending_dimensions"):
            await dialog(message)
            return
        if current_field not in (None, "category") and not category_changed and not params.get("category"):
            # Явное изменение другой характеристики — уточнение общего запроса.
            explicit_change = any(marker in text.casefold() for marker in ("цвет", "до ", "от ", "длина", "ширина", "высота", "глубина"))
            if not explicit_change or current_field in params:
                await dialog(message)
                return
            clear_current_question(user_id)
        if params:
            session["awaiting_no_results_action"] = False
        data = dict(params)
        if request.issues:
            data["dimension_issues"] = request.issues
        await dialog(message, parsed_override=data, preserve_query=not bool(params.get("category")))
        return
    if current_field and selected and not new_selector and not force_results:
        try:
            if current_field.endswith("_cm"):
                params, _, request.issues = parse_dimension_constraints(text, current_field, infer_sides=True)
                if not params and not request.issues:
                    await message.answer("Не удалось распознать размер. Укажите значение в сантиметрах.")
                    return
            elif not params:
                params = {current_field: normalize_answer(current_field, text, session["query"].get("category"))}
        except (ValueError, TypeError):
            await message.answer("Не удалось распознать ответ. Уточните значение.")
            return
    if request.issues:
        session["pending_unified_dimensions"] = {"text": text, "issue": request.issues[0],
                                                 "photo_file_id": session.get("photo_file_id") if params.get("photo") else None}
        await message.answer(dimension_clarification(request.issues[0]))
        return
    if not params and not force_results:
        await message.answer("Не удалось распознать запрос. Укажите модель, категорию или характеристики мебели.", reply_markup=search_menu)
        return
    if new_search:
        photo_file_id = session.get("photo_file_id") if params.get("photo") else None
        clear_session(user_id)
        session = create_session(user_id)
        session["search_mode"] = "unified"
        if photo_file_id:
            session["photo_file_id"] = photo_file_id
    save_retry_context(user_id)
    update_query(user_id, params)
    clear_current_question(user_id)
    set_search_results(user_id, [])
    session["awaiting_no_results_action"] = False
    query = session["query"]
    # Для модели сначала определяем категорию, затем нормализуем форму/размеры.
    if query.get("name") and not query.get("category"):
        model_catalog = candidate_catalog(catalog, {"name": query["name"]})
        categories = list(dict.fromkeys(str(value).strip().lower() for value in model_catalog["Категория"].dropna())) if "Категория" in model_catalog else []
        if len(categories) == 1:
            query["category"] = categories[0]
        elif len(categories) > 1:
            await send_question(message, {"field": "category", "text": "Модель встречается в разных категориях. Какую мебель ищете?", "buttons": categories})
            return
    normalize_dimension_query(query, catalog)
    if ("углов" in str(query.get("sub_category", "")) and query.get("dimension_sides")
            and len(query["dimension_sides"].get("fields", ())) == 1):
        field = "width_cm" if "length_cm" in query["dimension_sides"]["fields"] else "length_cm"
        if not query.get(field) and query.get("min_" + field) is None and query.get("max_" + field) is None:
            await send_question(message, {"field": field, "text": "Укажите размер второй стороны угловой мебели в сантиметрах.", "buttons": []})
            return
    if query.get("photo"):
        if photo_search is None:
            await message.answer("Поиск по фото сейчас недоступен. Попробуйте позже.", reply_markup=search_menu)
            return
        from handlers.photo_search import search_photo
        await search_photo(message, photo_search, reuse_photo=True)
        return
    if query.get("similar_mode"):
        from services.product_similar import similar_results
        revision = session["search_revision"]
        try:
            result = await similar_results(catalog, query, photo_search)
        except Exception:
            await message.answer("Не удалось обновить подбор похожих товаров. Попробуйте позже.")
            return
        if get_session(user_id) is session and session["search_revision"] == revision:
            await present_results(message, result)
    else:
        await present_results(message, execute_search(catalog, query))
