"""Local regression checks; no Google Sheets or Telegram requests."""
import asyncio
from io import BytesIO
import threading
import time
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
import unittest
from unittest.mock import AsyncMock, Mock

import pandas as pd

from services import cache
from services.colors import normalize_colors
from services.diagnostics import BotDiagnostics
from services.formatter import format_product, get_product_id
from keyboards.dynamic import product_callback_id
from test_no_results_dialog import load_functions


class CatalogRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cache.clear_cache()
        self.old = pd.DataFrame([{"ID": "1", "Цена": 100}])
        self.questions = pd.DataFrame([{"question": "Цена?"}])
        self.ns = {
            "asyncio": asyncio, "pd": pd, "BytesIO": BytesIO,
            "CATALOG_CACHE": self.old, "QUESTIONS_CACHE": self.questions,
            "clear_cache": cache.clear_cache, "REFRESH_TIMEOUT": 1,
            "SHEETS_TIMEOUT": 10, "DOC_SHEETS_URL": "catalog",
            "QUESTIONS_SHEETS_URL": "questions", "print": lambda *args: None,
            "_catalog_listeners": [],
            "bot_diagnostics": BotDiagnostics(),
            "refresh_card_settings_async": AsyncMock(),
            "normalize_colors": normalize_colors,
            "time": Mock(monotonic=time.monotonic),
            "SHEETS_ATTEMPTS": 3, "SHEETS_RETRY_DELAY": 0,
            "HTTPError": HTTPError, "URLError": URLError, "IncompleteRead": IncompleteRead,
            "_save_snapshot": Mock(), "restore_catalog_snapshot": Mock(return_value=False),
        }
        load_functions("services/catalog.py", {
            "_normalize", "_fetch_sheet", "_fetch_sheets", "_install_sheets", "_load_failed",
            "reload_catalog_async", "_reload_catalog_data_async",
        }, self.ns)
        cache.set_cache("search", [{"ID": "1", "Цена": 100}])

    async def test_changed_catalog_invalidates_search_but_identical_does_not(self):
        self.ns["_fetch_sheets"] = Mock(return_value=(self.old.copy(), self.questions))
        self.assertTrue(await self.ns["reload_catalog_async"]())
        self.assertIsNotNone(cache.get_cache("search"))
        changed = pd.DataFrame([{"ID": "1", "Цена": 200}])
        self.ns["_fetch_sheets"].return_value = changed, self.questions
        self.assertTrue(await self.ns["reload_catalog_async"]())
        self.assertIsNone(cache.get_cache("search"))
        self.assertEqual(self.ns["CATALOG_CACHE"].iloc[0]["Цена"], 200)

    async def test_second_sheet_failure_preserves_both_snapshots_and_cache(self):
        self.ns["urlopen"] = Mock(side_effect=[
            BytesIO(b'ID,price\n1,200\n'), *[TimeoutError("questions unavailable") for _ in range(3)],
        ])
        self.assertFalse(await self.ns["reload_catalog_async"]())
        self.assertIs(self.ns["CATALOG_CACHE"], self.old)
        self.assertIs(self.ns["QUESTIONS_CACHE"], self.questions)
        self.assertIsNotNone(cache.get_cache("search"))
        self.assertGreater(self.ns["urlopen"].call_args.kwargs["timeout"], 0)
        self.assertLessEqual(self.ns["urlopen"].call_args.kwargs["timeout"], 10)

    async def test_slow_load_does_not_block_loop_or_install_after_timeout(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def slow_fetch():
            started.set()
            release.wait(2)
            finished.set()
            return pd.DataFrame(), pd.DataFrame()

        self.ns["_fetch_sheets"] = slow_fetch
        self.ns["REFRESH_TIMEOUT"] = 0.05
        task = asyncio.create_task(self.ns["reload_catalog_async"]())
        try:
            for _ in range(100):
                if started.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(started.is_set())
            self.assertFalse(finished.is_set())
            self.assertFalse(await task)
        finally:
            release.set()
            await asyncio.to_thread(finished.wait, 2)
        self.assertIs(self.ns["CATALOG_CACHE"], self.old)
        self.assertIsNotNone(cache.get_cache("search"))


class CurrentProductTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Mock()
        self.ns = {"get_catalog": self.catalog, "get_product_id": get_product_id,
                   "product_callback_id": product_callback_id}
        load_functions("handlers/dialog.py", {"find_product", "find_current_product"}, self.ns)
        self.previous = [{"ID": "1", "Цена": 100}]

    def test_old_card_uses_current_price(self):
        self.catalog.return_value = pd.DataFrame([{"ID": "1", "Цена": 200}])
        self.assertEqual(self.ns["find_current_product"](self.previous, "1")["Цена"], 200)

    def test_removed_product_does_not_fall_back_to_index(self):
        self.catalog.return_value = pd.DataFrame([{"ID": "2"}, {"ID": "3"}])
        self.assertIsNone(self.ns["find_current_product"](self.previous, "1"))

    def test_hidden_product_is_unavailable(self):
        ns = {"pd": pd, "normalize_colors": normalize_colors}
        load_functions("services/catalog.py", {"_normalize"}, ns)
        self.catalog.return_value = ns["_normalize"](pd.DataFrame([
            {"ID": "1", "Название": "Кухня", "Показывать": "Нет"},
        ]))
        self.assertIsNone(self.ns["find_current_product"](self.previous, "1"))

    def test_delivery_default_and_explicit_value(self):
        for value in (None, "", "nan"):
            text = format_product({"Сроки доставки": value})
            self.assertIn("уточните у менеджера", text)
            self.assertNotIn("1-2 недели", text)
        self.assertIn("3 недели", format_product({"Сроки доставки": "3 недели"}))


if __name__ == "__main__":
    unittest.main()
