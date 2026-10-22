"""An explicit 'any color' answer skips only the color filter."""
import unittest
from unittest.mock import patch

import pandas as pd

from handlers.dialog import normalize_answer
from services import catalog, conversation, query_parser, search
from services.colors import ANY_COLOR, normalize_colors, normalize_color_filter
from services.formatter import format_search_summary
import test_corner_pairs as corner_tests


def products():
    return pd.DataFrame([
        {"ID": identifier, "Название": identifier, "Категория": category, "Подкатегория": subtype,
         "Цвет": color, "Цена": price, "Размер": size, "Материал": material, "Фото": ""}
        for identifier, color, price, category, subtype, size, material in (
            ("grey", "Серый", 100, "Кухня", "Прямой", "300x60", "Ткань"),
            ("white", "Белый", 120, "Кухня", "Прямой", "300x60", "Дерево"),
            ("unknown", "", 140, "Кухня", "Прямой", "300x60", "Букле"),
            ("other_category", "Белый", 100, "Диван", "Прямой", "300x60", "Ткань"),
            ("expensive", "Белый", 900, "Кухня", "Прямой", "300x60", "Ткань"),
            ("corner", "Белый", 100, "Кухня", "Угловой", "300x200", "Ткань"),
            ("large", "Белый", 100, "Кухня", "Прямой", "400x60", "Ткань"),
        )
    ])


class AnyColorTests(unittest.TestCase):
    def test_answer_aliases_are_canonical_but_product_values_are_unchanged(self):
        for value in ("любой", " ЛЮБОЙ ", "любой цвет", "цвет любой", "ЦВЕТ   ЛЮБОЙ"):
            with self.subTest(value=value):
                self.assertEqual(normalize_color_filter(value), ANY_COLOR)
                self.assertEqual(normalize_answer("color", value), ANY_COLOR)
        self.assertEqual(normalize_color_filter("Белый, Дуб Вотан"), "белый, дуб вотан")
        self.assertEqual(normalize_colors("Любой цвет"), "любой цвет")
        self.assertEqual(normalize_color_filter(None), "")

    def test_initial_query_and_bare_answer_are_recognized_without_llm(self):
        with patch("services.query_parser.get_catalog", return_value=products()), \
                patch("services.query_parser.ask_llm", side_effect=AssertionError("No external AI")):
            for text in ("ЛЮБОЙ", "любой цвет", "цвет любой", "кухня любой цвет", "кухня цвет любой до 200 руб"):
                with self.subTest(text=text):
                    self.assertEqual(query_parser.parse_query(text)["color"], ANY_COLOR)
            self.assertEqual(query_parser.find_color("любой диван"), None)
            self.assertEqual(query_parser.find_color("кухня белый, любой цвет"), "белый")
            self.assertEqual(query_parser.find_color("кухня любойцвет"), None)

    def test_both_filters_skip_color_and_preserve_all_other_conditions(self):
        conditions = {"category": "кухня", "sub_category": "прямой", "max_price": 200, "length_cm": 300}
        for column in ("Цвет", "search_color"):
            frame = products().rename(columns={"Цвет": column})
            for function in (search.filter_products, search.filter_for_question):
                for value in ("любой", "ЛЮБОЙ", "любой цвет", "цвет любой"):
                    with self.subTest(function=function.__name__, column=column, value=value):
                        result = function(frame, dict(conditions, color=value))
                        self.assertEqual(result["ID"].tolist(), ["grey", "white", "unknown"])
                self.assertEqual(function(frame, dict(conditions, color="белый"))["ID"].tolist(), ["white"])
        without_colors = products().drop(columns="Цвет")
        self.assertEqual(search.filter_products(without_colors, dict(conditions, color=ANY_COLOR))["ID"].tolist(),
                         ["grey", "white", "unknown"])

    def test_next_question_does_not_ask_color_and_uses_all_matching_products(self):
        questions = pd.DataFrame([
            {"category": "*", "field": "color", "question": "Цвет?", "column": "Цвет", "order": 0},
            {"category": "*", "field": "material", "question": "Материал?", "column": "Материал", "order": 1},
        ])
        with patch("services.search.get_catalog", return_value=products()), \
                patch("services.search.get_questions", return_value=questions):
            question = search.get_next_question({"category": "кухня", "sub_category": "прямой",
                                                 "max_price": 200, "length_cm": 300, "color": ANY_COLOR})
        self.assertEqual(question["field"], "material")
        self.assertEqual(set(question["buttons"]), {"Ткань", "Дерево", "Букле"})

    def test_cache_canonicalizes_any_color_aliases(self):
        with patch("services.search.get_cache", return_value=[{"ID": "cached"}]) as get_cache:
            for value in ("ЛЮБОЙ", "любой цвет", "цвет любой"):
                search.search("", {"color": value})
        self.assertEqual(len({call.args[0] for call in get_cache.call_args_list}), 1)

    def test_summary_shows_any_color(self):
        self.assertIn("Цвет: любой", format_search_summary({"color": ANY_COLOR}, 3))


class AnyColorJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(corner_tests.CornerPairJourneys.setUpClass.__func__)
    tearDownClass = classmethod(corner_tests.CornerPairJourneys.tearDownClass.__func__)
    asyncTearDown = corner_tests.CornerPairJourneys.asyncTearDown
    transport = corner_tests.CornerPairJourneys.transport
    send = corner_tests.CornerPairJourneys.send
    click = corner_tests.CornerPairJourneys.click
    replies = corner_tests.CornerPairJourneys.replies

    def setUp(self):
        corner_tests.CornerPairJourneys.setUp(self)
        self.products = products()
        catalog.CATALOG_CACHE = self.products
        self.set_questions("color")

    def set_questions(self, *fields):
        columns = {"color": "Цвет", "material": "Материал"}
        catalog.QUESTIONS_CACHE = pd.DataFrame([
            {"category": "*", "field": field, "question": field, "column": columns[field], "order": order}
            for order, field in enumerate(fields)
        ])

    async def test_any_answer_moves_to_next_question_and_keeps_budget_and_dimensions(self):
        self.set_questions("color", "material")
        await self.send("прямая кухня до 200 руб длина до 300 см")
        self.assertEqual(conversation.get_current_question(1), "color")
        rows = [[button.text for button in row] for row in self.replies()[-1].reply_markup.keyboard]
        self.assertEqual(rows[:2], [["Любой цвет"], ["серый", "белый"]])
        await self.send(rows[0][0])
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["color"], ANY_COLOR)
        self.assertEqual(query["max_price"], 200)
        self.assertEqual(query["max_length_cm"], 300)
        self.assertEqual(conversation.get_current_question(1), "material")
        self.assertEqual(set(conversation.get_session(1)["current_question_data"]["buttons"]),
                         {"Ткань", "Дерево", "Букле"})

    async def test_back_to_color_keeps_one_full_width_any_button_and_repeated_button_works(self):
        self.set_questions("color", "material")
        await self.send("прямая кухня до 200 руб длина до 300 см")
        await self.send("Любой цвет")
        await self.send("⬅ Назад")
        self.assertEqual(conversation.get_current_question(1), "color")
        rows = [[button.text for button in row] for row in self.replies()[-1].reply_markup.keyboard]
        self.assertEqual(rows[:2], [["Любой цвет"], ["серый", "белый"]])
        self.assertEqual(sum(row.count("Любой цвет") for row in rows), 1)
        await self.send("белый")
        await self.send("Дерево")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["white"])
        # The keyboard of the last question is material; the color phrase is parsed as a new condition.
        await self.send("Любой цвет")
        self.assertEqual(conversation.get_session(1)["query"]["color"], ANY_COLOR)
        self.assertEqual(conversation.get_session(1)["query"]["material"], "Дерево")

    async def test_first_query_with_any_color_shows_results_and_actual_product_colors(self):
        await self.send("прямая кухня любой цвет до 200 руб длина до 300 см")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["grey", "white", "unknown"])
        self.assertIsNone(conversation.get_current_question(1))
        self.assertTrue(any("Цвет: любой" in reply.text for reply in self.replies()))
        self.assertIn("серый", self.replies()[-1].text)
        self.assertNotIn("Цвет:</b> любой", self.replies()[-1].text)

    async def test_any_after_results_clears_previous_color_and_specific_color_restores_filter(self):
        await self.send("прямая кухня серый до 200 руб длина до 300 см")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["grey"])
        await self.send("любой")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["grey", "white", "unknown"])
        self.assertEqual(conversation.get_session(1)["query"]["color"], ANY_COLOR)
        await self.send("БЕЛЫЙ")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["color"], "белый")
        self.assertEqual(query["max_price"], 200)
        self.assertEqual(query["max_length_cm"], 300)
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["white"])

    async def test_all_answer_spellings_finish_color_question(self):
        for value in ("любой цвет", "цвет любой", "  ЛЮБОЙ  "):
            with self.subTest(value=value):
                await self.send("прямая кухня до 200 руб длина до 300 см")
                self.assertEqual(conversation.get_current_question(1), "color")
                await self.send(value)
                self.assertEqual(conversation.get_session(1)["query"]["color"], ANY_COLOR)
                self.assertIsNone(conversation.get_current_question(1))
                self.assertEqual(len(conversation.get_search_results(1)), 3)


if __name__ == "__main__":
    unittest.main()
