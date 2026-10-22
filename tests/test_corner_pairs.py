"""Corner side pairs: parsing, both orientations, bounds, cache and offline dialogs."""
from contextlib import ExitStack
import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd

from services import catalog, conversation, query_parser, search
from services.dimensions import extract_dimension_pair
from services.formatter import format_search_summary
import test_customer_behavior_audit as customer_tests


def products():
    return pd.DataFrame([
        {"ID": identifier, "Категория": "Кухня", "Подкатегория": subcategory,
         "Размер": size, "Цвет": color, "Цена": 30000, "Название": identifier, "Фото": ""}
        for identifier, size, subcategory, color in (
            ("exact", "200x300", "Угловой", "Серый"),
            ("rotated", "300x200", "Угловая", "Белый"),
            ("smaller", "190x290", "Угловой", "Чёрный"),
            ("smaller_rotated", "290x190", "Угловой", "Бежевый"),
            ("too_wide", "210x290", "Угловой", "Красный"),
            ("too_long", "310x190", "Угловой", "Синий"),
            ("fraction", "200x300,5", "Угловой", "Рыжий"),
            ("straight", "200x300", "Прямой", "Зелёный"),
            ("empty", "", "Угловой", "Жёлтый"),
            ("one_side", "200", "Угловой", "Фиолетовый"),
        )
    ])


class CornerPairTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.catalog = products()
        self.catalog_reader = self.stack.enter_context(
            patch("services.query_parser.get_catalog", return_value=self.catalog))
        self.stack.enter_context(patch("services.query_parser.ask_llm", side_effect=AssertionError("No external AI")))

    def assert_results(self, query, expected):
        for function in (search.filter_products, search.filter_for_question):
            self.assertEqual(function(self.catalog, query)["ID"].tolist(), expected)

    def test_unnamed_sides_infer_corner_and_match_both_exact_orientations(self):
        query = query_parser.parse_query("кухня 2 на 3 метра")
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(query["corner_size_mode"], "exact")
        self.assert_results(query, ["exact", "rotated"])

    def test_explicit_corner_uses_same_exact_rule(self):
        self.assert_results(query_parser.parse_query("угловая кухня 200х300 см"), ["exact", "rotated"])

    def test_do_sets_upper_bounds_for_both_orientations(self):
        query = query_parser.parse_query("кухня до 2 на 3 метра")
        self.assertEqual(query["corner_size_mode"], "max")
        self.assert_results(query, ["exact", "rotated", "smaller", "smaller_rotated"])

    def test_reversed_query_order_gives_same_results(self):
        for text, expected in (
            ("кухня 3 на 2 метра", ["exact", "rotated"]),
            ("кухня до 3 на 2 метра", ["exact", "rotated", "smaller", "smaller_rotated"]),
        ):
            self.assert_results(query_parser.parse_query(text), expected)

    def test_budget_do_does_not_change_side_mode(self):
        query = query_parser.parse_query("кухня до 60000 руб 2 на 3 метра")
        self.assertEqual(query["max_price"], 60000)
        self.assertEqual(query["corner_size_mode"], "exact")
        self.assert_results(query, ["exact", "rotated"])

    def test_multiple_unit_notations(self):
        for measurement in ("2 на 3 метра", "200х300 см", "2000*3000 мм", "2 м × 300 см"):
            with self.subTest(measurement=measurement):
                self.assert_results(query_parser.parse_query("кухня " + measurement), ["exact", "rotated"])

    def test_decimal_sides_keep_exact_values(self):
        query = query_parser.parse_query("кухня 2,005 на 3.1 метра")
        self.assertEqual(query["dimension_pair"], (310, 200.5, "exact"))
        self.assertEqual(query["corner_size_mode"], "exact")

    def test_explicit_straight_subcategory_is_not_replaced(self):
        query = query_parser.parse_query("прямая кухня 2 на 3 метра")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertNotIn("corner_size_mode", query)
        self.assert_results(query, ["straight"])

    def test_non_corner_category_keeps_normal_dimensions(self):
        query = query_parser.parse_query("кровать 2 на 3 метра")
        self.assertIsNone(query["sub_category"])
        self.assertNotIn("corner_size_mode", query)

    def test_sofa_category_supports_corner_pairs(self):
        query = query_parser.parse_query("диван 2 на 3 метра")
        self.assertEqual(query["category"], "диван")
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(query["corner_size_mode"], "exact")

    def test_corner_subcategory_can_come_from_catalog(self):
        self.catalog_reader.return_value = self.catalog.assign(Категория="Шкаф")
        query = query_parser.parse_query("шкаф 2 на 3 метра")
        self.assertEqual(query["sub_category"], "Угловой")
        self.assertEqual(query["corner_size_mode"], "exact")

    def test_two_named_axes_infer_corner_without_swapping(self):
        query = query_parser.parse_query("кухня длина 200 см, ширина 300 см")
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(query["corner_size_mode"], "ranges")
        self.assert_results(query, ["exact", "smaller"])
        query = query_parser.parse_query("угловая кухня длина 200 см, ширина 300 см")
        self.assert_results(query, ["exact", "smaller"])

    def test_length_and_height_are_not_sides_of_a_corner(self):
        query = query_parser.parse_query("кухня длина 3 м, высота 2 м")
        self.assertEqual(query["sub_category"], "прямой")
        self.assertNotIn("dimension_pair", query)
        self.assertEqual(query["length_cm"], 300)
        self.assertEqual(query["height_cm"], 200)

    def test_named_axes_adjacent_to_compound_are_not_reinterpreted(self):
        for text in ("длина 2 на 3 метра", "шириной до 2х3 м", "2х3 м, длина 2 метра"):
            self.assertIsNone(extract_dimension_pair(text))

    def test_three_dimensions_do_not_infer_corner(self):
        query = query_parser.parse_query("кухня 2 на 3 на 2.4 метра")
        self.assertIsNone(query["sub_category"])
        self.assertNotIn("dimension_pair", query)
        self.assertEqual(query["height_cm"], 240)

    def test_extra_height_constraint_applies_after_side_rotation(self):
        self.catalog.loc[self.catalog["ID"] == "exact", "Размер"] = "200x300x225"
        self.catalog.loc[self.catalog["ID"] == "rotated", "Размер"] = "300x200x240"
        query = query_parser.parse_query("кухня 2 на 3 метра, высота до 230 см")
        self.assertEqual(query["corner_size_mode"], "exact")
        self.assert_results(query, ["exact"])

    def test_invalid_pair_requires_clarification(self):
        for text in ("кухня 0 на 3 м", "кухня -2 на 3 м"):
            query = query_parser.parse_query(text)
            self.assertIn("dimension_issues", query)
            self.assertNotIn("dimension_pair", query)

    def test_missing_columns_do_not_admit_unknown_products(self):
        query = query_parser.parse_query("кухня 2 на 3 метра")
        for column in ("Размер", "Подкатегория"):
            for function in (search.filter_products, search.filter_for_question):
                self.assertTrue(function(self.catalog.drop(columns=column), query).empty)

    def test_pair_is_preserved_until_category_is_selected(self):
        query = query_parser.parse_query("2 на 3 метра")
        self.assertNotIn("corner_size_mode", query)
        self.assertEqual(len(search.filter_for_question(self.catalog, query)), len(self.catalog))
        query["category"] = "кухня"
        query_parser.normalize_corner_query(query, self.catalog)
        self.assert_results(query, ["exact", "rotated"])

    def test_named_replacement_removes_pair_semantics(self):
        with patch("services.conversation.SESSIONS", {}):
            conversation.update_query(1, query_parser.parse_query("кухня 2 на 3 метра"))
            conversation.update_query(1, {"max_width_cm": 250})
            query = conversation.get_session(1)["query"]
            self.assertNotIn("dimension_pair", query)
            self.assertNotIn("corner_size_mode", query)
            self.assertNotIn("width_cm", query)

    def test_repeated_pair_can_change_exact_to_upper_bound(self):
        with patch("services.conversation.SESSIONS", {}):
            conversation.update_query(1, query_parser.parse_query("кухня 2 на 3 метра"))
            conversation.update_query(1, {"length_cm": 200, "width_cm": 300,
                                          "dimension_pair": (200, 300, "max")})
            query = conversation.get_session(1)["query"]
            query_parser.normalize_corner_query(query, self.catalog)
            self.assertEqual(query["corner_size_mode"], "max")

    def test_search_cache_distinguishes_pair_modes(self):
        exact = query_parser.parse_query("кухня 2 на 3 метра")
        maximum = query_parser.parse_query("кухня до 2 на 3 метра")
        with patch("services.search.get_cache", return_value=[{"ID": "cached"}]) as cached:
            search.search("query", exact)
            search.search("query", maximum)
        self.assertNotEqual(cached.call_args_list[0], cached.call_args_list[1])

    def test_summary_explains_exact_and_maximum_sides(self):
        exact = format_search_summary(query_parser.parse_query("кухня 2 на 3 метра"), 2)
        maximum = format_search_summary(query_parser.parse_query("кухня до 2 на 3 метра"), 4)
        self.assertIn("Стороны угла: 300 × 200 см", exact)
        self.assertNotIn("Длина: до", exact)
        self.assertIn("Стороны угла: до 300 × до 200 см", maximum)

    def test_next_question_buttons_use_both_matching_orientations(self):
        questions = pd.DataFrame([
            {"category": "кухня", "field": field, "question": field, "column": column, "order": index}
            for index, (field, column) in enumerate((
                ("sub_category", "Подкатегория"), ("length_cm", ""), ("width_cm", ""), ("color", "Цвет")))
        ])
        with patch("services.search.get_catalog", return_value=self.catalog), \
                patch("services.search.get_questions", return_value=questions):
            question = search.get_next_question(query_parser.parse_query("кухня 2 на 3 метра"))
        self.assertEqual(question["field"], "color")
        self.assertEqual(set(question["buttons"]), {"серый", "белый"})


class CornerPairJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(customer_tests.CustomerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(customer_tests.CustomerJourneys.tearDownClass.__func__)
    asyncTearDown = customer_tests.CustomerJourneys.asyncTearDown
    transport = customer_tests.CustomerJourneys.transport
    send = customer_tests.CustomerJourneys.send
    click = customer_tests.CustomerJourneys.click
    replies = customer_tests.CustomerJourneys.replies

    def setUp(self):
        customer_tests.CustomerJourneys.setUp(self)
        self.products = products()
        catalog.CATALOG_CACHE = self.products
        catalog.QUESTIONS_CACHE = pd.DataFrame([
            {"category": "*", "field": field, "question": field, "column": column, "order": index}
            for index, (field, column) in enumerate((
                ("category", "Категория"), ("sub_category", "Подкатегория"),
                ("length_cm", ""), ("width_cm", "")))
        ])
        self.stack.enter_context(patch("handlers.dialog.typing", new=AsyncMock()))

    async def test_free_text_pair_skips_subcategory_and_size_questions(self):
        await self.send("кухня 2 на 3 метра")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["exact", "rotated"])
        self.assertIsNone(conversation.get_current_question(1))
        await self.click("product:next:0")
        self.assertIn("rotated", self.replies()[-1].text)

    async def test_pair_answer_after_selecting_corner(self):
        await self.send("кухня")
        await self.send("угловой")
        self.assertEqual(conversation.get_current_question(1), "length_cm")
        await self.send("2 на 3 метра")
        self.assertEqual(conversation.get_session(1)["query"]["corner_size_mode"], "exact")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["exact", "rotated"])

    async def test_category_answer_after_pair_preserves_corner_semantics(self):
        await self.send("2 на 3 метра")
        self.assertEqual(conversation.get_current_question(1), "category")
        await self.send("кухня")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["exact", "rotated"])

    async def test_maximum_pair_answer_keeps_smaller_products(self):
        await self.send("кухня")
        await self.send("угловой")
        await self.send("до 2 на 3 метра")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)],
                         ["exact", "rotated", "smaller", "smaller_rotated"])

    async def test_retry_restores_size_question_and_accepts_new_pair(self):
        from keyboards.dynamic import RETRY_ANSWER
        await self.send("кухня")
        await self.send("угловой")
        await self.send("4 на 5 метров")
        self.assertTrue(conversation.get_session(1)["awaiting_no_results_action"])
        await self.send(RETRY_ANSWER)
        self.assertEqual(conversation.get_current_question(1), "length_cm")
        await self.send("2 на 3 метра")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["exact", "rotated"])


if __name__ == "__main__":
    unittest.main()
