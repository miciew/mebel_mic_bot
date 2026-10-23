"""HTTP numeric dimensions use the bot's axes, bounds and corner selection."""
import unittest
from unittest.mock import patch

import pandas as pd

import test_api as base
from services.card_settings import CardSettings


class ApiDimensionsTests(unittest.TestCase):
    setUp = base.ApiTests.setUp
    get = base.ApiTests.get
    ids = base.ApiTests.ids

    def test_single_width_is_upper_bound_and_equal_range_is_exact(self):
        self.assertEqual(self.ids(self.get("/api/products", width_cm=60)), ["00125", "MIC00002"])
        self.assertEqual(self.ids(self.get("/api/products", min_width_cm=90, max_width_cm=90)), ["MIC00003"])

    def test_min_width(self):
        self.assertEqual(self.ids(self.get("/api/products", min_width_cm=70)), ["MIC00003"])

    def test_max_width(self):
        self.assertEqual(self.ids(self.get("/api/products", max_width_cm=60)), ["00125", "MIC00002"])

    def test_inclusive_width_range(self):
        self.assertEqual(self.ids(self.get("/api/products", min_width_cm=60, max_width_cm=90)), ["00125", "MIC00002", "MIC00003"])

    def test_length(self):
        self.assertEqual(self.ids(self.get("/api/products", min_length_cm=225)), ["MIC00002"])

    def test_height(self):
        self.assertEqual(self.ids(self.get("/api/products", max_height_cm=85)), ["MIC00003"])

    def test_depth(self):
        self.runtime.data = self.frame.copy()
        self.runtime.data.loc[0, "Размер"] = "220x60x90x55"
        self.runtime.data.loc[1, "Размер"] = "240x60x90x70"
        self.assertEqual(self.ids(self.get("/api/products", max_depth_cm=60)), ["00125"])

    def test_multiple_dimensions_category_and_price(self):
        self.assertEqual(self.ids(self.get("/api/products", category="Кухня", subcategory="Прямой", min_length_cm=220,
            max_width_cm=60, min_height_cm=90, max_height_cm=90, max_price=80000)), ["00125"])

    def test_unknown_size_cannot_satisfy_dimension_filter(self):
        self.assertNotIn("MIC00004", self.ids(self.get("/api/products", min_width_cm=1)))
        self.runtime.data = self.frame.drop(columns="Размер")
        self.assertEqual(self.ids(self.get("/api/products", max_width_cm=100)), [])

    def test_invalid_bounds_nan_and_conflicting_scalar(self):
        for params in ({"width_cm": 0}, {"height_cm": -1}, {"depth_cm": "NaN"}, {"length_cm": "inf"},
                       {"min_width_cm": 200, "max_width_cm": 100}, {"width_cm": 100, "max_width_cm": 200}):
            with self.subTest(params=params):
                self.assertEqual(self.get("/api/products", **params).status_code, 422)

    def test_corner_named_axes_do_not_rotate(self):
        self.runtime.data = pd.DataFrame([
            {"ID": identifier, "Категория": "Кухня", "Подкатегория": kind, "Размер": size}
            for identifier, kind, size in (("right", "Угловой", "250x150"),
                ("rotated", "Угловой", "150x250"), ("straight", "Прямой", "250x150"))
        ])
        self.assertEqual(self.ids(self.get("/api/products", category="Кухня", subcategory="Угловой",
            min_length_cm=250, max_length_cm=250, min_width_cm=150, max_width_cm=150)), ["right"])

    def test_unresolved_corner_context_is_not_silently_ignored(self):
        for params in ({"min_length_cm": 200, "max_width_cm": 100},
                       {"category": "Кухня", "subcategory": "Угловой", "max_length_cm": 300}):
            response = self.get("/api/products", **params)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "DIMENSION_CONTEXT_REQUIRED")

    def test_facets_and_products_have_same_dimension_selection(self):
        params = {"category": "Кухня", "max_length_cm": 225}
        self.assertEqual(self.get("/api/products", **params).json()["total"], 1)
        self.assertEqual(self.get("/api/filters", **params).json()["price"], {"min": 70000, "max": 70000})

    def test_dimensions_are_bound_to_cursor_scope(self):
        cursor = self.get("/api/products", limit=1, min_width_cm=50).json()["next_cursor"]
        response = self.get("/api/products", limit=1, min_width_cm=60, cursor=cursor)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_MISMATCH")

    def test_closed_size_cannot_be_used(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("Размер",))):
            response = self.get("/api/products", min_width_cm=10)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "FIELD_NOT_PUBLIC")

    def test_model_category_interpretation_resolves_collision(self):
        self.frame.loc[0, "Название"] = "Диван"
        query = {"q": "диван"}
        self.assertTrue(self.get("/api/search", **query).json()["needs_clarification"])
        self.assertEqual(self.ids(self.get("/api/search", **query, interpretation="category")), ["MIC00003"])
        self.assertEqual(self.ids(self.get("/api/search", **query, interpretation="model")), ["00125"])

    def test_category_choice_is_validated_and_uses_original_model_query(self):
        self.frame.loc[2, "Название"] = "Анна"
        self.assertEqual(self.get("/api/search", q="Анна").json()["clarification"]["type"], "model_category")
        self.assertEqual(self.ids(self.get("/api/search", q="Анна", category_choice="диван")), ["MIC00003"])
        self.assertEqual(self.get("/api/search", q="Анна", category_choice="unknown").status_code, 422)
