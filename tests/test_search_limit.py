"""Sheet-driven limit applies only to parameter search, without external API calls."""
import asyncio
from contextlib import ExitStack
import threading
import unittest
from unittest.mock import patch

import pandas as pd

from services import card_settings as settings, cache, catalog, conversation, search
from services.card_settings import CardSettings
from keyboards.main_menu import NAME_SEARCH, ID_SEARCH
import test_customer_behavior_audit as customer_tests


def sheet_values(limit):
    # The actual layout is N:P for card settings and Q for the result limit.
    return [[""] * 13 + list(settings.HEADERS) + [settings.SEARCH_LIMIT_HEADER],
            [""] * 13 + ["Название", "Описание", "Опт цена", limit]]


def products(count=24):
    return pd.DataFrame([
        {"ID": f"test-{i:02}", "Название": "Модель", "Категория": "Кухня", "Подкатегория": "Прямой",
         "Цена": 100 + i, "Размер": "300x60", "Цвет": "белый", "Фото": "", "search_text": "Кухня"}
        for i in range(count)
    ])


class SearchLimitSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(settings, "_settings", None))
        self.stack.enter_context(patch.object(settings, "_search_limit", settings.DEFAULT_SEARCH_LIMIT))

    def test_q2_is_read_by_header_and_only_second_row_is_used(self):
        values = sheet_values(" 23 ")
        values.append([""] * 16 + [99])
        parsed = settings.parse_card_settings(values)
        self.assertEqual(parsed.search_limit, 23)
        self.assertEqual(parsed.summary, ("Название",))
        moved = [[settings.SEARCH_LIMIT_HEADER, *settings.HEADERS], [7, "ID", "", ""]]
        self.assertEqual(settings.parse_card_settings(moved).search_limit, 7)

    def test_only_positive_whole_numbers_are_accepted(self):
        for value in (1, "25", "0012", 200):
            self.assertEqual(settings.parse_search_limit(sheet_values(value)), int(value))
        for value in ("", None, "text", 0, -1, "1.5", "1,5", True, float("nan"), "9" * 101):
            with self.subTest(value=value), self.assertLogs("services.card_settings", level="WARNING"):
                self.assertIsNone(settings.parse_search_limit(sheet_values(value)))
        self.assertIsNone(settings.parse_search_limit([]))
        self.assertIsNone(settings.parse_search_limit([list(settings.HEADERS), ["", "", ""]]))
        values = sheet_values(5)
        values[0].append(settings.SEARCH_LIMIT_HEADER)
        with self.assertLogs("services.card_settings", level="WARNING"):
            self.assertIsNone(settings.parse_search_limit(values))

    async def test_invalid_value_keeps_last_limit_but_updates_card_fields(self):
        with patch.object(settings, "fetch_card_settings", return_value=settings.parse_card_settings(sheet_values(18))):
            settings.refresh_card_settings()
        self.assertEqual(settings.get_search_limit(), 18)
        with self.assertLogs("services.card_settings", level="WARNING"):
            invalid = settings.parse_card_settings(sheet_values(""))
        with patch.object(settings, "fetch_card_settings", return_value=invalid):
            await settings.refresh_card_settings_async()
        self.assertEqual(settings.get_search_limit(), 18)
        self.assertIs(settings.get_card_settings(), invalid)

    async def test_network_failure_keeps_last_value_and_initial_default(self):
        with patch.object(settings, "fetch_card_settings", side_effect=TimeoutError()):
            with self.assertLogs("services.card_settings", level="WARNING"):
                await settings.refresh_card_settings_async()
        self.assertEqual(settings.get_search_limit(), 10)
        with patch.object(settings, "fetch_card_settings", return_value=CardSettings((), (), (), 22)):
            await settings.refresh_card_settings_async()
        with patch.object(settings, "fetch_card_settings", side_effect=ValueError()):
            with self.assertLogs("services.card_settings", level="WARNING"):
                settings.refresh_card_settings()
        self.assertEqual(settings.get_search_limit(), 22)

    async def test_timeout_does_not_install_late_limit(self):
        release, finished = threading.Event(), threading.Event()

        def slow_fetch():
            release.wait(2)
            finished.set()
            return CardSettings((), (), (), 99)

        with patch.object(settings, "fetch_card_settings", side_effect=slow_fetch), \
                patch.object(settings, "SETTINGS_TIMEOUT", 0.02):
            try:
                with self.assertLogs("services.card_settings", level="WARNING"):
                    await settings.refresh_card_settings_async()
            finally:
                release.set()
                await asyncio.to_thread(finished.wait, 2)
        self.assertEqual(settings.get_search_limit(), 10)

    async def test_catalog_refresh_loads_limit_without_reindexing_unchanged_products(self):
        frame = products()
        from unittest.mock import Mock
        listener = Mock()
        with patch.object(catalog, "CATALOG_CACHE", frame.copy()), \
                patch.object(catalog, "QUESTIONS_CACHE", pd.DataFrame()), \
                patch.object(catalog, "_catalog_listeners", [listener]), \
                patch.object(catalog, "_fetch_sheets", return_value=(frame, pd.DataFrame())), \
                patch.object(catalog, "_save_snapshot"), \
                patch.object(settings, "fetch_card_settings", return_value=settings.parse_card_settings(sheet_values(17))):
            self.assertTrue(await catalog.reload_catalog_async())
        self.assertEqual(settings.get_search_limit(), 17)
        listener.assert_not_called()


class ParameterSearchLimitTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("services.search.get_catalog", return_value=products()))
        self.stack.enter_context(patch("services.search.log_search"))
        self.stack.enter_context(patch.object(settings, "_search_limit", 18))
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)

    def test_limit_is_applied_after_filters_and_sorting_without_old_caps(self):
        self.assertEqual(len(search.search("кухня", {"category": "кухня"})), 18)
        result = search.search("кухня", {"category": "кухня", "max_price": 104})
        self.assertEqual([p["ID"] for p in result], [f"test-{i:02}" for i in range(5)])

    def test_new_limit_uses_new_cache_entry_for_identical_query(self):
        self.assertEqual(len(search.search("кухня", {"category": "кухня"})), 18)
        settings._search_limit = 3
        self.assertEqual(len(search.search("кухня", {"category": "кухня"})), 3)
        settings._search_limit = 23
        self.assertEqual(len(search.search("кухня", {"category": "кухня"})), 23)

    def test_ai_reorders_and_preserves_all_other_products_before_limit(self):
        with patch("services.search.ask_llm", return_value={"success": True,
                                                          "content": "test-03 test-03 missing test-01 test-02"}):
            result = search.search("кухня для интерьера", {"category": "кухня"})
        self.assertEqual(len(result), 18)
        self.assertEqual([p["ID"] for p in result[:3]], ["test-03", "test-01", "test-02"])
        self.assertEqual(len({p["ID"] for p in result}), 18)


class SearchLimitJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(customer_tests.CustomerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(customer_tests.CustomerJourneys.tearDownClass.__func__)
    asyncTearDown = customer_tests.CustomerJourneys.asyncTearDown
    transport = customer_tests.CustomerJourneys.transport
    send = customer_tests.CustomerJourneys.send
    click = customer_tests.CustomerJourneys.click
    replies = customer_tests.CustomerJourneys.replies

    def setUp(self):
        customer_tests.CustomerJourneys.setUp(self)
        self.products = products()
        catalog.CATALOG_CACHE = self.products
        catalog.QUESTIONS_CACHE = pd.DataFrame()
        self.stack.enter_context(patch.object(settings, "_search_limit", 18))

    async def test_summary_saved_results_and_pagination_share_limit_above_fifteen(self):
        await self.send("кухня")
        self.assertEqual(len(conversation.get_search_results(1)), 18)
        self.assertTrue(any("Нашёл 18" in getattr(reply, "text", "") for reply in self.replies()))
        self.assertTrue(any(button.text == "1/18" for row in self.replies()[-1].reply_markup.inline_keyboard
                            for button in row))
        settings._search_limit = 2
        await self.click("product:prev:0")
        self.assertEqual(conversation.get_search_index(1), 17)
        self.assertEqual(len(conversation.get_search_results(1)), 18)
        await self.send("кухня")
        self.assertEqual(len(conversation.get_search_results(1)), 2)

    async def test_name_search_returns_all_results_even_with_small_parameter_limit(self):
        settings._search_limit = 2
        await self.send(NAME_SEARCH)
        await self.send("Модель")
        self.assertEqual(len(conversation.get_search_results(1)), 24)
        await self.click("product:prev:0")
        self.assertEqual(conversation.get_search_index(1), 23)

    async def test_id_search_returns_all_requested_products_even_with_small_parameter_limit(self):
        settings._search_limit = 2
        await self.send(ID_SEARCH)
        await self.send(" ".join(self.products["ID"]))
        self.assertEqual(len(conversation.get_search_results(1)), 24)


if __name__ == "__main__":
    unittest.main()
