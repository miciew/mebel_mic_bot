"""Corner kitchen dimensions: explicit units, axis order and boundary filtering."""
import unittest

import pandas as pd

from test_dimensions import parser_namespace
from test_no_results_dialog import load_functions


class CornerDimensionTests(unittest.TestCase):
    def setUp(self):
        self.ns = parser_namespace()
        load_functions("services/search.py", {
            "_text_match", "_subcategory_match", "apply_dimension_filters",
            "filter_products", "filter_for_question",
        }, self.ns)
        self.catalog = pd.DataFrame([
            {"ID": key, "Категория": "Кухня", "Подкатегория": subcategory, "Размер": size}
            for key, subcategory, size in [
                ("lower", "Угловой", "390x275"),
                ("upper", "Угловая", "395x280"),
                ("inside", "Угловой", "392x278"),
                ("short", "Угловой", "389x278"),
                ("wide", "Угловой", "392x281"),
                ("rotated", "Угловой", "278x392"),
                ("straight", "Прямой", "392x278"),
            ]
        ])
        self.ns["get_catalog"].return_value = self.catalog

    def test_original_query_respects_explicit_centimeters(self):
        query = self.ns["parse_query"](
            "кухня длина от 3.9 до 3.95 см, ширина от 2.75 до 2.8 метра"
        )
        self.assertEqual(query["min_length_cm"], 3.9)
        self.assertEqual(query["max_length_cm"], 3.95)
        self.assertEqual(query["min_width_cm"], 275)
        self.assertEqual(query["max_width_cm"], 280)
        self.assertEqual(query["sub_category"], "угловой")
        self.assertNotIn("dimension_issues", query)
        for name in ("filter_products", "filter_for_question"):
            self.assertTrue(self.ns[name](self.catalog, query).empty)

    def test_corner_meters_includes_both_boundaries_without_rotation(self):
        query = self.ns["parse_query"](
            "угловая кухня длина от 3.9 до 3.95 метра, ширина от 2.75 до 2.8 метра"
        )
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(query["min_length_cm"], 390)
        self.assertEqual(query["max_length_cm"], 395)
        for name in ("filter_products", "filter_for_question"):
            self.assertEqual(self.ns[name](self.catalog, query)["ID"].tolist(),
                             ["lower", "upper", "inside"])

    def test_decimal_commas_and_reordered_named_axes(self):
        query = self.ns["parse_query"](
            "угловая кухня ширина от 2,75 до 2,8 м, длина от 390 до 395 см"
        )
        self.assertEqual(query["min_length_cm"], 390)
        self.assertEqual(query["max_length_cm"], 395)
        self.assertEqual(query["min_width_cm"], 275)
        self.assertEqual(query["max_width_cm"], 280)
        self.assertEqual(self.ns["filter_products"](self.catalog, query)["ID"].tolist(),
                         ["lower", "upper", "inside"])

    def test_two_named_side_ranges_imply_corner_subcategory(self):
        query = self.ns["parse_query"](
            "кухня длина от 3.9 до 3.95 м, ширина от 2.75 до 2.8 м"
        )
        self.assertEqual(query["sub_category"], "угловой")
        self.assertEqual(self.ns["filter_products"](self.catalog, query)["ID"].tolist(),
                         ["lower", "upper", "inside"])

    def test_compact_ranges_include_boundaries_and_reject_wrong_or_unknown_sizes(self):
        self.catalog = pd.DataFrame([
            {"ID": key, "Категория": "Кухня", "Подкатегория": subcategory, "Размер": size}
            for key, subcategory, size in [
                ("lower", "Угловой", "400x150"),
                ("upper", "Угловая", "450x200"),
                ("inside", "Угловой", "425x175"),
                ("rotated", "Угловой", "175x425"),
                ("too_short", "Угловой", "399x175"),
                ("too_long", "Угловой", "451x175"),
                ("too_narrow", "Угловой", "425x149"),
                ("too_wide", "Угловой", "425x201"),
                ("straight", "Прямой", "425x175"),
                ("missing", "Угловой", ""),
                ("one_side", "Угловой", "425"),
            ]
        ])
        self.ns["get_catalog"].return_value = self.catalog
        for text, expected in (
            ("кухня размер 1.5-2 на 4-4.5 метра", ["lower", "upper", "inside", "rotated"]),
            ("кухня 4-4.5 на 1.5-2 м", ["lower", "upper", "inside", "rotated"]),
            ("кухня длина 4-4.5 на ширина 1.5-2 м", ["lower", "upper", "inside"]),
        ):
            with self.subTest(text=text):
                query = self.ns["parse_query"](text)
                self.assertEqual(query["sub_category"], "угловой")
                self.assertEqual(query["corner_size_mode"], "ranges")
                self.assertNotIn("dimension_issues", query)
                self.assertIsNone(query["min_price"])
                for name in ("filter_products", "filter_for_question"):
                    self.assertEqual(self.ns[name](self.catalog, query)["ID"].tolist(), expected)


if __name__ == "__main__":
    unittest.main()
