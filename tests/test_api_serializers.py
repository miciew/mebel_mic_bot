"""Public JSON contract; fixtures never contain real credentials or media."""
import json
import unittest
from unittest.mock import patch

import pandas as pd
from pydantic import ValidationError

from api.errors import ApiError
from api.catalog import public_catalog_revision
from api.schemas import Product
from api.serializers import PublicPolicy
from services.card_settings import CardSettings


class SerializerTests(unittest.TestCase):
    def setUp(self):
        self.settings = patch("services.card_settings._settings", None)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_explicit_projection_preserves_id_and_excludes_unknown_fields(self):
        raw = {"ID": "00125", "Название": "Кухня <Анна>", "Цена": 1000,
               "Опт цена": 777, "Публиковать в канал": "Опубликовано",
               "API_KEY": "secret-fixture", "server_path": "private-fixture"}
        product = PublicPolicy().product(raw)
        self.assertEqual(product.id, "00125")
        self.assertEqual(product.name, "Кухня <Анна>")
        self.assertEqual(product.price, 1000)
        payload = product.model_dump_json()
        for value in ("Опт цена", "Публиковать в канал", "777", "secret-fixture", "server_path"):
            self.assertNotIn(value, payload)
        with self.assertRaises(ValidationError):
            Product(id=125)

    def test_missing_nonfinite_and_zero_values_are_json_safe(self):
        for value in (float("nan"), float("inf"), -float("inf"), None, pd.NA, "invalid"):
            with self.subTest(value=str(value)):
                product = PublicPolicy().product({"ID": "x", "Цена": value, "Название": pd.NA})
                self.assertIsNone(product.price)
                self.assertEqual(product.name, "")
                json.dumps(product.model_dump(), allow_nan=False)
        self.assertEqual(PublicPolicy().product({"ID": "x", "Цена": 0}).price, 0)

    def test_arrays_mechanism_and_media_keep_meaning_and_order(self):
        product = PublicPolicy().product({
            "ID": "x", "Цвет": " БЕЛЫЙ, дуб вотан, белый ", "Материал": "МДФ, ЛДСП; МДФ",
            "Комната": "Спальня\nГостиная", "Стиль": "Лофт, Сканди", "Механизм": "дельфин",
            "Фото": "https://example.test/first.jpg\nhttps://example.test/video.mp4\njavascript:bad\nC:/private\nhttps://example.test/first.jpg",
            "Хит продаж": "Да",
        })
        self.assertEqual(product.colors, ["белый", "дуб вотан"])
        self.assertEqual(product.materials, ["МДФ", "ЛДСП"])
        self.assertEqual(product.rooms, ["Спальня", "Гостиная"])
        self.assertEqual(product.styles, ["Лофт", "Сканди"])
        self.assertEqual(product.mechanism, "Дельфин / Выкатной")
        self.assertEqual(product.photos, ["https://example.test/first.jpg", "https://example.test/video.mp4"])
        self.assertTrue(product.hit)

    def test_admin_fields_override_public_contract_without_viewer_id(self):
        settings = CardSettings(("Цвет", "Цена"), ("Описание",), (" цвет ", "Цена", "Фото", "Хит продаж"))
        with patch("services.card_settings._settings", settings):
            policy = PublicPolicy()
            product = policy.product({"ID": "x", "Цена": 999, "Цвет": "белый",
                                      "Фото": "https://example.test/a", "Хит продаж": "Да"})
            self.assertIsNone(product.price)
            self.assertEqual(product.colors, [])
            self.assertEqual(product.photos, [])
            self.assertIsNone(product.hit)
            with self.assertRaises(ApiError):
                policy.check_query({"color": "белый"})

    def test_private_identity_is_controlled_schema_failure(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("ID",))):
            with self.assertRaises(ApiError) as error:
                PublicPolicy().product({"ID": "x"})
        self.assertEqual(error.exception.code, "PUBLIC_SCHEMA_UNAVAILABLE")

    def test_summary_uses_settings_order_aliases_and_normalized_public_values(self):
        settings = CardSettings(("Материал", "size", "Цвет", "ID", "Артикул", "Механизм"), ("Описание",), ())
        with patch("services.card_settings._settings", settings):
            product = PublicPolicy().product({
                "ID": "00125", "Материал": "МДФ; ЛДСП; МДФ", "Размер": "220x60x90",
                "Цвет": "БЕЛЫЙ", "Механизм": "дельфин", "Описание": "Не выбрано",
            })
        self.assertEqual([item.model_dump() for item in product.summary_attributes], [
            {"label": "Материал", "value": "МДФ, ЛДСП"},
            {"label": "Размер", "value": "220x60x90 см"},
            {"label": "Цвет", "value": "белый"},
            {"label": "Артикул", "value": "00125"},
            {"label": "Механизм", "value": "Дельфин / Выкатной"},
        ])

    def test_summary_never_reads_private_or_unknown_fields(self):
        class Unreadable:
            def __str__(self):
                raise AssertionError("Private field was read")
        settings = CardSettings(("Опт цена", "Публиковать в канал", "API_KEY", "Цвет", "Размер"), (), ("Цвет",))
        with patch("services.card_settings._settings", settings):
            product = PublicPolicy().product({
                "ID": "x", "Опт цена": Unreadable(), "Публиковать в канал": Unreadable(),
                "API_KEY": Unreadable(), "Цвет": Unreadable(), "Размер": "200x90 см",
            })
        self.assertEqual([item.model_dump() for item in product.summary_attributes], [
            {"label": "Размер", "value": "200x90 см"},
        ])

    def test_summary_empty_settings_missing_values_zero_and_false(self):
        raw = {"ID": "x", "Цена": 0, "Цвет": float("nan"), "Материал": pd.NA, "Хит продаж": "Нет"}
        self.assertEqual(PublicPolicy().product(raw).summary_attributes, [])
        for summary in ((), ("Цвет", "Материал", "Цена", "Хит продаж")):
            with patch("services.card_settings._settings", CardSettings(summary, (), ())):
                attributes = PublicPolicy().product(raw).summary_attributes
            self.assertEqual([item.model_dump() for item in attributes], [] if not summary else [
                {"label": "Цена", "value": "0 ₽"}, {"label": "Хит продаж", "value": "Нет"},
            ])


