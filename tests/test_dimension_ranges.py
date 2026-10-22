"""Regression coverage for unnamed ranges and clarification without data loss."""
import unittest

from services.dimensions import parse_dimension_constraints, resolve_dimension_clarification
from services import conversation
import test_dimensions
from test_dimensions import parser_namespace


class DimensionRangeTests(unittest.TestCase):
    def test_two_ranges_are_length_and_width_even_when_answering_width(self):
        for field in (None, "length_cm", "width_cm", "height_cm"):
            with self.subTest(field=field):
                values, _, issues = parse_dimension_constraints(
                    "кухня от 3.9 до 3.95 м и от 2.70 до 2.8 м", field)
                self.assertEqual(values, {"min_length_cm": 390, "max_length_cm": 395,
                                          "min_width_cm": 270, "max_width_cm": 280})
                self.assertEqual(issues, [])

    def test_explicit_names_override_order(self):
        values, _, issues = parse_dimension_constraints(
            "ширина от 2,70 до 2,8 м, длина от 3,9 до 3,95 м")
        self.assertEqual(values, {"min_length_cm": 390, "max_length_cm": 395,
                                  "min_width_cm": 270, "max_width_cm": 280})
        self.assertEqual(issues, [])

    def test_single_range_keeps_question_context(self):
        for default, expected in ((None, "length_cm"), ("width_cm", "width_cm")):
            values, _, issues = parse_dimension_constraints("от 2.7 до 2.8 м", default)
            self.assertEqual(values, {"min_" + expected: 270, "max_" + expected: 280})
            self.assertEqual(issues, [])

    def test_explicit_centimeters_not_guessed_as_meters(self):
        values, _, issues = parse_dimension_constraints("от 3.9 до 3.95 см и от 2.7 до 2.8 м")
        self.assertEqual(values["min_length_cm"], 3.9)
        self.assertEqual(values["max_length_cm"], 3.95)
        self.assertEqual(values["min_width_cm"], 270)
        self.assertEqual(issues, [])

    def test_price_range_not_assigned_to_width(self):
        query = parser_namespace()["parse_query"]("кухня от 3.9 до 3.95 м от 20000 до 50000 рублей")
        self.assertEqual(query["min_length_cm"], 390)
        self.assertEqual(query["min_price"], 20000)
        self.assertEqual(query["max_price"], 50000)
        self.assertNotIn("min_width_cm", query)

    def test_complementary_bounds_and_identical_repetition(self):
        for text in ("длина от 390 см, длина до 395 см",
                     "длина от 390 до 395 см, длина от 390 до 395 см"):
            values, _, issues = parse_dimension_constraints(text)
            self.assertEqual(values, {"min_length_cm": 390, "max_length_cm": 395})
            self.assertEqual(issues, [])

    def test_conflicting_ranges_do_not_overwrite_first(self):
        values, _, issues = parse_dimension_constraints(
            "длина от 390 до 395 см, длина от 270 до 280 см")
        self.assertEqual(values, {"min_length_cm": 390, "max_length_cm": 395})
        self.assertEqual(issues[0]["kind"], "conflict")

    def test_conflicting_split_bounds_require_clarification(self):
        _, _, issues = parse_dimension_constraints("длина от 390 см, длина до 280 см")
        self.assertEqual(issues[0]["kind"], "conflict")

    def test_three_unnamed_ranges_ask_for_names_and_keep_budget(self):
        text = "кухня от 3.9 до 3.95 м до 60000 руб и от 2.7 до 2.8 м и от 2 до 2.4 м"
        _, _, issues = parse_dimension_constraints(text)
        self.assertEqual(issues[0]["kind"], "axes")
        answer = "длина от 3.9 до 3.95 м, ширина от 2.7 до 2.8 м, высота от 2 до 2.4 м"
        corrected = resolve_dimension_clarification(text, issues[0], answer)
        query = parser_namespace()["parse_query"](corrected)
        self.assertNotIn("dimension_issues", query)
        self.assertEqual(query["max_price"], 60000)
        self.assertEqual(query["max_height_cm"], 240)

    def test_compound_replacement_keeps_other_axis(self):
        text = "кухня 390*275 см, длина 395 см"
        _, _, issues = parse_dimension_constraints(text)
        corrected = resolve_dimension_clarification(text, issues[0], "новая длина")
        values, _, issues = parse_dimension_constraints(corrected)
        self.assertEqual(values, {"length_cm": 395, "width_cm": 275})
        self.assertEqual(issues, [])

    def test_invalid_clarification_does_not_change_original(self):
        text = "длина от 390 до 395 см, длина от 270 до 280 см"
        _, _, issues = parse_dimension_constraints(text)
        for answer in ("не знаю", "длина от 400 до 300 см"):
            self.assertIsNone(resolve_dimension_clarification(text, issues[0], answer))

    def test_repair_of_paired_range_preserves_neighbour_axis(self):
        for default in (None, "width_cm"):
            for text, answer in (
                ("от 3.95 до 3.9 м и от 2.7 до 2.8 м", "от 3.9 до 3.95 м"),
                ("от 3.9 до 3.95 м и от 2.8 до 2.7 м", "от 2.7 до 2.8 м"),
            ):
                with self.subTest(default=default, text=text):
                    _, _, issues = parse_dimension_constraints(text, default)
                    corrected = resolve_dimension_clarification(text, issues[0], answer, default)
                    values, _, issues = parse_dimension_constraints(corrected, default)
                    self.assertEqual(issues, [])
                    self.assertEqual(values, {"min_length_cm": 390, "max_length_cm": 395,
                                              "min_width_cm": 270, "max_width_cm": 280})


class DimensionRangeDialogTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_dimensions.DimensionDialogTests.setUp
    submit = test_dimensions.DimensionDialogTests.submit
    message = test_dimensions.DimensionDialogTests.message

    async def test_pair_reaches_dialog_query(self):
        self.catalog["Категория"] = "кухня"
        self.catalog["Размер"] = "395*275*236*60"
        await self.submit("кухня от 3.9 до 3.95 м и от 2.70 до 2.8 м")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["min_length_cm"], 390)
        self.assertEqual(query["max_width_cm"], 280)

    async def test_conflict_relabelled_as_width_retains_budget(self):
        self.catalog["Категория"] = "кухня"
        self.catalog["Размер"] = "395*275*236*60"
        await self.submit("кухня длина от 390 до 395 см, длина от 270 до 280 см до 60000 руб")
        self.assertIn("pending_dimensions", conversation.get_session(1))
        await self.submit("ширина")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["min_length_cm"], 390)
        self.assertEqual(query["min_width_cm"], 270)
        self.assertEqual(query["max_price"], 60000)
        self.assertNotIn("pending_dimensions", conversation.get_session(1))

    async def test_conflict_replaced_by_new_length(self):
        await self.submit("диван длина от 390 до 395 см, длина от 250 до 280 см до 60000 руб")
        await self.submit("новая длина")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["min_length_cm"], 250)
        self.assertEqual(query["max_length_cm"], 280)
        self.assertEqual(query["max_price"], 60000)

    async def test_conflict_in_width_question_retains_category(self):
        self.session["query"] = {"category": "диван"}
        await self.ns["send_question"](self.message(""), {
            "field": "width_cm", "text": "Ширина?", "buttons": []})
        await self.submit("ширина от 180 до 190 см, ширина от 190 до 220 см")
        await self.submit("новая ширина")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["category"], "диван")
        self.assertEqual(query["min_width_cm"], 190)
        self.assertEqual(query["max_width_cm"], 220)
