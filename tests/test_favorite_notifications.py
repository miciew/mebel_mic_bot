"""Согласие клиента, долговечность очереди и доставка через офлайн Telegram."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from handlers import favorite_notifications
from keyboards.main_menu import FAVORITE_NOTIFICATIONS, favorites_menu_for
from services.favorite_notification_store import FavoriteNotificationStore
from services.favorite_notifications import FavoriteNotifier, fresh_catalog, observations
from services.favorites import FavoritesStore
import test_product_features as product_features


def products(price=100, stock="Нет", **changes):
    product = {"ID": "MIC00001", "Название": "Анна", "Цена": price, "Наличие": stock, "Показывать": "Да"}
    product.update(changes)
    return pd.DataFrame([product])


class NotificationStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "favorites.db"
        self.favorites = FavoritesStore(self.path)
        self.now = 1000
        self.store = FavoriteNotificationStore(self.favorites, clock=lambda: self.now)

    def test_existing_database_migration_preserves_favorites_and_requires_opt_in(self):
        old_path = self.path.with_name("old.db")
        with closing(sqlite3.connect(old_path)) as db, db:
            db.execute("""CREATE TABLE favorites (user_id INTEGER, product_key TEXT, product_id TEXT,
                added_at INTEGER, PRIMARY KEY(user_id, product_key))""")
            db.execute("INSERT INTO favorites VALUES (1, 'mic00001', 'MIC00001', 1)")
        restored = FavoritesStore(old_path)
        self.assertEqual(restored.identifiers(1), ["MIC00001"])
        self.assertFalse(FavoriteNotificationStore(restored).enabled(1))

    def test_subscription_and_baseline_survive_restart_and_users_are_isolated(self):
        for owner in (1, 2):
            self.favorites.add(owner, "MIC00001")
        self.store.set_enabled(1, True, observations(products()))
        reopened = FavoriteNotificationStore(FavoritesStore(self.path), clock=lambda: self.now)
        self.assertTrue(reopened.enabled(1))
        self.assertFalse(reopened.enabled(2))
        reopened.sync(observations(products(90, "Да")))
        events = reopened.claim()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["user_id"], 1)
        self.assertEqual((events[0]["old_price"], events[0]["new_price"], events[0]["restocked"]),
                         ("100.00", "90.00", 1))
        self.assertEqual(self.store.claim(), [])

    def test_pending_changes_are_combined_and_outdated_changes_cancelled(self):
        self.favorites.add(1, "MIC00001")
        self.store.set_enabled(1, True, observations(products()))
        self.store.sync(observations(products(90, "Да")))
        self.store.sync(observations(products(80, "Да")))
        events = self.store.claim()
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["old_price"], events[0]["new_price"]), ("100.00", "80.00"))
        self.store.retry(events, 1)
        self.store.sync(observations(products(110, "Нет")))
        self.now += 100
        self.assertEqual(self.store.claim(), [])

    def test_disable_and_removal_cancel_queue_without_losing_other_favorites(self):
        self.favorites.add(1, "MIC00001")
        self.favorites.add(1, "other")
        self.store.set_enabled(1, True, observations(products()))
        self.store.sync(observations(products(90)))
        self.store.set_enabled(1, False)
        self.assertEqual(self.store.claim(), [])
        self.assertEqual(len(self.favorites.identifiers(1)), 2)
        self.store.set_enabled(1, True, observations(products(90)))
        self.store.sync(observations(products(80)))
        self.favorites.remove(1, "mic00001")
        self.assertEqual(self.store.claim(), [])
        self.favorites.add(1, "MIC00001")
        self.store.sync(observations(products(80)))
        self.assertEqual(self.store.claim(), [])

    def test_unknown_missing_hidden_and_duplicate_products_do_not_produce_events(self):
        self.favorites.add(1, "MIC00001")
        self.store.set_enabled(1, True, observations(products()))
        duplicate = pd.concat([products(90, "Да"), products(80, "Да", ID="mic00001")])
        for catalog in (None, pd.DataFrame(), products(90, "Да", Показывать="Нет"), duplicate):
            self.store.sync(observations(catalog))
            self.assertEqual(self.store.claim(), [])
        self.store.sync(observations(products(90, "Да")))
        self.assertEqual(self.store.claim(), [])

    def test_no_alert_from_unknown_price_stock_or_zero_price(self):
        self.favorites.add(1, "MIC00001")
        self.store.set_enabled(1, True, observations(products(float("nan"), "")))
        self.store.sync(observations(products(90, "Да")))
        self.assertEqual(self.store.claim(), [])
        self.store.sync(observations(products(0, "Да")))
        self.store.sync(observations(products(80, "Да")))
        self.assertEqual(self.store.claim(), [])

    def test_queue_and_baseline_are_committed_together(self):
        self.favorites.add(1, "MIC00001")
        self.store.set_enabled(1, True, observations(products()))
        with patch.object(self.store, "_watch", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.sync(observations(products(90)))
        self.assertEqual(self.store.claim(), [])
        self.store.sync(observations(products(90)))
        self.assertEqual(len(self.store.claim()), 1)

    def test_only_successful_network_catalog_is_used(self):
        from services import catalog
        from services.diagnostics import bot_diagnostics
        frame = products()
        info = {"catalog_source": "network", "last_success": object(), "last_result": True, "refreshing": 0}
        with (patch.object(catalog, "CATALOG_CACHE", frame),
              patch.object(bot_diagnostics, "snapshot", return_value=info)):
            self.assertIs(fresh_catalog(), frame)
            for changes in ({"catalog_source": "snapshot"}, {"last_success": None},
                            {"last_result": False}, {"refreshing": 1}):
                with patch.object(bot_diagnostics, "snapshot", return_value={**info, **changes}):
                    self.assertIsNone(fresh_catalog())


class NotificationWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "favorites.db"
        self.favorites = FavoritesStore(self.path)
        self.now = 1000
        self.store = FavoriteNotificationStore(self.favorites, clock=lambda: self.now)
        self.frame = products()
        self.notifier = FavoriteNotifier(self.favorites, lambda: self.frame, self.store)
        self.bot = SimpleNamespace(send_message=AsyncMock())
        self.favorites.add(1, "MIC00001")

    async def test_opt_in_first_baseline_changes_and_repeat_scans(self):
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()
        await self.notifier.set_subscription(1, True)
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()
        self.frame = products(90, "Да")
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        text = self.bot.send_message.call_args.args[1]
        self.assertIn("100 ₽ → 90 ₽", text)
        self.assertIn("появился в наличии", text)
        self.now += 100
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_price_increase_and_stock_disappearance_are_silent(self):
        self.frame = products(100, "Да")
        await self.notifier.set_subscription(1, True)
        self.frame = products(110, "Нет")
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()

    async def test_add_and_duplicate_add_do_not_reset_existing_observation(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        await self.notifier.add_favorite(1, "MIC00001")
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now += 100
        self.frame = products(80, ID="new")
        await self.notifier.add_favorite(1, "new")
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_start_without_fresh_data_waits_for_baseline(self):
        self.frame = None
        await self.notifier.set_subscription(1, True)
        await self.notifier.tick(self.bot)
        self.frame = products(90, "Да")
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()
        self.frame = products(80, "Да")
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_pending_queue_survives_restart_and_delivered_message_is_not_repeated(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.store.sync(observations(self.frame))
        reopened = FavoritesStore(self.path)
        notifier = FavoriteNotifier(reopened, lambda: self.frame,
                                    FavoriteNotificationStore(reopened, clock=lambda: self.now))
        await notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now += 100
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_claimed_before_crash_is_not_resent(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.store.sync(observations(self.frame))
        self.assertEqual(len(self.store.claim()), 1)
        self.now += 100
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()

    async def test_timeout_does_not_repeat_potentially_delivered_message(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.bot.send_message.side_effect = TimeoutError("response lost")
        with self.assertLogs("services.favorite_notifications", level="WARNING"):
            await self.notifier.tick(self.bot)
        self.bot.send_message.side_effect = None
        self.now += 100
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_rate_limit_retries_after_delay_and_rechecks_current_data(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.bot.send_message.side_effect = TelegramRetryAfter(
            method=SendMessage(chat_id=1, text="test"), message="slow down", retry_after=120)
        await self.notifier.tick(self.bot)
        self.bot.send_message.side_effect = None
        self.now += 60
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now += 62
        self.frame = products(80)
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn("100 ₽ → 80 ₽", self.bot.send_message.call_args.args[1])

    async def test_blocked_bot_disables_subscription_and_preserves_favorites(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.bot.send_message.side_effect = TelegramForbiddenError(
            method=SendMessage(chat_id=1, text="test"), message="blocked")
        await self.notifier.tick(self.bot)
        self.assertFalse(self.store.enabled(1))
        self.assertEqual(self.favorites.identifiers(1), ["MIC00001"])

    async def test_unsubscribe_cancels_pending_and_waits_for_inflight_send(self):
        await self.notifier.set_subscription(1, True)
        started, release = asyncio.Event(), asyncio.Event()
        async def send(*args, **kwargs):
            started.set()
            await release.wait()
        self.bot.send_message.side_effect = send
        self.frame = products(90)
        task = asyncio.create_task(self.notifier.tick(self.bot))
        await asyncio.wait_for(started.wait(), 2)
        off = asyncio.create_task(self.notifier.set_subscription(1, False))
        await asyncio.sleep(0)
        self.assertFalse(off.done())
        release.set()
        await task
        await off
        self.now += 100
        self.frame = products(80)
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_batching_limits_message_size_and_user_frequency(self):
        self.frame = pd.concat([products(100, ID=f"MIC{index:05}") for index in range(6)])
        self.favorites.remove(1, "MIC00001")
        for identifier in self.frame["ID"]:
            self.favorites.add(1, identifier)
        await self.notifier.set_subscription(1, True)
        self.frame.loc[:, "Цена"] = 90
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertEqual(self.bot.send_message.call_args.args[1].count("Цена снизилась"), 5)
        self.assertLess(len(self.bot.send_message.call_args.args[1]), 4096)
        self.now += 30
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.now += 31
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_changed_hidden_product_is_cancelled_before_send(self):
        await self.notifier.set_subscription(1, True)
        self.frame = products(90)
        self.store.sync(observations(self.frame))
        self.frame = products(90, Показывать="Нет")
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()

    async def test_final_recheck_does_not_send_stale_price(self):
        await self.notifier.set_subscription(1, True)
        frames = iter([products(90), products(110)])
        self.notifier.catalog_provider = lambda: next(frames)
        await self.notifier.tick(self.bot)
        self.bot.send_message.assert_not_awaited()

    async def test_cancelled_send_is_not_resent_after_restart(self):
        await self.notifier.set_subscription(1, True)
        started = asyncio.Event()
        async def pending(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        self.bot.send_message.side_effect = pending
        self.frame = products(90)
        task = asyncio.create_task(self.notifier.tick(self.bot))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.bot.send_message.side_effect = None
        self.now += 100
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_no_fresh_snapshot_does_not_advance_queue_or_baseline(self):
        await self.notifier.set_subscription(1, True)
        self.frame = None
        await self.notifier.tick(self.bot)
        self.frame = products(90)
        await self.notifier.tick(self.bot)
        self.assertEqual(self.bot.send_message.await_count, 1)


class NotificationRoutingTests(unittest.IsolatedAsyncioTestCase):
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.notifier = FavoriteNotifier(self.store, lambda: self.products)
        self.dp["favorite_notifier"] = self.notifier
        self.dp.include_router(favorite_notifications.router)
        self.dp.sub_routers.remove(favorite_notifications.router)
        self.dp.sub_routers.insert(0, favorite_notifications.router)
        self.routers = (favorite_notifications.router, *self.routers)

    async def test_viewing_settings_and_adding_favorite_do_not_enable_subscription(self):
        await self.send("/favorite_notifications")
        self.assertIn("Подписка выключена", self.messages[-1].text)
        await self.press("fav:add:125")
        self.assertFalse(self.notifier.store.enabled(1))
        await self.send(FAVORITE_NOTIFICATIONS)
        self.assertIn("Включить", self.buttons()[0].text)
        self.assertIn(FAVORITE_NOTIFICATIONS, [button.text for row in favorites_menu_for(1).keyboard for button in row])

    async def test_explicit_enable_repeat_enable_restart_and_unsubscribe(self):
        await self.press("fav:add:125")
        await self.press("fn:on")
        self.assertTrue(self.notifier.store.enabled(1))
        self.assertFalse(self.notifier.store.enabled(2))
        await self.press("fn:on")
        await self.send("/start")
        reopened = FavoriteNotificationStore(FavoritesStore(self.store.path))
        self.assertTrue(reopened.enabled(1))
        await self.press("fn:off")
        self.assertFalse(reopened.enabled(1))
        self.assertEqual(self.store.identifiers(1), ["125"])

    async def test_group_and_forged_callback_owner_are_rejected(self):
        await self.send("/favorite_notifications", chat_type="group")
        for data in ("fn:on", "fn:off", "fn:settings"):
            for kwargs in ({"chat_type": "group"}, {"chat_id": 9999}):
                await self.press(data, **kwargs)
        self.assertFalse(self.notifier.store.enabled(1))

    async def test_database_failure_does_not_report_success_or_enable_subscription(self):
        with (patch.object(self.notifier.store, "set_enabled", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.favorite_notifications", level="ERROR")):
            await self.press("fn:on")
        self.assertIn("временно недоступны", self.messages[-1].text)
        self.assertFalse(self.notifier.store.enabled(1))

    async def test_notification_links_open_favorite_without_search_session(self):
        await self.press("fav:add:125")
        await self.press("fn:on")
        self.products.loc[0, "Цена"] = 30000
        await self.notifier.tick(self.bot)
        self.assertIn("40 000 ₽ → 30 000 ₽", self.messages[-1].text)
        self.assertIn("\nДиван Милан\n", self.messages[-1].text)
        button = self.buttons()[0]
        self.assertEqual(button.text, "ℹ️ Диван Милан")
        await self.press(button.callback_data)
        self.assertIn("Милан", self.messages[-1].text)
        await self.press("fn:off")
        self.assertFalse(self.notifier.store.enabled(1))


if __name__ == "__main__":
    unittest.main()
