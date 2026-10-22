"""Offline customer journeys through real aiogram routing.

Regression coverage for customer behavior and the findings of the audit.
No production Telegram, Sheets, or LLM requests are made.
Run: python -X utf8 -m unittest discover -s tests -p test_customer_behavior_audit.py -b -v
"""
from contextlib import ExitStack
from datetime import datetime, timezone
from html import unescape
import re
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, unquote, urlsplit

import pandas as pd
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message, Update, User

from config import ITEM_MENU_SEARCH
from handlers import dialog, menu, start
from keyboards.dynamic import RESTART_SEARCH, RETRY_ANSWER, product_keyboard
from keyboards.main_menu import NAME_SEARCH, ID_SEARCH
from services import cache, catalog, conversation, query_parser
from services.formatter import format_product, format_product_details, _format_price


class CustomerJourneys(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.dp = Dispatcher()
        cls.dp.include_routers(start.router, menu.router, dialog.router)

    @classmethod
    def tearDownClass(cls):
        # Leave imported routers reusable by other integration tests.
        for router in (start.router, menu.router, dialog.router):
            router._parent_router = None
        cls.dp.sub_routers.clear()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        conversation.SESSIONS.clear()
        cache.clear_cache()
        self.addCleanup(conversation.SESSIONS.clear)
        self.addCleanup(cache.clear_cache)
        self.products = pd.DataFrame([
            {"ID": "sofa-grey", "Название": "Адмирал", "Категория": "Диван",
             "Подкатегория": "Прямой", "Цвет": "Серый", "Материал": "Ткань",
             "Цена": 50000, "Размер": "200x90x80", "Фото": "", "Наличие": "Да"},
            {"ID": "sofa-red", "Название": "Прима", "Категория": "Диван",
             "Подкатегория": "Угловой", "Цвет": "Красный", "Материал": "Ткань",
             "Цена": 80000, "Размер": "250x150x90", "Фото": "", "Наличие": "Нет"},
            {"ID": "wardrobe", "Название": "Берёза", "Категория": "Шкаф",
             "Подкатегория": "Купе", "Цвет": "Белый", "Материал": "Дерево",
             "Цена": 40000, "Размер": "150x60x220", "Фото": "", "Наличие": "Да"},
        ])
        self.questions = pd.DataFrame([
            {"category": "*", "field": "category", "question": "Какую мебель ищете?",
             "order": 0, "column": "Категория", "buttons": ""},
            {"category": "*", "field": "max_price", "question": "Ваш бюджет?",
             "order": 1, "column": "", "buttons": ""},
            {"category": "*", "field": "color", "question": "Какой цвет?",
             "order": 2, "column": "Цвет", "buttons": ""},
        ])
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.products))
        self.stack.enter_context(patch.object(catalog, "QUESTIONS_CACHE", self.questions))
        self.stack.enter_context(patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("Unexpected network")))
        self.llm = self.stack.enter_context(patch.object(query_parser, "ask_llm", return_value={"success": False}))
        self.stack.enter_context(patch("services.search.ask_llm", return_value={"success": False}))
        self.stack.enter_context(patch("handlers.dialog.log_search"))
        self.stack.enter_context(patch("services.search.log_search"))
        self.bot = Bot("123456:offline-test-token")
        self.bot._me = User(id=123456, is_bot=True, first_name="Offline", username="offline_bot")
        self.calls = []
        self.sequence = 0
        self.last_card_message_id = 100
        self.outgoing_message_id = 100
        self.photo_error = False
        self.stack.enter_context(patch.object(self.bot.session, "make_request", new=AsyncMock(side_effect=self.transport)))

    async def asyncTearDown(self):
        await self.bot.session.close()

    async def transport(self, bot, method, **kwargs):
        self.calls.append(method)
        if method.__api_method__ == "sendPhoto" and self.photo_error:
            raise TelegramBadRequest(method=method, message="Bad Request: failed to get HTTP URL content")
        # Explicit local boundary approximation, not a live Telegram validation.
        if method.__api_method__ in ("sendMessage", "sendPhoto"):
            self.outgoing_message_id += 1
            if getattr(getattr(method, "reply_markup", None), "inline_keyboard", None):
                self.last_card_message_id = self.outgoing_message_id
            text = getattr(method, "text", None) or getattr(method, "caption", None) or ""
            visible = unescape(re.sub(r"<[^>]*>", "", text))
            limit = 1024 if method.__api_method__ == "sendPhoto" else 4096
            if len(visible.encode("utf-16-le")) // 2 > limit:
                raise TelegramBadRequest(method=method, message="Bad Request: message is too long")
            return Message(message_id=self.outgoing_message_id, date=datetime.now(timezone.utc),
                           chat={"id": method.chat_id, "type": "private"},
                           from_user=self.bot._me, text=getattr(method, "text", None)).as_(bot)
        return True

    async def send(self, text=None, user=1, **extra):
        self.sequence += 1
        message = {"message_id": self.sequence, "date": datetime.now(timezone.utc),
                   "chat": {"id": user, "type": "private"},
                   "from_user": {"id": user, "is_bot": False, "first_name": "Customer"}, **extra}
        if text is not None:
            message["text"] = text
            if text.startswith("/"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        return await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))

    async def click(self, data, user=1, message_id=None):
        self.sequence += 1
        return await self.dp.feed_update(self.bot, Update(update_id=self.sequence, callback_query={
            "id": str(self.sequence), "chat_instance": "offline", "data": data,
            "from_user": {"id": user, "is_bot": False, "first_name": "Customer"},
            "message": {"message_id": message_id if message_id is not None else self.last_card_message_id,
                        "date": datetime.now(timezone.utc),
                        "chat": {"id": user, "type": "private"}, "from_user": self.bot._me},
        }))

    def replies(self):
        return [call for call in self.calls if call.__api_method__ in ("sendMessage", "sendPhoto")]

    async def begin_budget(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("Диван")
        self.assertEqual(conversation.get_current_question(1), "max_price")

    async def results(self):
        await self.begin_budget()
        await self.send("60000")
        await self.send("Серый")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")

    async def test_happy_path_parameter_search(self):
        await self.results()
        self.assertIn("50 000 руб", self.replies()[-1].text)

    async def test_free_text_with_dimensions_filters_products(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван длина до 210 см до 60000")
        await self.send("Серый")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["sofa-grey"])

    async def test_impossible_dimensions_can_be_retried(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван длина до 100 см до 60000")
        self.assertTrue(conversation.get_session(1)["awaiting_no_results_action"])
        await self.send(RETRY_ANSWER)
        await self.send("диван длина до 210 см до 60000")
        self.assertFalse(conversation.get_session(1)["awaiting_no_results_action"])
        self.assertEqual(conversation.get_current_question(1), "color")

    async def test_double_budget_answer_does_not_become_color(self):
        await self.begin_budget()
        await self.send("60000")
        await self.send("60000")
        self.assertNotIn("color", conversation.get_session(1)["query"], "Повтор бюджета стал цветом")

    async def test_old_color_button_keeps_budget(self):
        await self.results()
        await self.send("Серый")
        self.assertEqual(conversation.get_session(1)["query"]["max_price"], 60000)
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")

    async def test_pagination_wraps(self):
        await self.send(NAME_SEARCH)
        self.products.loc[1, "Название"] = "Адмирал 2"
        await self.send("Адмирал")
        await self.click("product:next:0")
        self.assertEqual(conversation.get_search_index(1), 1)
        await self.click("product:next:1")
        self.assertEqual(conversation.get_search_index(1), 0)
        await self.click("product:prev:0")
        self.assertEqual(conversation.get_search_index(1), 1)

    async def test_restart_recovers_after_catalog_returns(self):
        catalog.CATALOG_CACHE = self.products.iloc[:0]
        await self.send(RESTART_SEARCH)
        catalog.CATALOG_CACHE = self.products
        await self.send(RESTART_SEARCH)
        self.assertEqual(conversation.get_current_question(1), "category")

    async def test_start_then_free_text_gets_response(self):
        await self.send("/start")
        self.calls.clear()
        await self.send("диван до 60000")
        self.assertTrue(self.replies(), "Запрос после /start остался без ответа")

    async def test_first_message_without_start_gets_response(self):
        await self.send("диван до 60000")
        self.assertTrue(self.replies(), "Первый запрос остался без ответа")

    async def test_session_lost_then_answer_gets_recovery(self):
        await self.begin_budget()
        conversation.clear_session(1)
        self.calls.clear()
        await self.send("60000")
        self.assertTrue(self.replies(), "После потери сессии бот молчит")

    async def test_restart_without_session(self):
        await self.send(RESTART_SEARCH)
        self.assertEqual(conversation.get_current_question(1), "category")

    async def test_restart_twice(self):
        await self.results()
        await self.send(RESTART_SEARCH)
        await self.send(RESTART_SEARCH)
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertEqual(conversation.get_question_history(1), ["category"])

    async def test_no_results_retry_correct_budget(self):
        await self.begin_budget()
        await self.send("30000")
        await self.send(RETRY_ANSWER)
        await self.send("60000")
        self.assertEqual(conversation.get_current_question(1), "color")

    async def test_retry_old_button_without_session_gets_response(self):
        await self.send(RETRY_ANSWER)
        self.assertTrue(self.replies(), "Старая кнопка повторного ответа игнорируется")

    async def test_back_from_budget_has_visible_navigation(self):
        await self.begin_budget()
        markup = self.replies()[-1].reply_markup
        buttons = [b.text for row in getattr(markup, "keyboard", []) for b in row]
        self.assertTrue(any("Назад" in b for b in buttons), "На вопросе о бюджете нет кнопки Назад")

    async def test_back_typed_from_budget(self):
        await self.begin_budget()
        await self.send("⬅ Назад")
        self.assertEqual(conversation.get_current_question(1), "category")

    async def test_back_after_results_returns_last_question(self):
        await self.results()
        await self.send("⬅ Назад")
        self.assertEqual(conversation.get_current_question(1), "color", "Пропущен последний вопрос о цвете")

    async def test_change_category_mid_question(self):
        await self.begin_budget()
        await self.send("лучше шкаф до 50000")
        self.assertEqual(conversation.get_session(1)["query"].get("category", "").lower(), "шкаф")

    async def test_change_category_after_results_clears_old_filters(self):
        await self.results()
        await self.send("шкаф до 50000")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["category"].lower(), "шкаф")
        self.assertNotIn("color", query)

    async def test_unknown_command_does_not_become_color(self):
        await self.begin_budget()
        await self.send("60000")
        await self.send("/help")
        self.assertNotIn("color", conversation.get_session(1)["query"])

    async def test_voice_gets_text_input_hint(self):
        await self.begin_budget()
        self.calls.clear()
        await self.send(voice={"file_id": "offline", "file_unique_id": "offline", "duration": 2})
        self.assertTrue(self.replies(), "Голосовое сообщение проигнорировано без подсказки")

    async def test_two_users_are_isolated(self):
        await self.begin_budget()
        await self.send(NAME_SEARCH, user=2)
        await self.send("Береза", user=2)
        self.assertEqual(conversation.get_current_question(1), "max_price")
        self.assertEqual(conversation.get_search_results(2)[0]["ID"], "wardrobe")

    async def test_name_search_missing_then_valid(self):
        await self.send(NAME_SEARCH)
        await self.send("Неизвестная")
        self.assertEqual(conversation.get_search_results(1), [])
        await self.send("Адмирал")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")

    async def test_name_search_to_parameters(self):
        await self.send(NAME_SEARCH)
        await self.send("Адмирал")
        await self.send(ITEM_MENU_SEARCH)
        self.assertEqual(conversation.get_session(1)["search_mode"], "unified")
        self.assertEqual(conversation.get_current_question(1), "category")

    async def test_id_search_entry_clears_filters_and_skips_parser(self):
        await self.begin_budget()
        await self.send(ID_SEARCH)
        session = conversation.get_session(1)
        self.assertEqual(session["search_mode"], "id")
        self.assertEqual(session["query"], {})
        self.assertIsNone(session["current_question"])
        with patch.object(dialog, "parse_query", side_effect=AssertionError("ID search must not parse text")):
            await self.send("  SOFA-GREY  ")
        self.llm.assert_not_called()
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")
        self.assertIn("Адмирал", self.replies()[-1].text)

    async def test_id_search_card_has_details_and_order_url(self):
        self.products.loc[0, "ID"] = "MIC00069"
        await self.send(ID_SEARCH)
        await self.send("mic00069")
        buy, details = self.replies()[-1].reply_markup.inline_keyboard[0]
        self.assertEqual(buy.text, "❤️ Оформить заказ")
        self.assertIn("ID товара: MIC00069", unquote(buy.url))
        self.assertEqual(details.callback_data, "product:details:MIC00069")
        await self.click(details.callback_data)
        self.assertTrue(any("Адмирал" in (r.text or "") for r in self.replies()))

    async def test_id_search_missing_then_another_id_disables_old_card(self):
        await self.send(ID_SEARCH)
        await self.send("sofa-grey")
        old_id = self.last_card_message_id
        await self.send("sofa-gr")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("не найден", self.replies()[-1].text)
        self.calls.clear()
        await self.click("product:details:sofa-grey", message_id=old_id)
        self.assertTrue(self.calls[-1].show_alert)
        self.assertFalse(self.replies())
        await self.send("wardrobe")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "wardrobe")

    async def test_id_search_switches_to_name_parameters_and_main_menu(self):
        await self.send(NAME_SEARCH)
        await self.send("Адмирал")
        await self.send(ID_SEARCH)
        await self.send("wardrobe")
        await self.send(NAME_SEARCH)
        self.assertEqual(conversation.get_session(1)["search_mode"], "name")
        await self.send("Адмирал")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")
        await self.send(ID_SEARCH)
        await self.send(ITEM_MENU_SEARCH)
        self.assertEqual(conversation.get_session(1)["search_mode"], "unified")
        self.assertEqual(conversation.get_current_question(1), "category")
        await self.send(ID_SEARCH)
        await self.send("🏠 Главное меню")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertNotIn("search_mode", conversation.get_session(1))

    async def test_id_search_duplicate_and_hidden_products_do_not_show_cards(self):
        await self.send(ID_SEARCH)
        self.products.loc[1, "ID"] = "SOFA-GREY"
        await self.send("sofa-grey")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("несколько товаров", self.replies()[-1].text)
        self.products["Показывать"] = "Да"
        self.products.loc[:1, "Показывать"] = "Нет"
        await self.send("sofa-grey")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("не найден", self.replies()[-1].text)

    async def test_id_search_unavailable_catalog_preserves_search_mode(self):
        await self.send(ID_SEARCH)
        for unavailable in (pd.DataFrame(), self.products.drop(columns=["ID"])):
            with patch("handlers.unified_search.get_catalog", return_value=unavailable):
                await self.send("sofa-grey")
            self.assertEqual(conversation.get_search_results(1), [])
            self.assertEqual(conversation.get_session(1)["search_mode"], "unified")
            self.assertIn("недоступен", self.replies()[-1].text)

    async def test_multiple_ids_keep_input_order_and_paginate_like_parameter_search(self):
        await self.send(ID_SEARCH)
        with patch.object(dialog, "parse_query", side_effect=AssertionError("No parser for ID lists")):
            await self.send("wardrobe, SOFA-GREY\nsofa-red wardrobe")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)],
                         ["wardrobe", "sofa-grey", "sofa-red"])
        self.assertTrue(any("Нашёл 3" in (r.text or "") for r in self.replies()))
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "1/3")
        await self.click("product:next:0")
        self.assertIn("Адмирал", self.replies()[-1].text)
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "2/3")
        buy, details = self.replies()[-1].reply_markup.inline_keyboard[0]
        self.assertIn("ID товара: sofa-grey", unquote(buy.url))
        await self.click(details.callback_data)
        await self.click("product:return")
        self.assertIn("Адмирал", self.replies()[-1].text)
        await self.click("product:prev:1")
        self.assertIn("Берёза", self.replies()[-1].text)
        self.llm.assert_not_called()

    async def test_multiple_ids_missing_and_ambiguous_are_reported_with_good_results(self):
        self.products.loc[1, "ID"] = "SOFA-GREY"
        await self.send(ID_SEARCH)
        await self.send("missing, sofa-grey, wardrobe, MISSING")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["wardrobe"])
        texts = "\n".join(r.text or "" for r in self.replies())
        self.assertIn("Не найдены ID: missing", texts)
        self.assertIn("несколько товаров с одинаковым ID: sofa-grey", texts)
        self.assertIn("Берёза", self.replies()[-1].text)
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "1/1")

    async def test_id_list_above_ten_includes_last_card_and_wraps(self):
        catalog.CATALOG_CACHE = pd.DataFrame([
            {"ID": f"item-{i}", "Название": f"Товар {i}", "Категория": "Диван", "Фото": ""}
            for i in range(12)
        ])
        await self.send(ID_SEARCH)
        await self.send(", ".join(f"item-{i}" for i in range(12)))
        self.assertEqual(len(conversation.get_search_results(1)), 12)
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "1/12")
        await self.click("product:prev:0")
        self.assertIn("Товар 11", self.replies()[-1].text)
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "12/12")
        await self.click("product:next:11")
        self.assertEqual(conversation.get_search_index(1), 0)
        self.assertEqual(self.replies()[-1].reply_markup.inline_keyboard[1][1].text, "1/12")

    async def test_only_id_separators_clear_previous_cards_and_ask_for_id(self):
        await self.send(ID_SEARCH)
        await self.send("sofa-grey")
        await self.send(" , , \n\t ")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("хотя бы один ID", self.replies()[-1].text)

    async def test_long_missing_id_summary_fits_telegram_messages(self):
        await self.send(ID_SEARCH)
        self.calls.clear()
        identifiers = [f"missing-{i}" for i in range(350)]
        await self.send(",".join(identifiers))
        texts = "\n".join(r.text or "" for r in self.replies())
        self.assertIn(identifiers[0], texts)
        self.assertIn(identifiers[-1], texts)
        self.assertGreaterEqual(len(self.replies()), 2)
        self.assertTrue(all(len((r.text or "").encode("utf-16-le")) // 2 <= 4096 for r in self.replies()))

    async def test_main_menu_clears_state(self):
        await self.results()
        await self.send("🏠 Главное меню")
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertEqual(conversation.get_search_results(1), [])

    async def test_empty_catalog_search_menu_has_explanation(self):
        catalog.CATALOG_CACHE = self.products.iloc[:0]
        await self.send(ITEM_MENU_SEARCH)
        self.assertTrue(any("недоступен" in (r.text or "").lower() for r in self.replies()),
                        "Пустой каталог: бот предлагает вопрос без вариантов")

    async def test_empty_questions_free_text_fallback(self):
        catalog.QUESTIONS_CACHE = pd.DataFrame()
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван до 60000")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")

    async def test_photo_failure_falls_back_to_text(self):
        self.products.loc[0, "Фото"] = "https://example.invalid/photo.jpg"
        self.photo_error = True
        await self.results()
        self.assertIn("Адмирал", self.replies()[-1].text)

    async def test_product_details_and_buy(self):
        with patch.object(dialog, "MANAGER_WHATSAPP", "+7 (999) 123-45-67"):
            await self.results()
            buy = self.replies()[-1].reply_markup.inline_keyboard[0][0]
            self.assertIsNone(buy.callback_data)
            url = urlsplit(buy.url)
            self.assertEqual(url.netloc, "wa.me")
            self.assertEqual(url.path, "/79991234567")
            text = parse_qs(url.query)["text"][0]
            self.assertIn("ID товара: sofa-grey", text)
            self.assertIn("Название: Адмирал", text)
            self.assertIn("Цвет: Серый", text)
            self.assertIn("Размеры: 200x90x80", text)
            self.calls.clear()
            await self.click("product:details:sofa-grey")
            self.assertTrue(any("Адмирал" in (r.text or "") for r in self.replies()))
            details_buy = self.replies()[-1].reply_markup.inline_keyboard[0][0]
            self.assertIsNone(details_buy.callback_data)
            self.assertEqual(details_buy.url, buy.url)

    async def test_legacy_buy_button_still_works(self):
        await self.results()
        self.calls.clear()
        await self.click("product:buy:sofa-grey")
        self.assertIn("wa.me", self.replies()[-1].reply_markup.inline_keyboard[0][0].url)

    async def test_deleted_product_details_show_message_after_acknowledgement(self):
        await self.results()
        catalog.CATALOG_CACHE = self.products.iloc[1:]
        self.calls.clear()
        await self.click("product:details:sofa-grey")
        self.assertEqual(self.calls[0].__api_method__, "answerCallbackQuery")
        self.assertEqual(sum(call.__api_method__ == "answerCallbackQuery" for call in self.calls), 1)
        self.assertIn("Товар больше недоступен", self.replies()[-1].text)

    async def test_deleted_product_pagination_does_not_show_old_card(self):
        await self.results()
        catalog.CATALOG_CACHE = self.products.iloc[1:]
        self.calls.clear()
        await self.click("product:next:0")
        self.assertFalse(any("Адмирал" in (r.text or "") for r in self.replies()),
                         "Удалённый товар снова показан из старой выдачи")

    async def test_changed_price_pagination_shows_current_price(self):
        await self.results()
        self.products.loc[0, "Цена"] = 55000
        await self.click("product:next:0")
        self.assertIn("55 000 руб", self.replies()[-1].text)

    async def test_old_pagination_does_not_navigate_new_search(self):
        await self.results()
        old_message_id = self.last_card_message_id
        await self.send(NAME_SEARCH)
        await self.send("Береза")
        self.calls.clear()
        await self.click("product:next:0", message_id=old_message_id)
        self.assertFalse(self.replies(), "Кнопка старого дивана листает новый поиск шкафов")

    async def test_page_counter_acknowledges_click(self):
        await self.results()
        self.calls.clear()
        await self.click("ignore")
        self.assertTrue(any(c.__api_method__ == "answerCallbackQuery" for c in self.calls))

    async def test_callback_without_session_shows_alert(self):
        await self.click("product:next:0")
        self.assertTrue(self.calls[-1].show_alert)

    async def test_new_search_callback_clears_state(self):
        await self.results()
        await self.click("product:new_search")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("модель или артикул", self.replies()[-1].text)
        self.assertEqual(self.replies()[-1].parse_mode, "MarkdownV2")
        self.assertEqual(conversation.get_current_question(1), "category")

    async def test_long_product_details_are_deliverable(self):
        self.products["Характеристики"] = "Очень подробная характеристика. " * 180
        await self.results()
        await self.click("product:details:sofa-grey")

    async def test_long_id_details_and_buy_use_original_product(self):
        long_id = "Товар-" + "я" * 40
        self.products.loc[0, "ID"] = long_id
        await self.send(NAME_SEARCH)
        await self.send("Адмирал")
        buttons = self.replies()[-1].reply_markup.inline_keyboard[0]
        buy, details = buttons[0].url, buttons[1].callback_data
        self.assertIsNone(buttons[0].callback_data)
        self.assertIn(long_id, unquote(buy))
        self.assertLessEqual(len(details.encode("utf-8")), 64)
        await self.click(details)
        url = self.replies()[-1].reply_markup.inline_keyboard[0][0].url
        self.assertEqual(url, buy)
        self.assertIn(long_id, unquote(url))

    async def test_old_buy_and_return_do_not_access_new_results(self):
        await self.results()
        await self.click("product:details:sofa-grey")
        old_id = self.last_card_message_id
        await self.send(NAME_SEARCH)
        await self.send("Береза")
        for data in ("product:buy:sofa-grey", "product:return"):
            self.calls.clear()
            await self.click(data, message_id=old_id)
            self.assertFalse(self.replies())
            self.assertTrue(self.calls[-1].show_alert)

    async def test_long_emoji_card_and_photo_are_delivered_in_chunks(self):
        self.products.loc[0, "Название"] = "Адмирал " + "🪑" * 3000
        self.products.loc[0, "Фото"] = "https://example.invalid/photo.jpg"
        await self.results()
        cards = [r for r in self.replies() if r.__api_method__ == "sendPhoto"]
        self.assertTrue(cards)
        self.assertIsNone(cards[-1].caption)
        self.assertEqual(sum((getattr(r, "text", None) or "").count("🪑") for r in self.replies()), 3000)
        await self.click("product:details:sofa-grey")

    async def test_numeric_subcategory_button_is_still_accepted(self):
        self.products.loc[0, "Подкатегория"] = "3"
        self.questions.loc[1, "field"] = "sub_category"
        self.questions.loc[1, "column"] = "Подкатегория"
        await self.send(ITEM_MENU_SEARCH)
        await self.send("Диван")
        await self.send("3")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "3")
        self.assertFalse(conversation.get_session(1)["awaiting_no_results_action"])

    async def test_malformed_llm_shapes_are_ignored(self):
        for content in ("not json", "[]", "null", '{"price_max": "inf", "category": {"bad": 1}}'):
            with self.subTest(content=content):
                self.llm.return_value = {"success": True, "content": content}
                await self.send(ITEM_MENU_SEARCH)
                await self.send("что нибудь уютное")
                self.assertNotIn("max_price", conversation.get_session(1)["query"])
                self.assertEqual(conversation.get_current_question(1), "category")

    async def test_malformed_llm_json_does_not_crash(self):
        self.llm.return_value = {"success": True, "content": "```json\n{}\n```"}
        await self.send(ITEM_MENU_SEARCH)
        # Exercise the external response boundary even if fallback selection is broken.
        with patch.object(query_parser, "need_llm", return_value=True):
            await self.send("что нибудь уютное")

    async def test_unrecognized_request_reaches_llm_fallback(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("что нибудь уютное")
        self.llm.assert_called_once()

    async def test_llm_minimum_budget_is_preserved(self):
        self.llm.return_value = {"success": True, "content": '{"category":"диван","price_min":60000}'}
        await self.send(ITEM_MENU_SEARCH)
        with patch.object(query_parser, "need_llm", return_value=True):
            await self.send("что нибудь уютное")
        self.assertEqual(conversation.get_session(1)["query"].get("min_price"), 60000)


def price_journey(answer, expected):
    async def test(self):
        await self.begin_budget()
        await self.send(answer)
        self.assertEqual(conversation.get_session(1)["query"].get("max_price"), expected)
        self.assertEqual(conversation.get_current_question(1), "color")
    return test


for label, answer, expected in [
    ("digits", "60000", 60000), ("spaces", "60 000", 60000),
    ("nbsp", "60\u00a0000", 60000), ("narrow_nbsp", "60\u202f000", 60000),
    ("dot", "60.000", 60000), ("comma", "60,000", 60000),
    ("currency", "60 000 ₽", 60000), ("cyrillic_k", "60к", 60000),
    ("latin_k", "60k", 60000), ("tys", "60 тыс", 60000),
    ("tys_dot", "60 тыс.", 60000), ("thousands", "60 тысяч", 60000),
    ("upper_bound", "до 60000", 60000), ("not_more", "не дороже 60000", 60000),
    ("decimal_thousands", "60,5 тыс", 60500),
]:
    setattr(CustomerJourneys, "test_budget_" + label, price_journey(answer, expected))


def invalid_price_journey(answer):
    async def test(self):
        await self.begin_budget()
        await self.send(answer)
        self.assertNotIn("max_price", conversation.get_session(1)["query"], "Некорректный бюджет принят")
        self.assertEqual(conversation.get_current_question(1), "max_price")
    return test


for label, answer in [("negative", "-100"), ("nan", "NaN"), ("infinity", "inf"),
                      ("overflow", "1e309"), ("words", "не знаю"), ("empty", "   ")]:
    setattr(CustomerJourneys, "test_invalid_budget_" + label, invalid_price_journey(answer))


class CustomerCardAudit(unittest.TestCase):
    def test_search_menus_use_one_entry_and_common_navigation(self):
        from keyboards.main_menu import main_menu, name_search_menu, id_search_menu
        from keyboards.dynamic import no_results_keyboard
        for markup in (main_menu, name_search_menu, id_search_menu, no_results_keyboard()):
            with self.subTest(markup=markup):
                labels = [button.text for row in markup.keyboard for button in row]
                self.assertNotIn(NAME_SEARCH, labels)
                self.assertNotIn(ID_SEARCH, labels)

    def test_html_special_characters_are_escaped(self):
        text = format_product({"Название": '<Стол & "Стул">', "Категория": "Мебель"})
        self.assertIn("&lt;Стол &amp; &quot;Стул&quot;&gt;", text)

    def test_description_is_available_in_details(self):
        self.assertIn("Раскладной механизм", format_product_details({"Название": "Диван", "Описание": "Раскладной механизм"}))

    def test_out_of_stock_is_explicit(self):
        self.assertIn("нет в наличии", format_product({"Название": "Диван", "Наличие": "Нет"}).lower())

    def test_dimensions_do_not_duplicate_unit(self):
        self.assertNotIn("см см", format_product({"Размер": "200x90x80 см"}))

    def test_factory_legacy_column_is_displayed(self):
        self.assertIn("Фараон", format_product({"Производитель": "Фараон"}))

    def test_non_finite_price_does_not_crash(self):
        for value in (float("inf"), "Infinity", "1e309"):
            with self.subTest(value=value):
                self.assertIsInstance(_format_price(value), str)

    def test_russian_price_formats(self):
        for value in (60000, 60000.0, "60 000", "60.000", "60,000", "60 000 ₽",
                      "р.60 000", "60 000 р.", "р.60\u00a0000", "Р.60\u202f000",
                      "60\u00a0000 руб.", "РУБ. 60\u202f000"):
            with self.subTest(value=value):
                self.assertEqual(_format_price(value), "60 000 руб")

    def test_long_product_id_fits_callback_limit(self):
        markup = product_keyboard("Товар-" + "я" * 40, whatsapp_url="https://wa.me/79991234567")
        self.assertTrue(all(len(b.callback_data.encode("utf-8")) <= 64
                            for row in markup.inline_keyboard for b in row if b.callback_data))


if __name__ == "__main__":
    unittest.main(buffer=True, verbosity=2)
