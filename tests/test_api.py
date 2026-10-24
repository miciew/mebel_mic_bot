"""HTTP journeys with in-memory Sheets data and no external API requests."""
from contextlib import ExitStack
import base64
import copy
import json
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import pandas as pd
from fastapi.testclient import TestClient

from api.app import create_app
from api.catalog import public_rows
from api.errors import ApiError
from api.schemas import Health
from api.settings import Settings
from api.serializers import PublicPolicy
from services import catalog, conversation
from services.card_settings import CardSettings


def products():
    return pd.DataFrame([
        {"ID": "00125", "Название": "Анна", "Категория": "Кухня", "Цена": 70000,
         "Цвет": "Белый, Дуб", "Механизм": "Подъемный", "Материал": "МДФ, ЛДСП",
         "Подкатегория": "Прямой", "Размер": "220x60x90", "Показывать": "Да", "Приоритет": 1,
         "Стиль": "Лофт, Сканди", "Комната": "Кухня", "Производитель": "Фабрика Фараон",
         "Опт цена": 42000, "Публиковать в канал": "Опубликовано", "Хит продаж": "Да"},
        {"ID": "MIC00002", "Название": "Анна", "Категория": "Кухня", "Цена": 90000,
         "Цвет": "Серый", "Механизм": "Без механизма", "Материал": "МДФ",
         "Подкатегория": "Прямой", "Размер": "240x60x90", "Показывать": "Да", "Приоритет": 1,
         "Стиль": "Лофт", "Комната": "Кухня", "Фабрика": "Фараон", "Хит продаж": "Нет"},
        {"ID": "MIC00003", "Название": "Милан", "Категория": "Диван", "Цена": 50000,
         "Цвет": "Белый", "Механизм": "Дельфин / Выкатной", "Материал": "Ткань",
         "Подкатегория": "Прямой", "Размер": "200x90x80", "Показывать": "Да", "Приоритет": 2,
         "Хит продаж": "Нет"},
        {"ID": "MIC00004", "Название": "Берёза", "Категория": "Шкаф", "Цена": float("nan"),
         "Цвет": None, "Показывать": "Да", "Приоритет": 3},
        {"ID": "MIC99999", "Название": "Скрытая", "Категория": "Секретная", "Цена": 1,
         "Цвет": "Секретный", "Показывать": "Нет", "Приоритет": 0},
    ])


