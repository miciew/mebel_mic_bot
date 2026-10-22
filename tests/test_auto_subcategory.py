"""Choose the only matching subcategory without a redundant Telegram question."""
import unittest
from unittest.mock import patch

import pandas as pd

from services import catalog, conversation, query_parser, search
import test_corner_pairs as corner_tests


class AutoSubcategoryTests(unittest.TestCase):
    setUp = corner_tests.CornerPairTests.setUp

    def filtered(self, text="кухня от 3 до 4 метров"):
        query = query_parser.parse_query(text)
        filtered = search.filter_for_question(self.catalog, query)
        # Test the generic fallback independently of shape inference in the parser.
        query.pop("sub_category", None)
        query.pop("inferred_subcategory", None)
        return query, filtered

    def test_unique_type_is_saved_like_explicit_user_selection(self):
        query, filtered = self.filtered()
        self.assertTrue(search.auto_select_subcategory(query, filtered))
        query_parser.normalize_corner_query(query, self.catalog)
        self.assertEqual(query["sub_category"], "прямой")
        self.assertNotIn("inferred_subcategory", query)
        self.assertNotIn("exclude_corner", query)
        self.assertEqual(search.filter_products(self.catalog, query)["ID"].tolist(), ["straight"])

    def test_explicit_subcategory_is_never_overwritten(self):
        query = {"category": "кухня", "sub_category": "угловой"}
        self.assertFalse(search.auto_select_subcategory(query, self.catalog[self.catalog["ID"] == "straight"]))
        self.assertEqual(query["sub_category"], "угловой")

    def test_legacy_explicit_subcategory_is_also_respected(self):
        query = {"category": "кухня", "subcategory": "угловой"}
        self.assertFalse(search.auto_select_subcategory(query, self.catalog[self.catalog["ID"] == "straight"]))
        self.assertNotIn("sub_category", query)

    def test_several_types_still_require_customer_choice(self):
        query = {"category": "кухня"}
        self.assertFalse(search.auto_select_subcategory(query, self.catalog))
        self.assertNotIn("sub_category", query)

    def test_empty_unknown_or_missing_subcategory_is_not_guessed(self):
        for values in ([], [None], [""], ["Прямой", None], ["Прямой", "nan"], ["Прямой", " "]):
            with self.subTest(values=values):
                query = {"category": "кухня"}
                self.assertFalse(search.auto_select_subcategory(query, pd.DataFrame({"Подкатегория": values})))
                self.assertNotIn("sub_category", query)
        self.assertFalse(search.auto_select_subcategory({"category": "кухня"}, pd.DataFrame([{"ID": "A"}])))

    def test_category_must_be_known_before_subcategory_is_selected(self):
        query = {}
        self.assertFalse(search.auto_select_subcategory(query, self.catalog.iloc[-3:-2]))
        self.assertEqual(query, {})

    def test_equivalent_gender_and_case_variants_count_as_one_type(self):
        query = {"category": "кухня"}
        filtered = pd.DataFrame({"Подкатегория": ["Прямой", " ПРЯМОЙ ", "Прямая"]})
        self.assertTrue(search.auto_select_subcategory(query, filtered))
        self.assertEqual(query["sub_category"], "прямой")

    def test_search_subcategory_column_is_supported(self):
        query = {"category": "кухня"}
        self.assertTrue(search.auto_select_subcategory(query, pd.DataFrame({"search_subcategory": ["Прямой"]})))
        self.assertEqual(query["sub_category"], "прямой")

    def test_next_question_uses_the_selected_subcategory_branch(self):
        query, filtered = self.filtered()
        search.auto_select_subcategory(query, filtered)
        questions = pd.DataFrame([
            {"category": "кухня", "sub_category": "", "field": "sub_category", "question": "Тип?", "order": 0},
            {"category": "кухня", "sub_category": "прямой", "field": "material", "question": "Материал прямой кухни?", "order": 1},
            {"category": "кухня", "sub_category": "угловой", "field": "color", "question": "Цвет угловой кухни?", "order": 1},
        ])
        with patch("services.search.get_catalog", return_value=self.catalog), \
                patch("services.search.get_questions", return_value=questions):
            question = search.get_next_question(query)
        self.assertEqual(question["field"], "material")
        self.assertEqual(question["text"], "Материал прямой кухни?")


class AutoSubcategoryJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(corner_tests.CornerPairJourneys.setUpClass.__func__)
    tearDownClass = classmethod(corner_tests.CornerPairJourneys.tearDownClass.__func__)
    setUp = corner_tests.CornerPairJourneys.setUp
    asyncTearDown = corner_tests.CornerPairJourneys.asyncTearDown
    transport = corner_tests.CornerPairJourneys.transport
    send = corner_tests.CornerPairJourneys.send
    click = corner_tests.CornerPairJourneys.click
    replies = corner_tests.CornerPairJourneys.replies

    async def test_original_request_shows_products_without_subcategory_buttons(self):
        await self.send("кухня от 3 до 4  метров")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
        self.assertEqual([product["ID"] for product in conversation.get_search_results(1)], ["straight"])
        self.assertIsNone(conversation.get_current_question(1))
        self.assertFalse(any(reply.text == "sub_category" for reply in self.replies()))

    async def test_next_ordinary_question_is_still_asked(self):
        catalog.QUESTIONS_CACHE = pd.DataFrame([
            {"category": "*", "field": "sub_category", "question": "Тип?", "column": "Подкатегория", "order": 0},
            {"category": "*", "field": "color", "question": "Цвет?", "column": "Цвет", "order": 1},
        ])
        await self.send("кухня от 3 до 4 метров")
        self.assertEqual(conversation.get_current_question(1), "color")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
        self.assertEqual(self.replies()[-1].text, "Цвет?")

    async def test_multiple_noncorner_types_keep_buttons(self):
        product = self.products.iloc[0].to_dict()
        product.update(ID="folding", Название="Раскладная", Подкатегория="Раскладной", Размер="350x80")
        self.products.loc[len(self.products)] = product
        self.products["Категория"] = "Шкаф"
        await self.send("шкаф от 3 до 4 метров")
        self.assertEqual(conversation.get_current_question(1), "sub_category")
        question = conversation.get_session(1)["current_question_data"]
        self.assertEqual(set(question["buttons"]), {"Прямой", "Раскладной"})
        self.assertFalse(conversation.get_session(1)["query"].get("sub_category"))

    async def test_no_questions_still_saves_the_only_subcategory(self):
        catalog.QUESTIONS_CACHE = pd.DataFrame()
        await self.send("кухня от 3 до 4 метров")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
        self.assertEqual([product["ID"] for product in conversation.get_search_results(1)], ["straight"])

    async def test_other_filters_can_leave_only_one_subcategory(self):
        self.products.loc[self.products["Подкатегория"] != "Прямой", "Цена"] = 50000
        await self.send("кухня до 35000 руб")
        self.assertEqual(conversation.get_session(1)["query"]["sub_category"], "прямой")
        self.assertEqual(conversation.get_current_question(1), "length_cm")


if __name__ == "__main__":
    unittest.main()
