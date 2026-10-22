"""Вопросы задаются только по строкам листа questions."""
import unittest
from collections import Counter
from unittest.mock import Mock, AsyncMock
from types import SimpleNamespace

import pandas as pd

from test_no_results_dialog import load_functions
from services.colors import normalize_colors


class SheetQuestionTests(unittest.TestCase):
    def setUp(self):
        self.catalog = pd.DataFrame({"Категория": ["кухня", "диван"]})
        self.ns = {
            "pd": pd, "Counter": Counter, "print": lambda *args: None,
            "get_catalog": Mock(return_value=self.catalog),
            "get_questions": Mock(return_value=pd.DataFrame()),
            "filter_for_question": lambda df, query: df,
            "normalize_colors": normalize_colors,
        }
        load_functions("services/search.py", {"get_next_question", "get_buttons_from_catalog"}, self.ns)

    def test_no_hardcoded_question_when_sheet_empty(self):
        self.assertIsNone(self.ns["get_next_question"]({}))
        self.assertIsNone(self.ns["get_next_question"]({"category": "кухня"}))

    def test_initial_question_text_and_buttons_come_from_sheet(self):
        self.ns["get_questions"].return_value = pd.DataFrame([
            {"category": "*", "field": "category", "question": "Текст из таблицы",
             "order": 0, "column": "Категория"},
        ])
        question = self.ns["get_next_question"]({})
        self.assertEqual(question["text"], "Текст из таблицы")
        self.assertEqual(question["buttons"], ["кухня", "диван"])

    def test_order_and_presence_depend_only_on_rows(self):
        rows = [
            {"category": "кухня", "field": "length_cm", "question": "Длина из таблицы", "order": 20},
            {"category": "кухня", "field": "width_cm", "question": "Ширина из таблицы", "order": 10},
        ]
        self.ns["get_questions"].return_value = pd.DataFrame(rows)
        self.assertEqual(self.ns["get_next_question"]({"category": "кухня"})["field"], "width_cm")
        self.assertIsNone(self.ns["get_next_question"]({
            "category": "кухня", "length_cm": 300, "width_cm": 200}))
        self.ns["get_questions"].return_value = pd.DataFrame(rows[:1])
        self.assertIsNone(self.ns["get_next_question"]({"category": "кухня", "length_cm": 300}))


class SearchMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_search_uses_sheet_question(self):
        question = {"field": "category", "text": "Из Google Sheets", "buttons": ["кухня"]}
        ns = {
            "Message": object, "clear_session": Mock(), "create_session": Mock(),
            "add_question_history": Mock(), "get_next_question": Mock(return_value=question),
            "send_question": AsyncMock(), "main_menu": None,
            "get_catalog": Mock(return_value=pd.DataFrame({"Категория": ["кухня"]})),
        }
        load_functions("handlers/menu.py", {"start_search"}, ns)
        message = SimpleNamespace(from_user=SimpleNamespace(id=1), answer=AsyncMock())
        await ns["start_search"](message)
        ns["send_question"].assert_awaited_once_with(message, question)
        message.answer.assert_not_called()
