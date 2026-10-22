"""Размеры: локальный разбор, фильтры, кэш и диалог без внешних сервисов."""
import ast
from pathlib import Path
import unittest
from unittest.mock import Mock

import pandas as pd

from services.dimensions import parse_dimension_constraints, extract_dimension_values
from services import conversation
from services.card_settings import get_search_limit
import test_no_results_dialog as dialog_tests
from test_no_results_dialog import load_functions

ROOT = Path(__file__).resolve().parents[1]


def parser_namespace():
    ns = {"print": lambda *args: None, "parse_dimension_constraints": parse_dimension_constraints,
          "extract_dimension_values": extract_dimension_values, "get_search_limit": get_search_limit}
    exec((ROOT / "services/dictionaries.py").read_text(encoding="utf-8"), ns)
    tree = ast.parse((ROOT / "services/query_parser.py").read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if not (
        isinstance(node, ast.ImportFrom) and node.module.startswith("services.")
        and node.module not in ("services.mechanisms", "services.dimensions", "services.colors")
    )]
    exec(compile(tree, "services/query_parser.py", "exec"), ns)
    ns["get_catalog"] = Mock(return_value=pd.DataFrame())
    ns["ask_llm"] = Mock(side_effect=AssertionError("Unexpected network request"))
    return ns


