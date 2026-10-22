"""Shared straight/corner inference for kitchens and sofas, including Telegram dialogs."""
import unittest
from unittest.mock import patch

import pandas as pd

from services import conversation, query_parser, search
import test_corner_pairs as corner_tests


class KitchenSofaShapeTests(unittest.TestCase):
    setUp = corner_tests.CornerPairTests.setUp
    assert_results = corner_tests.CornerPairTests.assert_results

    def test_single_value_and_single_range_choose_straight_for_both_categories(self):
        for category in ("кухня", "диван", "диваны"):
            for dimensions in ("3 метра", "от 2 до 3 метров", "200–300 см"):
                with self.subTest(category=category, dimensions=dimensions):
                    self.catalog["Категория"] = "Кухня" if category == "кухня" else "Диван"
                    query = query_parser.parse_query(f"{category} {dimensions}")
                    self.assertEqual(query["sub_category"], "прямой")
                    self.assertNotIn("corner_size_mode", query)
                    self.assert_results(query, ["straight"])

    def test_screenshot_range_ignores_empty_and_other_subcategories(self):
        self.catalog.loc[self.catalog["ID"] == "straight", "Размер"] = "400x60"
        for subtype in ("", None, "Раскладной", "Угловой"):
            product = self.catalog.iloc[0].to_dict()
            product.update(ID=str(subtype), Размер="400x200", Подкатегория=subtype)
            self.catalog.loc[len(self.catalog)] = product
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                self.catalog["Категория"] = category
                query = query_parser.parse_query(f"{category} от 3.5 до 5 метров")
                self.assertEqual(query["sub_category"], "прямой")
                self.assertEqual((query["min_length_cm"], query["max_length_cm"]), (350, 500))
                self.assert_results(query, ["straight"])

    def test_two_values_or_ranges_choose_corner_for_both_categories(self):
        for category in ("кухня", "диван"):
            self.catalog["Категория"] = category
            for dimensions, expected in (
                ("2 на 3 метра", ["exact", "rotated"]),
                ("180–200 см и 280–300 см", ["exact", "rotated", "smaller", "smaller_rotated"]),
            ):
                with self.subTest(category=category, dimensions=dimensions):
                    query = query_parser.parse_query(f"{category} {dimensions}")
                    self.assertEqual(query["sub_category"], "угловой")
                    self.assert_results(query, expected)

    def test_explicit_type_has_priority_over_side_count(self):
        for text, expected in (
            ("угловая кухня 3 метра", "угловой"),
            ("угловой диван 3 метра", "угловой"),
            ("прямая кухня 2 на 3 метра", "прямой"),
            ("прямой диван 2 на 3 метра", "прямой"),
            ("раскладной диван 3 метра", "раскладной"),
        ):
            with self.subTest(text=text):
                query = query_parser.parse_query(text)
                self.assertEqual(query["sub_category"], expected)
                self.assertNotIn("inferred_subcategory", query)

    def test_shape_inference_does_not_require_matching_catalog_rows(self):
        with patch("services.query_parser.get_catalog", return_value=pd.DataFrame()):
            for category in ("кухня", "диван"):
                for dimensions, expected in (("3 метра", "прямой"), ("2 на 3 метра", "угловой")):
                    with self.subTest(category=category, dimensions=dimensions):
                        query = query_parser.parse_query(f"{category} {dimensions}")
                        self.assertEqual(query["sub_category"], expected)

    def test_other_categories_keep_single_side_exclusion_without_choosing_straight(self):
        for category in ("шкаф", "кровать"):
            with self.subTest(category=category):
                query = query_parser.parse_query(f"{category} 3 метра")
                self.assertTrue(query["exclude_corner"])
                self.assertIsNone(query["sub_category"])

    def test_category_without_sizes_and_height_only_do_not_choose_shape(self):
        for category in ("кухня", "диван"):
            for dimensions in ("", "высотой до 240 см", "2х3х2.4 метра"):
                with self.subTest(category=category, dimensions=dimensions):
                    query = query_parser.parse_query(f"{category} {dimensions}")
                    self.assertIsNone(query["sub_category"])

    def test_changing_side_count_recomputes_inferred_shape(self):
        for category in ("кухня", "диван"):
            with self.subTest(category=category), patch("services.conversation.SESSIONS", {}):
                for text, expected in ((f"{category} 3 метра", "прямой"),
                                       ("2 на 3 метра", "угловой"), ("3 метра", "прямой")):
                    conversation.update_query(1, query_parser.parse_query(text))
                    query = conversation.get_session(1)["query"]
                    query_parser.normalize_corner_query(query, self.catalog)
                    self.assertEqual(query["sub_category"], expected)


class KitchenSofaShapeJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(corner_tests.CornerPairJourneys.setUpClass.__func__)
    tearDownClass = classmethod(corner_tests.CornerPairJourneys.tearDownClass.__func__)
    setUp = corner_tests.CornerPairJourneys.setUp
    asyncTearDown = corner_tests.CornerPairJourneys.asyncTearDown
    transport = corner_tests.CornerPairJourneys.transport
    send = corner_tests.CornerPairJourneys.send
    click = corner_tests.CornerPairJourneys.click
    replies = corner_tests.CornerPairJourneys.replies

    def set_category(self, category):
        conversation.clear_session(1)
        self.products["Категория"] = category

    async def test_screenshot_request_skips_type_question_despite_unknown_types(self):
        self.products.loc[self.products["ID"] == "straight", "Размер"] = "400x60"
        for subtype in ("", "Раскладной"):
            product = self.products.iloc[0].to_dict()
            product.update(ID=f"other-{subtype}", Размер="400x100", Подкатегория=subtype)
            self.products.loc[len(self.products)] = product
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                self.set_category(category)
                await self.send(f"{category} от 3.5 до 5 метров")
                self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
                self.assertIsNone(conversation.get_current_question(1))
                self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["straight"])

    async def test_corner_pair_skips_type_question_for_both_categories(self):
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                self.set_category(category)
                await self.send(f"{category} 2 на 3 метра")
                self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "угловой")
                self.assertIsNone(conversation.get_current_question(1))
                self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["exact", "rotated"])

    async def test_single_range_before_category_chooses_straight_after_category_answer(self):
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                self.set_category(category)
                await self.send("от 2 до 3 метров")
                self.assertEqual(conversation.get_current_question(1), "category")
                await self.send(category)
                self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
                self.assertIsNone(conversation.get_current_question(1))

    async def test_missing_straight_products_does_not_fall_back_to_other_types(self):
        self.products.loc[self.products["ID"] == "straight", "Подкатегория"] = ""
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                self.set_category(category)
                await self.send(f"{category} от 2 до 3 метров")
                session = conversation.get_session(1)
                self.assertEqual(session["query"]["sub_category"], "прямой")
                self.assertTrue(session["awaiting_no_results_action"])
                self.assertFalse(conversation.get_search_results(1))


if __name__ == "__main__":
    unittest.main()
