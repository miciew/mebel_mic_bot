"""Public JSON contract; fixtures never contain real credentials or media."""
import json
import unittest
from unittest.mock import patch

import pandas as pd
from pydantic import ValidationError

from api.errors import ApiError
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
