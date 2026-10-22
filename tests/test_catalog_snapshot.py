"""Сетевые сбои, повторные попытки и восстановление сохранённых листов без внешних API."""
import asyncio
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError, URLError

import pandas as pd
from pandas.testing import assert_frame_equal

from services import catalog, cache
from services.catalog_snapshot import save_snapshot, load_snapshot
import test_customer_behavior_audit as audit
from config import ITEM_MENU_SEARCH
from services import conversation


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "catalog_snapshot.json"
        self.source = ("https://example.test/catalog", "https://example.test/questions")
        self.products = pd.DataFrame([
            {"ID": "00001", "Название": "Анна", "Цена": 50000.5, "Цвет": "белый"},
            {"ID": "00002", "Название": "Берёза", "Цена": float("nan"), "Цвет": "серый"},
        ])
        self.questions = pd.DataFrame([{"category": "кухня", "field": "color", "question": "Какой цвет?", "order": 1}])

    def test_restart_round_trip_preserves_leading_zero_ids_and_numeric_prices(self):
        save_snapshot(self.path, self.source, self.products, self.questions)
        products, questions = load_snapshot(self.path, self.source)
        assert_frame_equal(products, self.products)
        assert_frame_equal(questions, self.questions)
        self.assertIn("saved_at", json.loads(self.path.read_text(encoding="utf-8")))

    def test_failed_atomic_replace_keeps_previous_copy_and_removes_temporary_file(self):
        save_snapshot(self.path, self.source, self.products, self.questions)
        original = self.path.read_bytes()
        changed = self.products.copy()
        changed.loc[0, "Цена"] = 99000
        with patch("services.catalog_snapshot.os.replace", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                save_snapshot(self.path, self.source, changed, self.questions)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_different_spreadsheet_and_invalid_versions_are_rejected(self):
        save_snapshot(self.path, self.source, self.products, self.questions)
        with self.assertRaises(ValueError):
            load_snapshot(self.path, ("other-catalog", self.source[1]))
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        for version in (2, True):
            payload["version"] = version
            self.path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_snapshot(self.path, self.source)

    def test_empty_successful_catalog_replaces_old_products(self):
        save_snapshot(self.path, self.source, self.products, self.questions)
        save_snapshot(self.path, self.source, self.products.iloc[:0], self.questions)
        products, questions = load_snapshot(self.path, self.source)
        self.assertTrue(products.empty)
        assert_frame_equal(questions, self.questions)


class CatalogRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(temporary) / "catalog_snapshot.json"
        self.products = pd.DataFrame([{"ID": "00001", "Название": "Анна", "Категория": "кухня", "Цена": 50000}])
        self.questions = pd.DataFrame([{"category": "*", "field": "category", "question": "Мебель?", "order": 0}])
        for name, value in (("CATALOG_CACHE", None), ("QUESTIONS_CACHE", None),
                            ("CATALOG_SNAPSHOT_PATH", self.path), ("_catalog_listeners", [])):
            self.stack.enter_context(patch.object(catalog, name, value))
        self.stack.enter_context(patch.object(catalog, "refresh_card_settings", Mock()))
        self.stack.enter_context(patch.object(catalog, "refresh_card_settings_async", AsyncMock()))
        self.stack.enter_context(patch.object(catalog, "SHEETS_RETRY_DELAY", 0))
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)

    def write_copy(self):
        save_snapshot(self.path, (catalog.DOC_SHEETS_URL, catalog.QUESTIONS_SHEETS_URL), self.products, self.questions)

    async def test_getters_restore_saved_catalog_without_waiting_for_network(self):
        self.write_copy()
        with patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("Unexpected network")):
            assert_frame_equal(catalog.get_catalog(), self.products)
            assert_frame_equal(catalog.get_questions(), self.questions)

    async def test_async_failure_at_startup_restores_copy(self):
        self.write_copy()
        with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError("TLS timeout")):
            self.assertFalse(await catalog.reload_catalog_async())
        assert_frame_equal(catalog.CATALOG_CACHE, self.products)
        assert_frame_equal(catalog.QUESTIONS_CACHE, self.questions)

    async def test_successful_refresh_saves_both_sheets_for_next_start(self):
        with patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)):
            self.assertTrue(await catalog.reload_catalog_async())
        catalog.CATALOG_CACHE = catalog.QUESTIONS_CACHE = None
        with patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("Unexpected network")):
            assert_frame_equal(catalog.get_catalog(), self.products)

    async def test_synchronous_refresh_also_persists_successful_pair(self):
        with patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)):
            catalog.reload_catalog()
        products, questions = load_snapshot(self.path, (catalog.DOC_SHEETS_URL, catalog.QUESTIONS_SHEETS_URL))
        assert_frame_equal(products, self.products)
        assert_frame_equal(questions, self.questions)

    async def test_failed_refresh_preserves_fresher_memory_and_disk(self):
        self.write_copy()
        previous = self.path.read_bytes()
        newer = self.products.copy()
        newer.loc[0, "Цена"] = 75000
        catalog._install_sheets(newer, self.questions)
        with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError()):
            self.assertFalse(await catalog.reload_catalog_async())
        assert_frame_equal(catalog.CATALOG_CACHE, newer)
        self.assertEqual(self.path.read_bytes(), previous)

    async def test_missing_corrupt_or_wrong_source_copy_does_not_crash(self):
        for content in (None, "not json", '{"version": 1, "source": []}'):
            with self.subTest(content=content):
                catalog.CATALOG_CACHE = catalog.QUESTIONS_CACHE = None
                if content is not None:
                    self.path.write_text(content, encoding="utf-8")
                with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError()):
                    self.assertFalse(await catalog.reload_catalog_async())
                self.assertTrue(catalog.CATALOG_CACHE.empty)
                self.assertTrue(catalog.QUESTIONS_CACHE.empty)

    async def test_disk_write_error_does_not_discard_successful_network_refresh(self):
        with patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)), \
             patch.object(catalog, "save_snapshot", side_effect=OSError("read-only filesystem")):
            self.assertTrue(await catalog.reload_catalog_async())
        assert_frame_equal(catalog.CATALOG_CACHE, self.products)

    async def test_timeout_cannot_install_or_save_late_worker_result(self):
        self.write_copy()
        previous = self.path.read_bytes()
        started, release = threading.Event(), threading.Event()
        def slow_fetch():
            started.set()
            release.wait(2)
            return self.products.assign(Цена=99000), self.questions
        with patch.object(catalog, "_fetch_sheets", side_effect=slow_fetch), \
             patch.object(catalog, "REFRESH_TIMEOUT", 0.03):
            task = asyncio.create_task(catalog.reload_catalog_async())
            try:
                await asyncio.to_thread(started.wait, 1)
                self.assertFalse(await task)
            finally:
                release.set()
        await asyncio.sleep(0.02)
        self.assertEqual(self.path.read_bytes(), previous)
        assert_frame_equal(catalog.CATALOG_CACHE, self.products)

    async def test_tls_failure_is_retried_and_then_succeeds(self):
        with patch.object(catalog, "urlopen", side_effect=[
            URLError(TimeoutError("TLS handshake")),
            BytesIO(b"ID,Name\n00001,Anna\n"), BytesIO(b"question\nColor?\n"),
        ]) as request, patch("builtins.print") as output:
            frames = await asyncio.to_thread(catalog._fetch_sheets)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(len(frames[0]), 1)
        self.assertEqual(len(frames[1]), 1)
        retry = output.call_args_list[0].args[0]
        self.assertIn("лист каталога", retry)
        self.assertIn("URLError", retry)
        self.assertIn("TLS handshake", retry)

    async def test_http_400_log_identifies_failed_sheet_and_exception(self):
        error = HTTPError("https://example.test/questions", 400, "Bad Request", {}, None)
        with patch.object(catalog, "urlopen", side_effect=[
            BytesIO(b"ID,Name\n00001,Anna\n"), error,
        ]) as request, patch("builtins.print") as output:
            self.assertFalse(await catalog.reload_catalog_async())
        self.assertEqual(request.call_count, 2)
        failure = output.call_args_list[0].args[0]
        self.assertIn("листа вопросов", failure)
        self.assertIn("HTTPError", failure)
        self.assertIn("400", failure)

    async def test_timeout_without_message_is_identifiable_in_log(self):
        with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError()), \
             patch("builtins.print") as output:
            self.assertFalse(await catalog.reload_catalog_async())
        self.assertIn("TimeoutError", output.call_args_list[0].args[0])

    async def test_second_sheet_retries_do_not_refetch_first_sheet(self):
        with patch.object(catalog, "urlopen", side_effect=[
            BytesIO(b"ID,Name\n00001,Anna\n"), TimeoutError(), TimeoutError(), TimeoutError(),
        ]) as request:
            with self.assertRaises(TimeoutError):
                await asyncio.to_thread(catalog._fetch_sheets)
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         [catalog.DOC_SHEETS_URL] + [catalog.QUESTIONS_SHEETS_URL] * 3)

    async def test_permanent_http_error_does_not_retry(self):
        error = HTTPError("https://example.test", 403, "Forbidden", {}, None)
        with patch.object(catalog, "urlopen", side_effect=error) as request:
            with self.assertRaises(HTTPError):
                await asyncio.to_thread(catalog._fetch_sheets)
        request.assert_called_once()

    async def test_retry_deadline_stops_worker_without_starting_another_request(self):
        with patch.object(catalog.time, "monotonic", side_effect=[0, 0, 76, 76]), \
             patch.object(catalog, "urlopen", side_effect=TimeoutError()) as request:
            with self.assertRaises(TimeoutError):
                catalog._fetch_sheets()
        request.assert_called_once()


class OfflineSearchJourney(unittest.IsolatedAsyncioTestCase):
    setUpClass = audit.CustomerJourneys.__dict__["setUpClass"]
    tearDownClass = audit.CustomerJourneys.__dict__["tearDownClass"]
    setUp = audit.CustomerJourneys.setUp
    asyncTearDown = audit.CustomerJourneys.asyncTearDown
    transport = audit.CustomerJourneys.transport
    send = audit.CustomerJourneys.send
    replies = audit.CustomerJourneys.replies

    async def test_unified_search_works_after_restart_without_sheets_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalog_snapshot.json"
            save_snapshot(path, (catalog.DOC_SHEETS_URL, catalog.QUESTIONS_SHEETS_URL), self.products, self.questions)
            with patch.object(catalog, "CATALOG_SNAPSHOT_PATH", path), \
                 patch.object(catalog, "CATALOG_CACHE", None), \
                 patch.object(catalog, "QUESTIONS_CACHE", None):
                await self.send(ITEM_MENU_SEARCH)
                await self.send("диван Адмирал серый до 60000")
                self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")
                self.assertFalse(any("Каталог временно недоступен" in (reply.text or "") for reply in self.replies()))
