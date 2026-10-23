"""API startup/shutdown and bounded synchronous search without network traffic."""
import asyncio
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import AsyncMock, Mock

import pandas as pd

from api.catalog import CatalogRuntime
from api.errors import ApiError
from api.search import SearchRunner
from api.settings import Settings


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def source(self, frame=None):
        source = SimpleNamespace(CATALOG_CACHE=frame, restore_catalog_snapshot=Mock(return_value=False),
                                 reload_catalog_async=AsyncMock(return_value=False))
        source.get_catalog = Mock(side_effect=lambda: source.CATALOG_CACHE)
        return source

    async def test_snapshot_is_available_before_initial_refresh_finishes(self):
        source = self.source()
        frame = pd.DataFrame([{"ID": "00125", "Показывать": "Да"}])
        entered, release = asyncio.Event(), asyncio.Event()
        def restore():
            source.CATALOG_CACHE = frame
            return True
        async def refresh():
            entered.set()
            await release.wait()
            return False
        source.restore_catalog_snapshot.side_effect = restore
        source.reload_catalog_async.side_effect = refresh
        runtime = CatalogRuntime(catalog_source=source)
        await runtime.start()
        try:
            await entered.wait()
            self.assertIs(runtime.frame(), frame)
            self.assertTrue(runtime.health().catalog_loaded)
            self.assertEqual(runtime.health().products, 1)
            source.get_catalog.reset_mock()
            runtime.health()
            source.get_catalog.assert_not_called()
        finally:
            release.set()
            await runtime.close()

    async def test_cold_failure_does_not_trigger_sync_loading_in_request(self):
        source = self.source()
        finished = asyncio.Event()
        async def failure():
            source.CATALOG_CACHE = pd.DataFrame()
            finished.set()
            return False
        source.reload_catalog_async.side_effect = failure
        runtime = CatalogRuntime(catalog_source=source)
        await runtime.start()
        try:
            await finished.wait()
            await asyncio.sleep(0)
            self.assertFalse(runtime.health().catalog_loaded)
            with self.assertRaises(ApiError) as error:
                runtime.frame()
            self.assertEqual(error.exception.status, 503)
            source.get_catalog.assert_not_called()
        finally:
            await runtime.close()

    async def test_empty_success_is_loaded_and_getter_does_not_reload(self):
        source = self.source()
        finished = asyncio.Event()
        async def success():
            source.CATALOG_CACHE = pd.DataFrame(columns=["ID", "Название"])
            finished.set()
            return True
        source.reload_catalog_async.side_effect = success
        runtime = CatalogRuntime(catalog_source=source)
        await runtime.start()
        try:
            await finished.wait()
            await asyncio.sleep(0)
            self.assertEqual(runtime.health().model_dump(), {"status": "ok", "catalog_loaded": True, "products": 0})
            self.assertTrue(runtime.frame().empty)
        finally:
            await runtime.close()

    async def test_one_refresh_owner_and_shutdown_waits_for_inflight_refresh(self):
        source = self.source(pd.DataFrame([{"ID": "a"}]))
        entered, release = asyncio.Event(), asyncio.Event()
        async def refresh():
            entered.set()
            await release.wait()
            return False
        source.reload_catalog_async.side_effect = refresh
        runtime = CatalogRuntime(catalog_source=source)
        await runtime.start()
        await runtime.start()
        await entered.wait()
        close = asyncio.create_task(runtime.close())
        await asyncio.sleep(0)
        self.assertFalse(close.done())
        release.set()
        await close
        source.reload_catalog_async.assert_awaited_once()
        source.restore_catalog_snapshot.assert_called_once()
        self.assertIsNone(runtime.task)

    async def test_failed_refresh_keeps_previous_usable_frame(self):
        frame = pd.DataFrame([{"ID": "old"}])
        source = self.source(frame)
        runtime = CatalogRuntime(catalog_source=source)
        await runtime.start()
        try:
            await asyncio.sleep(0)
            self.assertIs(runtime.frame(), frame)
            self.assertEqual(runtime.health().products, 1)
        finally:
            await runtime.close()

    async def test_refresh_can_recover_after_initial_failure(self):
        source = self.source()
        refreshed = asyncio.Event()
        calls = 0
        async def reload():
            nonlocal calls
            calls += 1
            if calls == 1:
                return False
            source.CATALOG_CACHE = pd.DataFrame([{"ID": "recovered"}])
            refreshed.set()
            return True
        source.reload_catalog_async.side_effect = reload
        runtime = CatalogRuntime(interval=0.01, catalog_source=source)
        await runtime.start()
        try:
            await asyncio.wait_for(refreshed.wait(), 1)
            await asyncio.sleep(0)
            self.assertEqual(runtime.frame().iloc[0]["ID"], "recovered")
        finally:
            await runtime.close()


class SearchRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_keeps_slot_reserved_until_thread_really_finishes(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        runner = SearchRunner(1, 0.02)
        def slow():
            entered.set()
            release.wait(2)
            finished.set()
            return "late"
        try:
            with self.assertRaises(ApiError) as timeout:
                await runner.run(slow)
            self.assertTrue(entered.is_set())
            self.assertEqual(timeout.exception.code, "SEARCH_TIMEOUT")
            with self.assertRaises(ApiError) as busy:
                await runner.run(lambda: "not submitted")
            self.assertEqual(busy.exception.code, "SEARCH_BUSY")
            release.set()
            await asyncio.to_thread(finished.wait, 1)
            for _ in range(20):
                if runner.active == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(await runner.run(lambda: "available"), "available")
        finally:
            release.set()
            await runner.close()

    async def test_exception_frees_slot_and_closed_runner_rejects_requests(self):
        runner = SearchRunner(1, 1)
        def fail():
            raise ValueError("test")
        with self.assertRaises(ValueError):
            await runner.run(fail)
        self.assertEqual(await runner.run(lambda: "ok"), "ok")
        await runner.close()
        with self.assertRaises(ApiError):
            await runner.run(lambda: "not submitted")


class SettingsTests(unittest.TestCase):
    def test_invalid_origins_and_unbounded_settings_are_rejected(self):
        for origin in ("*", "https://example.test/path", "https://user@example.test", "file://example.test"):
            with self.assertRaises(ValueError):
                Settings(cors_origins=(origin,))
        for settings in ({"search_workers": 0}, {"search_timeout": 0}, {"refresh_interval": 0}, {"cursor_secret": b"short"}):
            with self.assertRaises(ValueError):
                Settings(**settings)