class DimensionTests(unittest.TestCase):
    def setUp(self):
        self.ns = parser_namespace()

    def test_approved_examples_and_units(self):
        cases = [
            ("Диван шириной от 180 до 220 см", {"min_width_cm": 180, "max_width_cm": 220}),
            ("Шкаф высотой до 240 см", {"max_height_cm": 240}),
            ("Стол длиной от 1,2 м", {"min_length_cm": 120}),
            ("Комод глубиной от 40 до 50 см, шириной до 100 см",
             {"min_depth_cm": 40, "max_depth_cm": 50, "max_width_cm": 100}),
            ("ширина от 180 до 220", {"min_width_cm": 180, "max_width_cm": 220}),
            ("высота от 1.8 м до 2200 мм", {"min_height_cm": 180, "max_height_cm": 220}),
            ("глубина от 400 до 505 мм", {"min_depth_cm": 40, "max_depth_cm": 50.5}),
            ("длина от 180 до 180 см", {"min_length_cm": 180, "max_length_cm": 180}),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                constraints, _, issues = parse_dimension_constraints(text)
                self.assertEqual(constraints, expected)
                self.assertEqual(issues, [])

    def test_prices_remain_independent(self):
        result = self.ns["parse_query"]("серый диван шириной от 180 до 220 см от 20 до 45 тыс")
        self.assertEqual(result["min_width_cm"], 180)
        self.assertEqual(result["max_width_cm"], 220)
        self.assertEqual(result["min_price"], 20000)
        self.assertEqual(result["max_price"], 45000)
        self.assertEqual(result["length_cm"], 0)
        self.assertEqual(result["color"], "серый")
        result = self.ns["parse_query"]("шкаф высотой до 240")
        self.assertIsNone(result["max_price"])

    def test_ambiguity_and_invalid_bounds(self):
        for text, kind in [("ширина от 220 до 180 см", "range"),
                           ("глубина до -10 см", "range"),
                           ("высота от 0 до 200", "range")]:
            with self.subTest(text=text):
                self.assertEqual(parse_dimension_constraints(text)[2][0]["kind"], kind)
        self.assertEqual(parse_dimension_constraints("от 180 до 220 см", "width_cm")[0],
                         {"min_width_cm": 180, "max_width_cm": 220})

    def test_single_and_compound_sizes_are_preserved(self):
        self.assertEqual(self.ns["extract_dimensions"]("260x160x225x55"), (260, 160, 225, 55))
        self.assertEqual(self.ns["extract_dimensions"]("3 метра"), (300, 0, 0, 0))
        self.assertEqual(self.ns["parse_query"]("шкаф шириной 120 см")["width_cm"], 120)

    def test_compound_order_and_explicit_units(self):
        for text, expected in [
            ("3*2 метра", (300, 200, 0, 0)),
            ("300х200 см", (300, 200, 0, 0)),
            ("3 × 2 м", (300, 200, 0, 0)),
            ("3 на 2 метра", (300, 200, 0, 0)),
            ("3000*2000 мм", (300, 200, 0, 0)),
            ("3*2 см", (3, 2, 0, 0)),
            ("3 м * 200 см", (300, 200, 0, 0)),
            ("2,5*1,8*0,9 м", (250, 180, 90, 0)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(extract_dimension_values(text), expected)
                parsed = self.ns["parse_query"]("диван " + text)
                self.assertEqual(parsed["length_cm"], expected[0])
                self.assertEqual(parsed["width_cm"], expected[1])

    def test_length_and_width_are_not_interchanged_in_catalog_filter(self):
        load_functions("services/search.py", {"apply_dimension_filters"}, self.ns)
        catalog = pd.DataFrame({"Размер": ["300*200", "200*300", "310*190"]})
        result = self.ns["apply_dimension_filters"](catalog, {"length_cm": 300, "width_cm": 200})
        self.assertEqual(result.index.tolist(), [0])

    def test_filters_include_boundaries_and_exclude_missing_sizes(self):
        load_functions("services/search.py", {"apply_dimension_filters", "filter_products",
                       "filter_for_question", "_text_match", "_subcategory_match"}, self.ns)
        catalog = pd.DataFrame([
            {"ID": str(i), "Размер": size, "Категория": "диван", "Цена": price}
            for i, (size, price) in enumerate([
                ("260x179x90x50", 30000), ("260x180x90x50", 30000),
                ("260x220x90x50", 30000), ("260x221x90x50", 30000),
                (None, 30000), ("260", 30000), ("260x200x90x60", 30000),
                ("260x200x90x50", 60000),
            ])
        ])
        params = {"category": "диван", "min_width_cm": 180, "max_width_cm": 220,
                  "max_depth_cm": 50, "max_price": 45000}
        for function in ("filter_products", "filter_for_question"):
            self.assertEqual(self.ns[function](catalog, params)["ID"].tolist(), ["1", "2"])
        self.assertTrue(self.ns["apply_dimension_filters"](catalog.drop(columns="Размер"), params).empty)
        self.assertEqual(len(self.ns["apply_dimension_filters"](catalog, {})), len(catalog))

    def test_summary_and_cache_include_ranges(self):
        load_functions("services/formatter.py", {"format_search_summary"}, self.ns)
        summary = self.ns["format_search_summary"]({"min_width_cm": 180, "max_width_cm": 220}, 2)
        self.assertIn("Ширина: от 180 до 220 см", summary)
        load_functions("services/search.py", {"search"}, self.ns)
        self.ns["get_cache"] = Mock(return_value=[{"ID": "cached"}])
        self.ns["search"]("диван", {"min_width_cm": 180})
        self.ns["search"]("диван", {"min_width_cm": 200})
        calls = self.ns["get_cache"].call_args_list
        self.assertNotEqual(calls[0], calls[1])

    def test_new_dimension_answer_replaces_old_bounds(self):
        conversation.clear_session(55)
        conversation.update_query(55, {"min_width_cm": 180, "max_width_cm": 220})
        conversation.update_query(55, {"max_width_cm": 200})
        self.assertEqual(conversation.get_session(55)["query"], {"max_width_cm": 200})

    def test_fractional_catalog_size_is_not_rounded_into_range(self):
        load_functions("services/search.py", {"apply_dimension_filters"}, self.ns)
        catalog = pd.DataFrame({"Размер": ["260x220x90", "260x220,5x90"]})
        result = self.ns["apply_dimension_filters"](catalog, {"max_width_cm": 220})
        self.assertEqual(result.index.tolist(), [0])

    def test_range_counts_as_answer_to_size_question(self):
        self.ns["pd"] = pd
        load_functions("services/search.py", {"get_next_question"}, self.ns)
        self.ns["get_questions"] = Mock(return_value=pd.DataFrame([
            {"category": "диван", "field": "width_cm", "question": "Ширина?", "order": 1},
            {"category": "диван", "field": "color", "question": "Цвет?", "order": 2},
        ]))
        question = self.ns["get_next_question"]({"category": "диван", "min_width_cm": 180})
        self.assertEqual(question["field"], "color")


class DimensionDialogTests(unittest.IsolatedAsyncioTestCase):
    message = dialog_tests.NoResultsDialogTests.message
    submit = dialog_tests.NoResultsDialogTests.submit

    def setUp(self):
        dialog_tests.NoResultsDialogTests.setUp(self)
        parser = parser_namespace()
        self.ns["parse_query"] = parser["parse_query"]
        self.ns["extract_dimensions"] = parser["extract_dimensions"]
        self.catalog["Размер"] = "260x200x90x50"

    async def test_dimension_question_accepts_range(self):
        await self.ns["send_question"](self.message(""), {
            "field": "width_cm", "text": "Ширина?", "buttons": []})
        await self.submit("от 180 до 220 см")
        self.assertEqual(self.session["query"]["min_width_cm"], 180)
        self.assertEqual(self.session["query"]["max_width_cm"], 220)

    async def test_unlabeled_range_defaults_to_length_without_question(self):
        await self.submit("диван от 250 до 300 см до 60000 руб")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["category"], "диван")
        self.assertEqual(query["max_price"], 60000)
        self.assertEqual(query["min_length_cm"], 250)
        self.assertEqual(query["max_length_cm"], 300)
        self.assertNotIn("pending_dimensions", conversation.get_session(1))

    async def test_compound_answer_always_means_length_then_width(self):
        for field in ("length_cm", "width_cm"):
            await self.ns["send_question"](self.message(""), {
                "field": field, "text": "Размер из questions", "buttons": []})
            await self.submit("3*2 метра")
            self.assertEqual(self.session["query"]["length_cm"], 300)
            self.assertEqual(self.session["query"]["width_cm"], 200)

    async def test_initial_category_question_accepts_full_query(self):
        await self.ns["send_question"](self.message(""), {
            "field": "category", "text": "Вопрос из questions", "buttons": []})
        await self.submit("диван 3*2 метра")
        self.assertEqual(self.session["query"]["category"], "диван")
        self.assertEqual(self.session["query"]["length_cm"], 300)
        self.assertEqual(self.session["query"]["width_cm"], 200)

    async def test_reversed_range_can_be_corrected(self):
        await self.submit("диван шириной от 220 до 180 см до 60000 руб")
        await self.submit("от 180 до 220 см")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["max_price"], 60000)
        self.assertEqual(query["max_width_cm"], 220)
