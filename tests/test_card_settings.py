"""Offline checks for sheet-controlled cards, privacy and cache refresh."""
import asyncio
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd

from config import ADMIN_ID
from services import card_settings as settings, catalog
from services.card_settings import CardSettings
from services.formatter import format_product, format_product_details


PRODUCT = {
    "ID": "test-1", "Название": "Диван <Модерн>", "Категория": "Диван",
    "Цена": 30000, "Опт цена": 22000, "Описание": "Мягкий & удобный",
    "Цвет": "Серый", "Механизм": "Еврософа", "Размер": "200x90 см",
    "Производитель": "Бренд", "Фабрика": "Фабрика А",
    "Публиковать в канал": "Опубликовано", "Внутренняя заметка": "Секрет",
}


class CardSelectionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch("services.card_settings._settings", None).start()

    def configure(self, summary=(), details=(), admin=()):
        settings._settings = CardSettings(summary, details, admin)

    def test_parse_headers_by_name_and_only_second_row(self):
        parsed = settings.parse_card_settings([
            ["Другие данные", settings.HEADERS[2], settings.HEADERS[0], settings.HEADERS[1]],
            ["x", "Опт цена; Публиковать в канал", "ID, Цена\nЦвет, id", "Описание; Механизм"],
            ["x", "Секрет", "Фабрика", "Название"],
        ])
        self.assertEqual(parsed, CardSettings(("ID", "Цена", "Цвет"),
                                             ("Описание", "Механизм"),
                                             ("Опт цена", "Публиковать в канал")))

    def test_missing_or_duplicate_header_is_invalid(self):
        for headers in (settings.HEADERS[:2], settings.HEADERS + (settings.HEADERS[0],)):
            with self.assertRaises(ValueError):
                settings.parse_card_settings([headers, ["Название"] * len(headers)])

    def test_empty_selection_is_valid_and_does_not_restore_legacy_fields(self):
        self.assertEqual(settings.parse_card_settings([settings.HEADERS, []]), CardSettings((), (), ()))
        self.configure()
        self.assertEqual(format_product(PRODUCT), "Информация о товаре уточняется.")

    def test_summary_and_details_are_independent(self):
        self.configure(("ID", "Цвет"), ("Описание", "Механизм"))
        summary, details = format_product(PRODUCT), format_product_details(PRODUCT)
        self.assertIn("test-1", summary)
        self.assertIn("серый", summary)
        self.assertNotIn("Мягкий", summary)
        self.assertIn("Мягкий &amp; удобный", details)
        self.assertIn("Еврософа", details)
        self.assertNotIn("test-1", details)
        self.assertNotIn("30 000", details)

    def test_order_deduplication_and_separate_manufacturer_factory(self):
        self.configure(("Производитель", "Фабрика", "ID", "Артикул", "Цена", "Цвет"))
        text = format_product(PRODUCT)
        positions = [text.index(value) for value in ("test-1", "Бренд", "Фабрика А", "30 000", "серый")]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(text.count("test-1"), 1)

    def test_admin_fields_override_both_public_selections(self):
        fields = ("Название", "Цвет", "Опт Цена", "Публиковать в канал")
        self.configure(fields, fields, ("цвет", "Опт цена", "Публиковать в канал"))
        for renderer in (format_product, format_product_details):
            for viewer in (None, -1):
                text = renderer(PRODUCT, viewer_id=viewer)
                for value in ("серый", "22 000", "Опубликовано"):
                    self.assertNotIn(value, text)
            text = renderer(PRODUCT, viewer_id=ADMIN_ID)
            for value in ("серый", "22 000", "Опубликовано"):
                self.assertEqual(text.count(value), 1)

    def test_wholesale_stays_private_even_if_admin_setting_omits_it(self):
        self.configure(("ОПТ  ЦЕНА",), ("Опт цена",))
        for renderer in (format_product, format_product_details):
            self.assertNotIn("22 000", renderer(PRODUCT))

    def test_empty_values_skipped_and_zero_false_preserved(self):
        self.configure(("Цвет", "Механизм", "Цена", "Наличие", "Размер"))
        text = format_product({"Цвет": "nan", "Механизм": "", "Цена": 0,
                               "Наличие": False, "Размер": "200x90 см"})
        self.assertNotIn("Цвет", text)
        self.assertNotIn("Механизм", text)
        self.assertIn("0 руб", text)
        self.assertIn("Нет в наличии", text)
        self.assertNotIn("см см", text)

    def test_html_escaped_for_values_and_custom_field_names(self):
        self.configure(("Название", "<Поле>"))
        text = format_product(dict(PRODUCT, **{"<Поле>": "a & b"}))
        self.assertIn("&lt;Модерн&gt;", text)
        self.assertIn("&lt;Поле&gt;", text)
        self.assertIn("a &amp; b", text)

    def test_fallback_never_enumerates_raw_fields(self):
        text = format_product_details(PRODUCT)
        self.assertIn("Еврософа", text)
        for value in ("Секрет", "22 000", "Опубликовано"):
            self.assertNotIn(value, text)
        self.assertIn("22 000", format_product_details(PRODUCT, viewer_id=ADMIN_ID))

    def test_formatting_uses_cache_only_and_reflects_new_settings(self):
        self.configure(("Цвет",))
        with patch("services.card_settings.fetch_card_settings", side_effect=AssertionError("No network")):
            self.assertIn("серый", format_product(PRODUCT))
            self.configure(("Механизм",))
            self.assertIn("Еврософа", format_product(PRODUCT))
            self.assertNotIn("серый", format_product(PRODUCT))


class SettingsRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.previous = CardSettings(("Цвет",), ("Описание",), ("Опт цена",))
        self.cache_patch = patch("services.card_settings._settings", self.previous)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

    async def test_success_then_failure_keeps_last_successful_snapshot(self):
        latest = CardSettings(("Механизм",), ("Название",), ())
        with patch("services.card_settings.fetch_card_settings", return_value=latest):
            await settings.refresh_card_settings_async()
        with patch("services.card_settings.fetch_card_settings", side_effect=ValueError("bad sheet")):
            with self.assertLogs("services.card_settings", level="WARNING"):
                await settings.refresh_card_settings_async()
                settings.refresh_card_settings()
        self.assertIs(settings.get_card_settings(), latest)

    async def test_first_failure_leaves_safe_fallback(self):
        settings._settings = None
        with patch("services.card_settings.fetch_card_settings", side_effect=TimeoutError()):
            with self.assertLogs("services.card_settings", level="WARNING"):
                await settings.refresh_card_settings_async()
        self.assertIsNone(settings.get_card_settings())
        self.assertNotIn("Секрет", format_product_details(PRODUCT))

    async def test_timeout_does_not_install_late_result(self):
        finished, release = threading.Event(), threading.Event()

        def slow_fetch():
            release.wait(2)
            finished.set()
            return CardSettings((), (), ())

        with patch("services.card_settings.fetch_card_settings", side_effect=slow_fetch), \
                patch("services.card_settings.SETTINGS_TIMEOUT", 0.02):
            try:
                with self.assertLogs("services.card_settings", level="WARNING"):
                    await settings.refresh_card_settings_async()
            finally:
                release.set()
                await asyncio.to_thread(finished.wait, 2)
        self.assertIs(settings.get_card_settings(), self.previous)

    async def test_catalog_and_settings_refresh_independently_without_reindex(self):
        frame = pd.DataFrame([PRODUCT])
        listener = Mock()
        latest = CardSettings(("Механизм",), (), ())
        with patch("services.catalog.CATALOG_CACHE", frame.copy()), \
                patch("services.catalog.QUESTIONS_CACHE", pd.DataFrame()), \
                patch("services.catalog._catalog_listeners", [listener]), \
                patch("services.catalog._fetch_sheets", return_value=(frame, pd.DataFrame())), \
                patch("services.catalog._save_snapshot"), \
                patch("services.card_settings.fetch_card_settings", return_value=latest):
            self.assertTrue(await catalog.reload_catalog_async())
            listener.assert_not_called()
            self.assertIs(settings.get_card_settings(), latest)
        with patch("services.catalog._reload_catalog_data_async", new=AsyncMock(return_value=False)), \
                patch("services.card_settings.fetch_card_settings", return_value=self.previous):
            self.assertFalse(await catalog.reload_catalog_async())
            self.assertIs(settings.get_card_settings(), self.previous)

    async def test_settings_failure_does_not_discard_updated_catalog(self):
        frame = pd.DataFrame([PRODUCT])
        with patch("services.catalog.CATALOG_CACHE", pd.DataFrame()), \
                patch("services.catalog.QUESTIONS_CACHE", pd.DataFrame()), \
                patch("services.catalog._catalog_listeners", []), \
                patch("services.catalog._fetch_sheets", return_value=(frame, pd.DataFrame())), \
                patch("services.catalog._save_snapshot"), \
                patch("services.card_settings.fetch_card_settings", side_effect=ValueError()):
            with self.assertLogs("services.card_settings", level="WARNING"):
                self.assertTrue(await catalog.reload_catalog_async())
            self.assertIs(catalog.CATALOG_CACHE, frame)
            self.assertIs(settings.get_card_settings(), self.previous)

    async def test_fetch_reads_data_without_publication_routes_and_closes_client(self):
        client = Mock(data_sheet="Данные")
        from services.search_settings import FILTER_SETTINGS_SHEET, FILTER_SETTINGS_HEADER
        client._values.side_effect = [
            [settings.HEADERS, ["Название", "Описание", "Опт цена"]],
            [[FILTER_SETTINGS_HEADER], ["Название, Цена"]],
        ]
        with patch("services.card_settings.PublicationSheets", return_value=client):
            fetched = settings.fetch_card_settings()
        self.assertEqual(fetched.summary, ("Название",))
        self.assertEqual([call.args[0] for call in client._values.call_args_list], ["Данные", FILTER_SETTINGS_SHEET])
        self.assertEqual(fetched.search_fields, ("name", "budget"))
        client.read.assert_not_called()
        client.close.assert_called_once()


class SummaryPrivacyRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pagination_uses_viewer_not_bot_and_hides_admin_fields_in_groups(self):
        from handlers import dialog
        options = CardSettings(("Название", "Цвет"), (), ("Цвет", "Опт цена"))
        for chat_type, visible in (("private", True), ("group", False), ("supergroup", False)):
            target = SimpleNamespace(chat=SimpleNamespace(type=chat_type),
                                     from_user=SimpleNamespace(id=987654321))
            with patch("services.card_settings._settings", options), \
                    patch("handlers.dialog.typing", new=AsyncMock()), \
                    patch("handlers.dialog.send_card_text", new=AsyncMock()) as send, \
                    patch("handlers.dialog.remember_product_message"):
                await dialog.send_product(target, PRODUCT, user_id=ADMIN_ID)
            text = send.call_args.args[1]
            self.assertEqual("22 000" in text, visible)
            self.assertEqual("серый" in text, visible)


if __name__ == "__main__":
    unittest.main()
