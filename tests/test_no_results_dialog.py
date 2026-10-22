"""Exercise the dialog with local data and mocked Telegram/network boundaries."""
import ast
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from aiogram.types import ReplyKeyboardRemove

from services import conversation
from services.colors import ANY_COLOR, normalize_colors, normalize_color_filter
from services.formatter import format_search_summary
from services.dimensions import (parse_dimension_constraints, dimension_clarification,
                                 resolve_dimension_clarification, extract_dimension_pair)
from services.dictionaries import DIMENSION_ALIASES, DIMENSION_LABELS
from services.dictionaries import CATEGORY_ALIASES
from services.query_parser import find_alias, parse_query, normalize_corner_query
from services.search import auto_select_subcategory
from services.price_input import parse_price_answer
from keyboards.dynamic import (
    make_keyboard, no_results_keyboard, RETRY_ANSWER, RESTART_SEARCH,
)

ROOT = Path(__file__).resolve().parents[1]


def load_functions(path, names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            nodes.append(node)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), namespace)


class NoResultsDialogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        conversation.SESSIONS.clear()
        self.session = conversation.create_session(1)
        self.catalog = pd.DataFrame([
            {"Категория": "диван", "Цена": 50000, "Цвет": "серый"},
        ])
        self.question = {"field": "max_price", "text": "Ваш бюджет?", "buttons": []}
        self.ns = {
            name: getattr(conversation, name)
            for name in dir(conversation) if not name.startswith("_")
        }
        self.ns.update({
            "normalize_colors": normalize_colors,
            "normalize_color_filter": normalize_color_filter, "ANY_COLOR": ANY_COLOR,
            "re": re, "find_alias": find_alias, "CATEGORY_ALIASES": CATEGORY_ALIASES,
            "parse_price_answer": parse_price_answer,
            "parse_dimension_constraints": parse_dimension_constraints,
            "dimension_clarification": dimension_clarification,
            "resolve_dimension_clarification": resolve_dimension_clarification,
            "extract_dimension_pair": extract_dimension_pair,
            "normalize_corner_query": normalize_corner_query,
            "auto_select_subcategory": auto_select_subcategory,
            "DIMENSION_ALIASES": DIMENSION_ALIASES, "DIMENSION_LABELS": DIMENSION_LABELS,
            "deepcopy": deepcopy, "Message": object,
            "ReplyKeyboardRemove": ReplyKeyboardRemove,
            "make_keyboard": make_keyboard,
            "no_results_keyboard": no_results_keyboard,
            "format_search_summary": format_search_summary,
            "RETRY_ANSWER": RETRY_ANSWER, "RESTART_SEARCH": RESTART_SEARCH,
            "typing": AsyncMock(), "log_search": Mock(),
            "get_catalog": Mock(return_value=self.catalog),
            "parse_query": Mock(return_value={"category": "диван", "max_price": 30000}),
            "get_next_question": Mock(return_value={
                "field": "color", "text": "Цвет?", "buttons": ["серый"],
            }),
            "search": Mock(return_value=[{"ID": "1"}]),
            "send_product": AsyncMock(), "ChatAction": SimpleNamespace(TYPING="typing"),
        })
        # Use the actual production filters, not a mock of the empty-result decision.
        load_functions("services/search.py", {
            "_text_match", "_subcategory_match", "apply_dimension_filters", "filter_for_question",
        }, self.ns)
        load_functions("handlers/dialog.py", {
            "normalize_answer", "send_question", "send_no_results", "dialog",
        }, self.ns)

    def message(self, text):
        return SimpleNamespace(
            text=text, from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=1),
            answer=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
            bot=SimpleNamespace(send_chat_action=AsyncMock()),
        )

    async def submit(self, text):
        message = self.message(text)
        await self.ns["dialog"](message)
        return message

    async def prepare_question(self):
        self.session["query"] = {"category": "диван"}
        self.session["question_history"] = ["category", "max_price"]
        await self.ns["send_question"](self.message(""), self.question)

    async def test_unknown_word_does_not_search_entire_catalog(self):
        self.ns['parse_query'] = parse_query
        with patch('services.query_parser.get_catalog', return_value=self.catalog):
            message = await self.submit('прикол')
        self.ns['search'].assert_not_called()
        self.ns['send_product'].assert_not_awaited()
        self.ns['get_next_question'].assert_not_called()
        self.assertEqual(self.session['query'], {})
        self.assertIn('Не удалось распознать запрос', message.answer.call_args.args[0])

    async def test_unknown_word_preserves_previous_filters_and_results(self):
        self.session['query'] = {'category': 'диван', 'max_price': 60000}
        self.session['search_results'] = [{'ID': 'old'}]
        self.ns['parse_query'].return_value = {'category': None, 'max_price': None}
        await self.submit('прикол')
        self.assertEqual(self.session['query'], {'category': 'диван', 'max_price': 60000})
        self.assertEqual(self.session['search_results'], [{'ID': 'old'}])
        self.ns['search'].assert_not_called()

    async def test_empty_first_query_stops_questions_and_has_exactly_two_buttons(self):
        message = await self.submit("диван до 30 тыс")
        self.ns["get_next_question"].assert_not_called()
        self.ns["search"].assert_not_called()
        keyboard = message.answer.call_args.kwargs["reply_markup"]
        self.assertEqual([b.text for row in keyboard.keyboard for b in row],
                         [RETRY_ANSWER, RESTART_SEARCH])
        self.assertTrue(conversation.get_session(1)["awaiting_no_results_action"])
        result = message.answer.call_args.args[0]
        self.assertIn("Ваш запрос:", result)
        self.assertIn("Категория: диван", result)
        self.assertIn("Бюджет: до 30 000 ₽", result)
        reminder = await self.submit("что дальше?")
        self.assertEqual(reminder.answer.call_args.args[0], result)
        await self.submit(RETRY_ANSWER)
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertIsNone(conversation.get_current_question(1))

    async def test_retry_restores_question_then_accepts_corrected_answer(self):
        await self.prepare_question()
        await self.submit("30000")
        await self.submit(RETRY_ANSWER)
        self.assertEqual(self.session["query"], {"category": "диван"})
        self.assertEqual(self.session["current_question"], "max_price")
        self.assertEqual(self.session["current_question_data"], self.question)
        self.assertEqual(self.session["question_history"], ["category", "max_price"])
        await self.submit("60000")
        self.assertEqual(self.session["query"]["max_price"], 60000)
        self.assertEqual(self.session["current_question"], "color")
        self.assertFalse(self.session["awaiting_no_results_action"])

    async def test_restart_clears_all_filters_and_results(self):
        await self.prepare_question()
        await self.submit("30000")
        self.session["search_results"] = [{"ID": "old"}]
        self.ns["get_next_question"].return_value = {
            "field": "category", "text": "Какую мебель ищете?", "buttons": ["диван"],
        }
        await self.submit(RESTART_SEARCH)
        session = conversation.get_session(1)
        self.assertEqual(session["query"], {})
        self.assertEqual(session["search_results"], [])
        self.assertEqual(session["question_history"], ["category"])
        self.assertIsNone(session["retry_context"])
        self.assertEqual(session["current_question"], "category")

    async def test_restart_works_with_stale_keyboard_in_any_session(self):
        for mode in ("missing", "question", "name"):
            with self.subTest(mode=mode):
                conversation.clear_session(1)
                if mode != "missing":
                    session = conversation.create_session(1)
                    session["query"] = {"category": "диван", "max_price": 30000}
                    session["current_question"] = "max_price"
                    session["search_mode"] = mode
                    session["pending_dimensions"] = {"text": "старый размер"}
                message = await self.submit(RESTART_SEARCH)
                session = conversation.get_session(1)
                self.assertEqual(session["query"], {})
                self.assertEqual(session["current_question"], "color")
                self.assertNotIn("search_mode", session)
                self.assertNotIn("pending_dimensions", session)
                message.answer.assert_awaited_once()
        self.ns["parse_query"].assert_not_called()

    async def test_restart_without_first_question_prompts_for_query(self):
        self.ns["get_next_question"].return_value = None
        message = await self.submit(RESTART_SEARCH)
        self.assertEqual(message.answer.call_args.args[0], "Введите запрос для поиска мебели.")
        self.assertIsInstance(message.answer.call_args.kwargs["reply_markup"], ReplyKeyboardRemove)
        self.assertEqual(conversation.get_session(1)["query"], {})

    async def test_restart_with_unavailable_catalog_responds(self):
        self.ns["get_catalog"].return_value = None
        conversation.clear_session(1)
        message = await self.submit(RESTART_SEARCH)
        self.assertIn("Каталог временно недоступен", message.answer.call_args.args[0])
        self.ns["get_next_question"].assert_not_called()

    async def test_arbitrary_text_does_not_become_an_answer_while_blocked(self):
        await self.prepare_question()
        await self.submit("30000")
        query = deepcopy(self.session["query"])
        await self.submit("60000")
        self.assertEqual(self.session["query"], query)
        self.ns["get_next_question"].assert_not_called()

    async def test_invalid_answer_keeps_question_and_can_be_retried(self):
        await self.prepare_question()
        await self.submit("не число")
        self.assertEqual(self.session["current_question"], "max_price")
        await self.submit("30000")
        await self.submit(RETRY_ANSWER)
        self.assertEqual(self.session["current_question"], "max_price")

    async def test_empty_catalog_is_not_reported_as_no_matching_products(self):
        await self.prepare_question()
        self.ns["get_catalog"].return_value = pd.DataFrame()
        message = await self.submit("30000")
        self.assertIn("Каталог временно недоступен", message.answer.call_args.args[0])
        self.assertFalse(self.session["awaiting_no_results_action"])
        self.assertEqual(self.session["query"], {"category": "диван"})
        self.assertEqual(self.session["current_question"], "max_price")

    async def test_last_answer_with_no_remaining_questions_is_checked(self):
        await self.prepare_question()
        self.ns["get_next_question"].return_value = None
        await self.submit("30000")
        self.ns["search"].assert_not_called()
        self.assertTrue(self.session["awaiting_no_results_action"])

    async def test_color_buttons_can_replace_color_after_results(self):
        self.catalog = pd.DataFrame([
            {"ID": "grey", "Категория": "диван", "Подкатегория": "модульный прямой", "Цвет": "Серый", "Цена": 50000},
            {"ID": "khaki", "Категория": "диван", "Подкатегория": "модульный прямой", "Цвет": "Хаки", "Цена": 50000},
            {"ID": "mixed", "Категория": "диван", "Подкатегория": "модульный прямой", "Цвет": "Бежевый, Пепельный", "Цена": 50000},
        ])
        self.ns["get_catalog"].return_value = self.catalog
        self.ns["get_next_question"].return_value = None
        self.ns["format_search_summary"] = Mock(return_value="Результаты")
        self.ns["search"].side_effect = lambda text, query: self.ns["filter_for_question"](
            self.catalog, query,
        ).to_dict("records")
        self.session["query"] = {"category": "диван", "sub_category": "модульный прямой", "min_price": 40000}
        await self.ns["send_question"](self.message(""), {
            "field": "color", "text": "Цвет?",
            "buttons": ["Серый", "Хаки", "Бежевый, Пепельный"],
        })
        for color, product_id in [("Серый", "grey"), ("Хаки", "khaki"), ("Бежевый, Пепельный", "mixed"), ("Серый", "grey")]:
            await self.submit(color)
            self.assertEqual(self.session["query"]["color"], normalize_colors(color))
            self.assertEqual(self.session["query"]["min_price"], 40000)
            self.assertEqual(self.session["search_results"][0]["ID"], product_id)
            self.assertIsNone(self.session["current_question"])
        self.ns["parse_query"].assert_not_called()

    async def test_repeated_color_with_no_results_can_be_retried(self):
        self.session["query"] = {"category": "диван", "color": "серый"}
        question = {"field": "color", "text": "Цвет?", "buttons": ["серый", "Хаки"]}
        await self.ns["send_question"](self.message(""), question)
        question = deepcopy(self.session["current_question_data"])
        conversation.clear_current_question(1)
        await self.submit("Хаки")
        self.assertTrue(self.session["awaiting_no_results_action"])
        self.ns["search"].assert_not_called()
        await self.submit(RETRY_ANSWER)
        self.assertEqual(self.session["query"]["color"], "серый")
        self.assertEqual(self.session["current_question"], "color")
        self.assertEqual(self.session["current_question_data"], question)


if __name__ == "__main__":
    unittest.main()