class MemoryCatalog:
    def __init__(self, frame):
        self.data, self.loaded = frame, True
        self.starts = self.closes = 0

    async def start(self):
        self.starts += 1

    async def close(self):
        self.closes += 1

    def frame(self):
        if not self.loaded:
            raise ApiError(503, "CATALOG_UNAVAILABLE", "Каталог временно недоступен")
        return self.data

    def health(self):
        return Health(status="ok" if self.loaded else "degraded", catalog_loaded=self.loaded,
                      products=len(public_rows(self.data)) if self.loaded else 0)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.frame = products()
        self.runtime = MemoryCatalog(self.frame)
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.frame))
        self.stack.enter_context(patch("services.card_settings._settings", None))
        self.stack.enter_context(patch("services.card_settings._search_limit", 1))
        self.llm = self.stack.enter_context(patch("services.query_parser.ask_llm", return_value={"success": False}))
        self.stack.enter_context(patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("Unexpected network")))
        settings = Settings(cors_origins=("https://shop.example.test",), cursor_secret=b"fixture-secret" * 3)
        self.client = self.stack.enter_context(TestClient(create_app(settings, runtime=self.runtime,
            photo_runtime=SimpleNamespace(start=AsyncMock(), close=AsyncMock()))))

    def get(self, path, **params):
        return self.client.get(path, params=params)

    def ids(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return [item["id"] for item in response.json()["items"]]

    def test_health_is_cache_only(self):
        with patch.object(catalog, "get_catalog", side_effect=AssertionError("Health must not initialize")):
            response = self.get("/api/health")
        self.assertEqual(response.json(), {"status": "ok", "catalog_loaded": True, "products": 4})

    def test_catalog_is_full_and_private_fields_are_never_exposed(self):
        response = self.get("/api/products")
        self.assertEqual(self.ids(response), ["00125", "MIC00002", "MIC00003", "MIC00004"])
        self.assertEqual(response.json()["total"], 4)
        self.assertFalse(response.json()["has_more"])
        self.assertIsNone(response.json()["next_cursor"])
        self.assertIsNone(response.json()["items"][-1]["price"])
        for value in ("Опт цена", "Публиковать в канал", "42000", "NaN", "MIC99999"):
            self.assertNotIn(value, response.text)

    def test_detail_is_exact_and_preserves_string_identifier(self):
        response = self.get("/api/products/00125")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], "00125")
        self.assertEqual(self.get("/api/products/mic00002").json()["id"], "MIC00002")
        for identifier in ("125", "MIC0000", "MIC99999", "missing"):
            response = self.get("/api/products/" + identifier)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "PRODUCT_NOT_FOUND")

    def test_summary_attributes_are_shared_by_feed_details_and_search(self):
        settings = CardSettings(("Размер", "Цвет", "Материал", "Опт цена"), (), ("Материал",))
        with patch("services.card_settings._settings", settings):
            feed = self.get("/api/products").json()["items"][0]
            detail = self.get("/api/products/00125").json()
            search = self.get("/api/search", q="00125").json()["items"][0]
        for item in (feed, detail, search):
            self.assertEqual(item["summary_attributes"], [
                {"label": "Размер", "value": "220x60x90 см"},
                {"label": "Цвет", "value": "белый, дуб"},
            ])

    def test_summary_change_expires_cursor_but_private_selection_does_not(self):
        with patch("services.card_settings._settings", CardSettings(("Цвет",), (), ())):
            cursor = self.get("/api/products", limit=1).json()["next_cursor"]
        with patch("services.card_settings._settings", CardSettings(("Цвет", "Опт цена", "API_KEY"), (), ())):
            self.assertEqual(self.get("/api/products", limit=1, cursor=cursor).status_code, 200)
        with patch("services.card_settings._settings", CardSettings(("Цвет", "Размер"), (), ())):
            response = self.get("/api/products", limit=1, cursor=cursor)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_duplicate_id_returns_conflict(self):
        self.runtime.data = pd.concat([self.frame, self.frame.iloc[[0]]], ignore_index=True)
        response = self.get("/api/products/00125")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "PRODUCT_ID_AMBIGUOUS")

    def test_shared_filters(self):
        cases = [({"category": "Кухня"}, ["00125", "MIC00002"]),
                 ({"min_price": 60000, "max_price": 80000}, ["00125"]),
                 ({"color": "БЕЛЫЙ"}, ["00125", "MIC00003"]),
                 ({"category": "Кухня", "mechanism": "с механизмом"}, ["00125"]),
                 ({"mechanism": "выкатной"}, ["MIC00003"]),
                 ({"material": "ЛДСП"}, ["00125"]),
                 ({"factory": "Фараон"}, ["00125", "MIC00002"]),
                 ({"style": "Лофт, Сканди"}, ["00125"]),
                 ({"hit": True}, ["00125"])]
        for params, expected in cases:
            with self.subTest(params=params):
                self.assertEqual(self.ids(self.get("/api/products", **params)), expected)

    def test_cursor_scroll_visits_all_rows_once(self):
        result, cursor = [], None
        for _ in range(4):
            response = self.get("/api/products", limit=1, **({"cursor": cursor} if cursor else {}))
            result += self.ids(response)
            cursor = response.json()["next_cursor"]
        self.assertEqual(result, ["00125", "MIC00002", "MIC00003", "MIC00004"])
        self.assertIsNone(cursor)
        self.assertFalse(response.json()["has_more"])

    def test_scroll_serializes_only_the_returned_portion(self):
        rendered = []
        original = PublicPolicy.product
        def render(policy, row):
            rendered.append(row["ID"])
            return original(policy, row)
        with patch.object(PublicPolicy, "product", new=render):
            first = self.get("/api/products", limit=1)
            self.assertEqual(self.ids(first), ["00125"])
            self.assertEqual(rendered, ["00125"])
            self.assertEqual(first.json()["total"], 4)
            rendered.clear()
            following = self.get("/api/products", limit=1, cursor=first.json()["next_cursor"])
            self.assertEqual(self.ids(following), ["MIC00002"])
            self.assertEqual(rendered, ["MIC00002"])
            self.assertTrue(following.json()["has_more"])
            rendered.clear()
            invalid = self.get("/api/products", limit=1, cursor="invalid")
            self.assertEqual(invalid.status_code, 422)
            self.assertEqual(rendered, [])

    def test_internal_fields_do_not_expire_cursor(self):
        for column, value in (("Опт цена", 55555), ("Публиковать в канал", "private-status-fixture"),
                              ("Внутренняя заметка", "private-note-fixture")):
            with self.subTest(column=column):
                cursor = self.get("/api/products", limit=1).json()["next_cursor"]
                self.frame.loc[0, column] = value
                response = self.get("/api/products", limit=1, cursor=cursor)
                self.assertEqual(self.ids(response), ["MIC00002"])
                self.assertEqual(response.json()["total"], 4)

    def test_private_card_field_and_irrelevant_admin_settings_do_not_expire_cursor(self):
        self.frame["Описание"] = "private-description-fixture"
        with patch("services.card_settings._settings", CardSettings((), (), ("Описание",))):
            cursor = self.get("/api/products", limit=1).json()["next_cursor"]
            self.frame.loc[0, "Описание"] = "changed-private-description-fixture"
            self.assertEqual(self.ids(self.get("/api/products", limit=1, cursor=cursor)), ["MIC00002"])
            with patch("services.card_settings._settings", CardSettings((), (), ("Описание", "Неизвестное внутреннее поле"))):
                self.assertEqual(self.ids(self.get("/api/products", limit=1, cursor=cursor)), ["MIC00002"])

    def test_public_card_visibility_and_order_changes_expire_cursor(self):
        for column, value in (("Название", "Новая модель"), ("Фото", "https://example.test/new.jpg"),
                              ("Показывать", "Нет"), ("Приоритет", 99), ("Хит продаж", "Нет")):
            with self.subTest(column=column):
                self.runtime.data = self.frame.copy()
                cursor = self.get("/api/products", limit=1).json()["next_cursor"]
                self.runtime.data.loc[0, column] = value
                response = self.get("/api/products", limit=1, cursor=cursor)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_public_change_outside_current_filter_still_expires_catalog_cursor(self):
        cursor = self.get("/api/products", limit=1, category="Кухня").json()["next_cursor"]
        self.frame.loc[2, "Название"] = "Другой диван"
        response = self.get("/api/products", limit=1, category="Кухня", cursor=cursor)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_private_price_still_expires_cursor_when_default_order_changes(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("Цена", "Приоритет"))):
            cursor = self.get("/api/products", limit=1).json()["next_cursor"]
            self.frame.loc[1, "Цена"] = 1
            response = self.get("/api/products", limit=1, cursor=cursor)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_active_filter_fallback_changes_expire_cursor(self):
        self.runtime.data = self.frame.drop(columns="Цвет").assign(search_color="белый")
        cursor = self.get("/api/products", limit=1, color="белый").json()["next_cursor"]
        self.runtime.data.loc[0, "search_color"] = "красный"
        response = self.get("/api/products", limit=1, color="белый", cursor=cursor)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_cursor_response_logs_and_errors_exclude_private_values(self):
        markers = ("wholesale-private-fixture", "publication-private-fixture", "admin-private-fixture")
        self.frame["Опт цена"] = markers[0]
        self.frame["Публиковать в канал"] = markers[1]
        self.frame["Описание"] = markers[2]
        with patch("services.card_settings._settings", CardSettings((), (), ("Описание",))):
            with self.assertLogs("mebel.api", level="INFO") as logged:
                first = self.get("/api/products", limit=1)
                cursor = first.json()["next_cursor"]
                raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
                payload = raw[32:].decode()
                self.frame.loc[0, "Цена"] = 999999
                expired = self.get("/api/products", limit=1, cursor=cursor)
            self.assertEqual(expired.status_code, 409)
            self.assertEqual(set(json.loads(payload)), {"v", "offset", "snapshot", "scope"})
            inspected = first.text + expired.text + payload + " ".join(logged.output)
            for value in (*markers, "Опт цена", "Публиковать в канал"):
                self.assertNotIn(value, inspected)

    def test_changed_catalog_requires_scroll_restart(self):
        cursor = self.get("/api/products", limit=1).json()["next_cursor"]
        self.frame.loc[0, "Цена"] = 123000
        response = self.get("/api/products", limit=1, cursor=cursor)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")

    def test_cursor_rejects_tampering_and_changed_filters(self):
        cursor = self.get("/api/products", limit=1).json()["next_cursor"]
        for params in ({"cursor": "invalid"}, {"cursor": cursor[:-4] + "AAAA"},
                       {"cursor": cursor, "category": "Кухня"}, {"cursor": cursor, "sort": "price_desc"}):
            self.assertEqual(self.get("/api/products", limit=1, **params).status_code, 422)

    def test_sort_is_stable_and_null_prices_are_last(self):
        self.assertEqual(self.ids(self.get("/api/products", sort="price_asc")),
                         ["MIC00003", "00125", "MIC00002", "MIC00004"])
        self.assertEqual(self.ids(self.get("/api/products", sort="price_desc")),
                         ["MIC00002", "00125", "MIC00003", "MIC00004"])
        self.frame.loc[0:2, "Цена"] = 10
        self.assertEqual(self.ids(self.get("/api/products", sort="price_asc"))[:3],
                         ["00125", "MIC00002", "MIC00003"])

    def test_invalid_params_have_safe_errors(self):
        for params in ({"limit": 101}, {"limit": 0}, {"min_price": -1}, {"min_price": 5, "max_price": 1},
                       {"max_price": "NaN"}, {"max_price": "inf"}, {"sort": "SQL"}, {"viewer_id": "secret-fixture"}, {"page": 2}):
            response = self.get("/api/products", **params)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertNotIn("secret-fixture", response.text)
            self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    def test_categories_and_facets_use_visible_data_and_matching_counts(self):
        categories = self.get("/api/categories").json()
        self.assertEqual({item["value"]: item["count"] for item in categories}, {"Диван": 1, "Кухня": 2, "Шкаф": 1})
        response = self.get("/api/filters", category="Кухня")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["price"], {"min": 70000, "max": 90000})
        self.assertEqual({item["value"]: item["count"] for item in data["colors"]}, {"белый": 1, "дуб": 1, "серый": 1})
        self.assertIn({"value": "Лофт, Сканди", "count": 1}, data["styles"])
        self.assertEqual(data["factories"], [{"value": "фараон", "count": 2}])
        self.assertNotIn("секрет", response.text.casefold())
        for field, param in (("colors", "color"), ("mechanisms", "mechanism"), ("styles", "style"), ("factories", "factory")):
            for option in data[field]:
                result = self.get("/api/products", category="Кухня", **{param: option["value"]}).json()
                self.assertEqual(result["total"], option["count"])

    def test_private_characteristics_not_exposed_through_facets(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("Цвет", "Цена", "Категория"))):
            self.assertEqual(self.get("/api/categories").json(), [])
            data = self.get("/api/filters").json()
            self.assertEqual(data["colors"], [])
            self.assertEqual(data["price"], {"min": None, "max": None})
            self.assertEqual(self.get("/api/products", color="белый").status_code, 422)
            self.assertEqual(self.get("/api/products", sort="price_asc").status_code, 422)

    def test_empty_facets_and_placeholder_factory_names_are_omitted(self):
        self.frame["Фабрика"] = "nan"
        self.frame["Производитель"] = "none"
        response = self.get("/api/filters")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["factories"], [])
        self.runtime.data = self.frame.iloc[:0]
        response = self.get("/api/filters")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["price"], {"min": None, "max": None})
        self.assertTrue(all(not value for key, value in response.json().items() if key != "price"))

    def test_blank_filters_do_not_silently_relax_selection(self):
        for params in ({"factory": "!!!"}, {"category": "   "}, {"mechanism": " "}):
            self.assertEqual(self.get("/api/products", **params).status_code, 422)

    def test_private_category_cannot_leak_through_search_clarifications(self):
        with patch("services.card_settings._settings", CardSettings((), (), ("Категория",))):
            response = self.get("/api/search", q="Анна")
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("кухня", response.text.casefold())

    def test_api_request_log_excludes_query_and_identifier(self):
        with self.assertLogs("mebel.api", level="INFO") as logged:
            self.get("/api/search", q="Анна")
            self.get("/api/products/00125")
        output = " ".join(logged.output)
        self.assertNotIn("Анна", output)
        self.assertNotIn("00125", output)
        self.assertIn("/api/products/{product_id}", output)

    def test_search_uses_bot_parser_and_preserves_its_limit(self):
        response = self.get("/api/search", q="белая кухня Анна до 80000")
        self.assertEqual(self.ids(response), ["00125"])
        self.assertEqual(response.json()["query"]["name"], "анна")
        response = self.get("/api/search", q="кухня до 100000")
        self.assertEqual(len(self.ids(response)), 1)
        self.assertEqual(self.get("/api/products", category="Кухня").json()["total"], 2)

    def test_id_search_reports_missing_and_ambiguous_without_losing_good_results(self):
        self.runtime.data = pd.concat([self.frame, self.frame.iloc[[1]]], ignore_index=True)
        response = self.get("/api/search", q="MIC00002, MIC88888, 00125")
        self.assertEqual(self.ids(response), ["00125"])
        self.assertEqual(response.json()["missing_ids"], ["MIC88888"])
        self.assertEqual(response.json()["ambiguous_ids"], ["MIC00002"])
        self.llm.assert_not_called()

    def test_dimension_and_model_choices_are_structured(self):
        response = self.get("/api/search", q="кухня Анна длина от 3 до 2 метров белая")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["needs_clarification"])
        self.assertEqual(response.json()["clarification"]["type"], "dimension")
        self.assertEqual(response.json()["items"], [])
        self.frame.loc[0, "Название"] = "Кухня"
        response = self.get("/api/search", q="кухня")
        self.assertEqual(response.json()["clarification"]["type"], "model_or_category")

    def test_cross_category_model_and_corner_side_choices(self):
        self.frame.loc[2, "Название"] = "Анна"
        data = self.get("/api/search", q="Анна").json()
        self.assertEqual(data["clarification"]["type"], "model_category")
        self.assertEqual(set(data["clarification"]["options"]), {"кухня", "диван"})
        self.frame.loc[0, "Подкатегория"] = "Угловой"
        data = self.get("/api/search", q="угловая кухня Анна длина до 260 см").json()
        self.assertEqual(data["clarification"]["type"], "corner_side")
        self.assertEqual(data["clarification"]["field"], "width_cm")

    def test_unrecognized_query_is_not_full_catalog(self):
        for q in (" ", "!!!"):
            self.assertEqual(self.get("/api/search", q=q).status_code, 422)

    def test_http_search_does_not_change_telegram_sessions(self):
        previous = copy.deepcopy(conversation.SESSIONS)
        self.get("/api/search", q="Анна")
        self.get("/api/products", category="Кухня")
        self.assertEqual(conversation.SESSIONS, previous)

    def test_rows_without_identity_do_not_break_http_search(self):
        orphan = self.frame.iloc[[0]].copy()
        orphan.loc[:, "ID"] = ""
        self.runtime.data = pd.concat([self.frame, orphan], ignore_index=True)
        self.assertEqual(self.ids(self.get("/api/search", q="кухня Анна")), ["00125", "MIC00002"])
        self.assertEqual(self.get("/api/products").json()["total"], 4)

    def test_unavailable_vs_loaded_empty_catalog(self):
        self.runtime.loaded = False
        self.assertEqual(self.get("/api/health").json()["status"], "degraded")
        for path in ("/api/products", "/api/products/00125", "/api/categories", "/api/filters", "/api/search?q=Анна"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["error"]["code"], "CATALOG_UNAVAILABLE")
        self.runtime.loaded = True
        self.runtime.data = self.frame.iloc[:0]
        self.assertEqual(self.get("/api/products").json(), {"items": [], "total": 0, "next_cursor": None, "has_more": False})
        self.assertTrue(self.get("/api/health").json()["catalog_loaded"])

    def test_errors_never_expose_upstream_messages(self):
        with patch.object(self.runtime, "frame", side_effect=RuntimeError("private-fixture /server/key.json")):
            with self.assertLogs("mebel.api", level="ERROR") as logged:
                response = self.get("/api/products")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "INTERNAL_ERROR")
        self.assertNotIn("private-fixture", response.text + str(logged.output))
        self.assertEqual(self.get("/does-not-exist").json()["error"]["code"], "NOT_FOUND")

    def test_cors_explicit_origins_and_preflight(self):
        allowed = self.client.get("/api/health", headers={"Origin": "https://shop.example.test"})
        self.assertEqual(allowed.headers["access-control-allow-origin"], "https://shop.example.test")
        denied = self.client.get("/api/health", headers={"Origin": "https://other.example.test"})
        self.assertNotIn("access-control-allow-origin", denied.headers)
        response = self.client.options("/api/products", headers={"Origin": "https://shop.example.test", "Access-Control-Request-Method": "GET"})
        self.assertEqual(response.status_code, 200)
        with self.assertRaises(ValueError):
            Settings(cors_origins=("*",))
