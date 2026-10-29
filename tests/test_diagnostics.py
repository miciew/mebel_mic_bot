"""Диагностика без сети: корректность свежести, права и сохранение поведения бота."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd

from config import ADMIN_ID
from handlers import diagnostics
from keyboards.main_menu import ADMIN, DIAGNOSTICS, main_menu_for
from keyboards.admin_menu import admin_menu
from services import catalog
from services.catalog_snapshot import save_snapshot
from services.diagnostics import (BotDiagnostics, DiagnosticLogHandler, install_log_capture,
                                  remove_log_capture)
import test_product_features as product_features


class DiagnosticStateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 26, 10, tzinfo=timezone.utc)
        self.state = BotDiagnostics(clock=lambda: self.now)

    def test_snapshot_restore_is_not_a_successful_network_refresh(self):
        self.state.catalog_loaded("snapshot")
        self.assertIsNone(self.state.snapshot()["last_success"])
        self.assertEqual(self.state.snapshot()["catalog_source"], "snapshot")

    def test_success_failure_and_cancel_track_freshness_independently(self):
        self.state.refresh_started()
        self.state.catalog_loaded("network")
        self.state.refresh_finished(True)
        successful = self.state.snapshot()["last_success"]
        self.now += timedelta(minutes=5)
        self.state.refresh_started()
        self.state.refresh_finished(False)
        info = self.state.snapshot()
        self.assertEqual(info["last_success"], successful)
        self.assertEqual(info["last_attempt"], self.now)
        self.assertFalse(info["last_result"])
        self.assertEqual(info["refreshing"], 0)
        self.state.refresh_started()
        self.state.refresh_finished(None)
        self.assertEqual(self.state.snapshot()["refreshing"], 0)

    def test_error_ring_is_bounded_deduplicated_and_has_no_exception_text(self):
        secret = "123456789:abcSECRETsecretTOKENvalue0123456789"
        for _ in range(3):
            self.state.record_error("Google Sheets", TimeoutError(secret))
        self.assertEqual(len(self.state.snapshot()["errors"]), 1)
        self.assertEqual(self.state.snapshot()["errors"][0].count, 3)
        self.now += timedelta(seconds=61)
        self.state.record_error("Google Sheets", TimeoutError(secret))
        self.assertEqual(len(self.state.snapshot()["errors"]), 2)
        for index in range(10):
            self.state.record_error(f"Source {index}", RuntimeError(secret))
        errors = self.state.snapshot()["errors"]
        self.assertEqual(len(errors), 5)
        self.assertEqual(errors[0].source, "Source 9")
        self.assertNotIn(secret, repr(errors))

    def test_logging_captures_types_without_tokens_or_customer_text(self):
        handler = DiagnosticLogHandler(self.state)
        secret = "Bearer password-private client-phone-79000000000"
        record = logging.LogRecord("aiogram.dispatcher", logging.ERROR, "", 0,
                                   "Failed: TelegramNetworkError %s", (secret,), None)
        handler.handle(record)
        handler.handle(record)
        errors = self.state.snapshot()["errors"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].kind, "TelegramNetworkError")
        self.assertEqual(errors[0].count, 1)
        self.assertNotIn(secret, repr(errors))
        foreign = logging.LogRecord("unrelated", logging.ERROR, "", 0, "Error", (), None)
        handler.handle(foreign)
        self.assertEqual(len(self.state.snapshot()["errors"]), 1)

    def test_install_is_idempotent_and_handles_nonpropagating_photo_logger(self):
        handler = install_log_capture(self.state)
        self.addCleanup(remove_log_capture, handler)
        self.assertIs(install_log_capture(self.state), handler)
        logger = logging.getLogger("services.photo_index")
        with patch.object(logger, "propagate", False):
            logger.error("Photo index: TimeoutError")
        self.assertEqual(self.state.snapshot()["errors"][0].kind, "TimeoutError")

    def test_admin_keyboard_does_not_expose_diagnostics_to_clients_or_groups(self):
        labels = lambda keyboard: [button.text for row in keyboard.keyboard for button in row]
        self.assertIn(ADMIN, labels(main_menu_for(ADMIN_ID)))
        self.assertNotIn(DIAGNOSTICS, labels(main_menu_for(ADMIN_ID)))
        self.assertIn(DIAGNOSTICS, labels(admin_menu))
        self.assertNotIn(ADMIN, labels(main_menu_for(1)))
        self.assertNotIn(ADMIN, labels(main_menu_for(ADMIN_ID, "group")))
        self.assertNotIn(DIAGNOSTICS, labels(main_menu_for(1)))
        self.assertNotIn(DIAGNOSTICS, labels(main_menu_for(ADMIN_ID, "group")))


class DiagnosticCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "snapshot.json"
        self.now = datetime(2026, 10, 26, 10, tzinfo=timezone.utc)
        self.state = BotDiagnostics(clock=lambda: self.now)
        self.products = pd.DataFrame([{"ID": "1", "Категория": "Шкаф", "Название": "Анна"}])
        self.questions = pd.DataFrame([{"question": "Цвет?"}])
        for name, value in (("bot_diagnostics", self.state), ("CATALOG_CACHE", None),
                            ("QUESTIONS_CACHE", None), ("_catalog_listeners", []),
                            ("CATALOG_SNAPSHOT_PATH", self.path),
                            ("refresh_card_settings", Mock()), ("refresh_card_settings_async", AsyncMock())):
            self.stack.enter_context(patch.object(catalog, name, value))

    async def test_identical_catalog_still_updates_last_success(self):
        with patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)):
            self.assertTrue(await catalog.reload_catalog_async())
            first = self.state.snapshot()["last_success"]
            self.now += timedelta(minutes=5)
            self.assertTrue(await catalog.reload_catalog_async())
        self.assertGreater(self.state.snapshot()["last_success"], first)
        self.assertTrue(self.state.snapshot()["last_result"])

    async def test_sync_refresh_and_disk_failure_are_not_confused_with_network_failure(self):
        with (patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)),
              patch.object(catalog, "save_snapshot", side_effect=PermissionError("secret path"))):
            catalog.reload_catalog()
        info = self.state.snapshot()
        self.assertEqual(info["last_success"], self.now)
        self.assertTrue(info["last_result"])
        self.assertEqual(info["errors"][0].kind, "PermissionError")

    async def test_failure_keeps_previous_success_and_catalog(self):
        with patch.object(catalog, "_fetch_sheets", return_value=(self.products, self.questions)):
            await catalog.reload_catalog_async()
        first = self.state.snapshot()["last_success"]
        self.now += timedelta(minutes=5)
        with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError("secret URL")):
            self.assertFalse(await catalog.reload_catalog_async())
        self.assertIs(catalog.CATALOG_CACHE, self.products)
        self.assertEqual(self.state.snapshot()["last_success"], first)
        self.assertFalse(self.state.snapshot()["last_result"])

    async def test_restoring_copy_during_failed_refresh_never_marks_network_success(self):
        save_snapshot(self.path, (catalog.DOC_SHEETS_URL, catalog.QUESTIONS_SHEETS_URL),
                      self.products, self.questions)
        with patch.object(catalog, "_fetch_sheets", side_effect=TimeoutError()):
            await catalog.reload_catalog_async()
        info = self.state.snapshot()
        self.assertEqual(info["catalog_source"], "snapshot")
        self.assertIsNone(info["last_success"])
        self.assertFalse(info["last_result"])

    async def test_timeout_cannot_register_late_success(self):
        import asyncio
        import threading
        release, started = threading.Event(), threading.Event()
        def slow():
            started.set()
            release.wait(2)
            return self.products, self.questions
        with (patch.object(catalog, "_fetch_sheets", side_effect=slow),
              patch.object(catalog, "REFRESH_TIMEOUT", 0.02)):
            task = asyncio.create_task(catalog.reload_catalog_async())
            try:
                await asyncio.to_thread(started.wait, 1)
                self.assertFalse(await task)
            finally:
                release.set()
        await asyncio.sleep(0.02)
        self.assertIsNone(self.state.snapshot()["last_success"])
        self.assertFalse(self.state.snapshot()["last_result"])
        self.assertEqual(self.state.snapshot()["refreshing"], 0)


class DiagnosticRoutingTests(unittest.IsolatedAsyncioTestCase):
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.state = BotDiagnostics()
        self.stack.enter_context(patch.object(diagnostics, "bot_diagnostics", self.state))
        self.dp.include_router(diagnostics.router)
        self.dp.sub_routers.remove(diagnostics.router)
        self.dp.sub_routers.insert(0, diagnostics.router)
        self.routers = (diagnostics.router, *self.routers)
        self.dp.update.outer_middleware(diagnostics.DiagnosticsMiddleware(self.state))

    async def test_admin_commands_and_refresh_use_memory_without_network(self):
        self.state.refresh_started()
        self.state.catalog_loaded("network")
        self.state.refresh_finished(True)
        self.state.record_error("Google Sheets", TimeoutError("client text and token"))
        for command in ("/diagnostics", "/status", DIAGNOSTICS):
            await self.send(command, user=ADMIN_ID)
            text = self.messages[-1].text
            self.assertIn("Товаров в памяти (для клиентов): 2", text)
            self.assertIn("Успешное обновление Google Sheets:", text)
            self.assertIn("TimeoutError", text)
            self.assertNotIn("client text and token", text)
            self.assertLess(len(text), 4096)
        await self.press("diag:refresh", user=ADMIN_ID)
        self.assertIn("Диагностика бота", self.messages[-1].text)

    async def test_non_admin_group_and_wrong_callback_owner_cannot_read_report(self):
        for kwargs in ({"user": 1}, {"user": ADMIN_ID, "chat_type": "group"}):
            await self.send("/diagnostics", **kwargs)
            self.assertNotIn("Товаров в памяти", self.messages[-1].text)
        for kwargs in ({"user": 1}, {"user": ADMIN_ID, "chat_type": "group"},
                       {"user": ADMIN_ID, "chat_id": 98765}):
            count = len(self.messages)
            await self.press("diag:refresh", **kwargs)
            self.assertEqual(len(self.messages), count)
            self.assertTrue(self.calls[-1].show_alert)

    async def test_snapshot_empty_catalog_and_error_report_are_distinguished(self):
        self.state.catalog_loaded("snapshot")
        await self.send("/diagnostics", user=ADMIN_ID)
        self.assertIn("Источник каталога: локальная копия", self.messages[-1].text)
        self.assertIn("ещё не было после запуска", self.messages[-1].text)
        self.state.refresh_started()
        self.state.refresh_finished(False)
        self.state.catalog_source = "none"
        with patch.object(catalog, "CATALOG_CACHE", pd.DataFrame()):
            await self.send("/diagnostics", user=ADMIN_ID)
        self.assertIn("каталог недоступен", self.messages[-1].text)
        self.assertIn("Товаров в памяти (для клиентов): 0", self.messages[-1].text)

    async def test_report_preserves_existing_product_draft(self):
        await self.send("/add_product", user=ADMIN_ID)
        before = self.creator.store.get(ADMIN_ID)
        await self.send("/diagnostics", user=ADMIN_ID)
        self.assertIn("Диагностика бота", self.messages[-1].text)
        self.assertEqual(self.creator.store.get(ADMIN_ID), before)

    async def test_middleware_preserves_handler_result_and_reraises_errors(self):
        middleware = diagnostics.DiagnosticsMiddleware(self.state)
        self.assertEqual(await middleware(AsyncMock(return_value="ok"), Mock(), {}), "ok")
        with self.assertRaises(TimeoutError):
            await middleware(AsyncMock(side_effect=TimeoutError("secret")), Mock(), {})
        info = self.state.snapshot()
        self.assertIsNotNone(info["last_update"])
        self.assertEqual(info["errors"][0].kind, "TimeoutError")
        self.assertNotIn("secret", repr(info["errors"]))


if __name__ == "__main__":
    unittest.main()