class PublicRevisionTests(unittest.TestCase):
    def setUp(self):
        self.settings = patch("services.card_settings._settings", None)
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.frame = pd.DataFrame([
            {"ID": "001", "Название": "Анна", "Цена": 100, "Цвет": "Белый",
             "Приоритет": 1, "Показывать": "Да", "Описание": "Описание"},
            {"ID": "002", "Название": "Другая", "Цена": float("nan"), "Цвет": None,
             "Приоритет": 2, "Показывать": "Да", "Описание": ""},
            {"ID": "hidden", "Название": "Скрытая", "Цена": 1000, "Цвет": "Серый",
             "Приоритет": 0, "Показывать": "Нет", "Описание": "Скрыто"},
        ])

    def revision(self, frame=None):
        return public_catalog_revision(self.frame if frame is None else frame, PublicPolicy())

    def test_deterministic_hash_ignores_column_and_dict_order_and_index_labels(self):
        expected = self.revision()
        shuffled = self.frame.loc[:, list(reversed(self.frame.columns))].copy()
        shuffled.index = [10, 50, 90]
        self.assertEqual(self.revision(shuffled), expected)
        self.assertEqual(self.revision(pd.DataFrame(shuffled.to_dict("records"))), expected)
        self.assertEqual(len(expected), 64)
        int(expected, 16)

    def test_nan_and_other_missing_values_are_stable_without_product_serialization(self):
        expected = self.revision()
        self.frame.loc[1, "Цена"] = float("nan")
        self.frame.loc[1, "Цвет"] = pd.NA
        with patch("api.serializers.Product", side_effect=AssertionError("Revision must not build Product")):
            self.assertEqual(self.revision(), expected)
            self.assertEqual(self.revision(), expected)

    def test_irrelevant_private_values_are_not_even_stringified(self):
        class Unreadable:
            def __str__(self):
                raise AssertionError("Private value reached revision")
        for column in ("Опт цена", "Публиковать в канал", "Неизвестная колонка", "Описание"):
            self.frame[column] = Unreadable()
        with patch("services.card_settings._settings", CardSettings((), (), ("Описание",))):
            expected = self.revision()
            for column in ("Опт цена", "Публиковать в канал", "Неизвестная колонка", "Описание"):
                self.frame[column] = Unreadable()
            self.assertEqual(self.revision(), expected)

    def test_closed_card_field_does_not_change_revision_but_policy_change_does(self):
        expected = self.revision()
        with patch("services.card_settings._settings", CardSettings((), (), ("Описание",))):
            hidden = self.revision()
            self.assertNotEqual(hidden, expected)
            self.frame.loc[0, "Описание"] = "Другое закрытое описание"
            self.assertEqual(self.revision(), hidden)

    def test_hidden_rows_and_equivalent_visibility_flags_are_not_hashed(self):
        expected = self.revision()
        self.frame.loc[2, "Название"] = "Другая скрытая модель"
        self.frame.loc[2, "Цена"] = 99
        self.frame.loc[0, "Показывать"] = " Да "
        self.assertEqual(self.revision(), expected)
        self.frame.loc[2, "Показывать"] = "Да"
        self.assertNotEqual(self.revision(), expected)

    def test_price_and_priority_remain_dependencies_when_closed(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("Цена", "Приоритет"))):
            expected = self.revision()
            self.frame.loc[0, "Цена"] = 200
            self.assertNotEqual(self.revision(), expected)
            expected = self.revision()
            self.frame.loc[0, "Приоритет"] = 3
            self.assertNotEqual(self.revision(), expected)

    def test_only_active_and_public_fallback_columns_are_hashed(self):
        for column, fallback in (("Цвет", "search_color"), ("Материал", "search_material"),
                                 ("Подкатегория", "search_subcategory")):
            with self.subTest(column=column):
                frame = self.frame.copy()
                frame[column] = "Основное значение"
                frame[fallback] = "Резервное значение"
                expected = self.revision(frame)
                frame[fallback] = "Другое резервное значение"
                self.assertEqual(self.revision(frame), expected)
                frame = frame.drop(columns=column)
                expected = self.revision(frame)
                frame[fallback] = "Изменение действующего фильтра"
                self.assertNotEqual(self.revision(frame), expected)
                with patch("services.card_settings._settings", CardSettings((), (), (column,))):
                    expected = self.revision(frame)
                    frame[fallback] = "Закрытое резервное значение"
                    self.assertEqual(self.revision(frame), expected)

    def test_input_row_order_is_preserved_as_a_stable_sort_dependency(self):
        self.assertNotEqual(self.revision(), self.revision(self.frame.iloc[[1, 0, 2]]))

    def test_summary_selection_and_order_change_revision(self):
        with patch("services.card_settings._settings", CardSettings(("Цвет", "Размер"), (), ())):
            expected = self.revision()
        with patch("services.card_settings._settings", CardSettings(("Размер", "Цвет"), (), ())):
            self.assertNotEqual(self.revision(), expected)
        with patch("services.card_settings._settings", CardSettings(("Цвет",), (), ())):
            self.assertNotEqual(self.revision(), expected)

    def test_irrelevant_summary_settings_do_not_change_revision(self):
        with patch("services.card_settings._settings", CardSettings(("Цвет",), (), ("Описание",))):
            expected = self.revision()
        settings = CardSettings((" цвет ", "Цвет", "Описание", "Опт цена", "Неизвестная колонка"), (), ("Описание",))
        with patch("services.card_settings._settings", settings):
            self.assertEqual(self.revision(), expected)
