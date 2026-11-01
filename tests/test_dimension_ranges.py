"""Regression coverage for unnamed ranges and clarification without data loss."""
import unittest

from services.dimensions import parse_dimension_constraints, resolve_dimension_clarification
from services import conversation
import test_dimensions
from test_dimensions import parser_namespace


class DimensionRangeTests(unittest.TestCase):
    def test_compound_upper_marker_is_consumed_without_losing_model_or_budget(self):
        for dimensions in ("3,5 на 2,5 метра", "2,5 на 3,5 метра", "350x250 см", "3500*2500 мм"):
            with self.subTest(dimensions=dimensions):
                values, remainder, issues = parse_dimension_constraints(
                    f"кухня Анна до {dimensions} до 80000 руб", infer_sides=True)
                self.assertEqual(issues, [])
                self.assertEqual(values["dimension_pair"], (350, 250, "max"))
                self.assertEqual(" ".join(remainder.split()), "кухня Анна до 80000 руб")

    def test_compact_pair_units_separators_and_order(self):
        examples = (
            "кухня размер 1.5-2 на 4-4.5 метра",
            "кухня размер 4-4.5 на 1.5-2 м",
            "1,5–2 на 4–4,5м",
            "150—200 на 400—450 см",
            "1.5 м-200 см × 4000-4500 мм",
            "размеры: 1.5-2 м х 4-4.5 м",
            "1.5-2*4-4.5 м",
            "1.5-2 на 4-4.5",
        )
        for text in examples:
            for default in (None, "width_cm", "height_cm"):
                with self.subTest(text=text, default=default):
                    values, remainder, issues = parse_dimension_constraints(text, default, infer_sides=True)
                    self.assertEqual(issues, [])
                    self.assertEqual({key: values[key] for key in (
                        "min_length_cm", "max_length_cm", "min_width_cm", "max_width_cm")},
                        {"min_length_cm": 400, "max_length_cm": 450,
                         "min_width_cm": 150, "max_width_cm": 200})
                    self.assertEqual(values["dimension_sides"]["fields"], ("length_cm", "width_cm"))
                    self.assertTrue(values["dimension_sides"]["unordered"])
                    self.assertNotIn("dimension_pair", values)
                    self.assertFalse(any(character.isdigit() for character in remainder))
                    self.assertNotIn("размер", remainder)

    def test_compact_pair_explicit_axis_names_take_priority(self):
        for text in ("длина 1.5-2 на ширина 4-4.5 м", "ширина 4-4.5 на 1.5-2 м"):
            with self.subTest(text=text):
                values, _, issues = parse_dimension_constraints(text, infer_sides=True)
                self.assertEqual(issues, [])
                self.assertEqual(values["min_length_cm"], 150)
                self.assertEqual(values["max_width_cm"], 450)
                self.assertFalse(values["dimension_sides"]["unordered"])

    def test_compact_pair_preserves_budget_and_named_height(self):
        query = parser_namespace()["parse_query"](
            "кухня размер 1.5-2 на 4-4.5 метра высота до 240 см от 80 до 150 тыс")
        self.assertNotIn("dimension_issues", query)
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(query["min_width_cm"], 150)
        self.assertEqual(query["max_length_cm"], 450)
        self.assertEqual(query["max_height_cm"], 240)
        self.assertEqual(query["min_price"], 80000)
        self.assertEqual(query["max_price"], 150000)

    def test_invalid_compact_range_is_clarified_without_losing_other_side(self):
        for dimensions, field, answer in (
            ("2-1.5 на 4-4.5 м", "width_cm", "от 1.5 до 2 м"),
            ("1.5-2 на 4.5-4 м", "length_cm", "от 4 до 4.5 м"),
            ("0-2 на 4-4.5 м", "width_cm", "от 1.5 до 2 м"),
            ("-1.5-2 на 4-4.5 м", "width_cm", "от 1.5 до 2 м"),
        ):
            text = f"кухня размер {dimensions} до 150000 руб"
            with self.subTest(text=text):
                _, _, issues = parse_dimension_constraints(text, infer_sides=True)
                self.assertEqual(issues[0]["kind"], "range")
                self.assertEqual(issues[0]["field"], field)
                corrected = resolve_dimension_clarification(text, issues[0], answer)
                self.assertIsNotNone(corrected)
                query = parser_namespace()["parse_query"](corrected)
                self.assertNotIn("dimension_issues", query)
                self.assertEqual(query["min_width_cm"], 150)
                self.assertEqual(query["max_width_cm"], 200)
                self.assertEqual(query["min_length_cm"], 400)
                self.assertEqual(query["max_length_cm"], 450)
                self.assertEqual(query["max_price"], 150000)

    def test_replacing_a_conflicting_length_keeps_the_compact_width_range(self):
        text = "кухня размер 1.5-2 на 4-4.5 м, длина от 500 до 550 см до 150000 руб"
        _, _, issues = parse_dimension_constraints(text, infer_sides=True)
        self.assertEqual(issues[0]["kind"], "conflict")
        corrected = resolve_dimension_clarification(text, issues[0], "новая длина")
        query = parser_namespace()["parse_query"](corrected)
        self.assertNotIn("dimension_issues", query)
        self.assertEqual(query["min_width_cm"], 150)
        self.assertEqual(query["max_width_cm"], 200)
        self.assertEqual(query["min_length_cm"], 500)
        self.assertEqual(query["max_length_cm"], 550)
        self.assertEqual(query["max_price"], 150000)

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
