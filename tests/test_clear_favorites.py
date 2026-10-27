"""Полная очистка только своего списка после одноразового подтверждения."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from config import ADMIN_ID
from handlers import favorites
from keyboards.main_menu import (CLEAR_FAVORITES, FAVORITES, FAVORITE_NOTIFICATIONS, SHARE_COLLECTION,
                                 favorites_menu_for, main_menu_for)
from services.favorite_notification_store import FavoriteNotificationStore
from services.favorite_notifications import FavoriteNotifier, observations
from services.favorites import FavoritesStore
from services.shared_collections import SharedCollectionStore
import test_product_features as product_features


class ClearFavoritesStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = FavoritesStore(Path(temporary.name) / "favorites.db")
        for owner in (1, 2):
            self.store.add(owner, "125")
            self.store.add(owner, "missing")

    def test_bulk_clear_is_durable_isolated_and_preserves_shared_collections(self):
        notifications = FavoriteNotificationStore(self.store)
        before = {"125": {"product_id": "125", "name": "Product", "price": "100.00", "in_stock": 0}}
        after = {"125": {**before["125"], "price": "90.00"}}
        for owner in (1, 2):
            notifications.set_enabled(owner, True, before)
        notifications.sync(after)
        shared = SharedCollectionStore(self.store)
        draft = shared.begin(1)
        shared.select(1, draft["token"])
        collection = shared.publish(1, draft["token"])

        self.store.clear(1)
        self.store.clear(1)
        self.assertEqual(FavoritesStore(self.store.path).identifiers(1), [])
        self.assertEqual(self.store.identifiers(2), ["missing", "125"])
        self.assertTrue(notifications.enabled(1))
        self.assertEqual(shared.public(collection["token"])["identifiers"], ["missing", "125"])
        with self.store.connect() as db:
            for table in ("favorite_notification_watch", "favorite_notifications"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id=1").fetchone()[0], 0)
                self.assertGreater(db.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id=2").fetchone()[0], 0)

    def test_database_failure_rolls_back_entire_clear(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO favorite_notification_watch VALUES (1, '125', '100.00', 0)")
            db.execute("""CREATE TRIGGER fail_clear BEFORE DELETE ON favorite_notification_watch
                BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        with self.assertRaises(sqlite3.Error):
            self.store.clear(1)
        self.assertEqual(self.store.identifiers(1), ["missing", "125"])
        self.assertEqual(self.store.identifiers(2), ["missing", "125"])


class ClearFavoritesRoutingTests(unittest.IsolatedAsyncioTestCase):
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        favorites._clear_confirmations.clear()
        self.addCleanup(favorites._clear_confirmations.clear)

    async def confirmation(self):
        await self.send(CLEAR_FAVORITES)
        self.assertEqual(self.messages[-1].text, "Вы уверены?")
        self.assertEqual([button.text for button in self.buttons()], ["Да", "Нет"])
        return self.messages[-1], self.buttons()[0].callback_data, self.buttons()[1].callback_data

    async def test_no_preserves_list_and_yes_clears_all_without_catalog(self):
        for index in range(47):
            self.store.add(1, f"missing-{index}")
        self.store.add(2, "125")
        prompt, yes, no = await self.confirmation()
        self.assertEqual(len(self.store.identifiers(1)), 47)
        await self.press(no, message=prompt)
        self.assertEqual(len(self.store.identifiers(1)), 47)
        keyboard = self.calls[-1].reply_markup
        self.assertIn(CLEAR_FAVORITES, [button.text for row in keyboard.keyboard for button in row])
        await self.press(yes, message=prompt)
        self.assertEqual(len(self.store.identifiers(1)), 47)

        prompt, yes, _ = await self.confirmation()
        with patch.object(favorites, "get_catalog", return_value=None):
            await self.press(yes, message=prompt)
        self.assertEqual(self.messages[-1].text, "Избранное очищено.")
        keyboard = self.calls[-1].reply_markup
        self.assertNotIn(CLEAR_FAVORITES, [button.text for row in keyboard.keyboard for button in row])
        self.assertEqual(FavoritesStore(self.store.path).identifiers(1), [])
        self.assertEqual(self.store.identifiers(2), ["125"])
        self.store.add(1, "125")
        await self.press(yes, message=prompt)
        self.assertTrue(self.store.contains(1, "125"))

    async def test_menu_preserves_all_existing_buttons_and_handles_empty_list(self):
        for owner in (1, ADMIN_ID):
            menu = favorites_menu_for(owner)
            texts = {button.text for row in menu.keyboard for button in row}
            self.assertNotIn(CLEAR_FAVORITES, texts)
            self.assertIn("🏠 Главное меню", texts)
            self.assertTrue({button.text for row in main_menu_for(owner).keyboard for button in row} <= texts)
            favorites_row = next(row for row in menu.keyboard if any(button.text == FAVORITES for button in row))
            self.assertEqual([button.text for button in favorites_row],
                             [FAVORITES, FAVORITE_NOTIFICATIONS])
            self.assertEqual(sum(button.text == SHARE_COLLECTION for row in menu.keyboard for button in row), 1)
            await self.send("/favorites", user=owner)
            sent_menu = [call for call in self.calls if call.__api_method__ == "sendMessage"][-1].reply_markup
            self.assertNotIn(CLEAR_FAVORITES, [button.text for row in sent_menu.keyboard for button in row])
            self.store.add(owner, "125")
            await self.send("/favorites", user=owner)
            sent_menu = next(call.reply_markup for call in reversed(self.calls)
                             if call.__api_method__ == "sendMessage" and getattr(call.reply_markup, "keyboard", None))
            self.assertIn(CLEAR_FAVORITES, [button.text for row in sent_menu.keyboard for button in row])
            await self.press("fav:remove:125", user=owner, message=self.messages[-1])
            sent_menu = self.calls[-1].reply_markup
            self.assertNotIn(CLEAR_FAVORITES, [button.text for row in sent_menu.keyboard for button in row])
        await self.send(CLEAR_FAVORITES)
        self.assertEqual(self.messages[-1].text, "Избранное уже пусто.")
        self.assertEqual(favorites._clear_confirmations, {})

    async def test_private_access_owner_token_and_expiry_are_checked(self):
        self.store.add(1, "125")
        await self.send(CLEAR_FAVORITES, chat_type="group")
        self.assertEqual(favorites._clear_confirmations, {})
        prompt, yes, _ = await self.confirmation()
        for kwargs in ({"user": 2, "message": prompt}, {"chat_type": "group"}, {"chat_id": 2}):
            await self.press(yes, **kwargs)
        for forged in ("fav:clear:yes:forged", "fav:clear:yes", "fav:clear:other:token"):
            await self.press(forged)
        self.assertTrue(self.store.contains(1, "125"))
        token, expires = favorites._clear_confirmations[1]
        with patch.object(favorites.time, "monotonic", return_value=expires + 1):
            await self.press(yes, message=prompt)
        self.assertTrue(self.store.contains(1, "125"))
        self.assertEqual(favorites._clear_confirmations[1][0], token)

    async def test_new_confirmation_invalidates_previous_prompt(self):
        self.store.add(1, "125")
        old_prompt, old_yes, old_no = await self.confirmation()
        prompt, yes, _ = await self.confirmation()
        await self.press(old_yes, message=old_prompt)
        await self.press(old_no, message=old_prompt)
        self.assertTrue(self.store.contains(1, "125"))
        await self.press(yes, message=prompt)
        self.assertEqual(self.store.identifiers(1), [])

    async def test_database_failure_does_not_report_success_or_remove_items(self):
        self.store.add(1, "125")
        prompt, yes, _ = await self.confirmation()
        with (patch.object(self.store, "clear", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.favorites", level="ERROR")):
            await self.press(yes, message=prompt)
        self.assertIn("временно недоступно", self.messages[-1].text)
        self.assertTrue(self.store.contains(1, "125"))

    async def test_clear_cancels_notification_queue_without_disabling_subscription(self):
        notifier = FavoriteNotifier(self.store, lambda: self.products)
        self.dp["favorite_notifier"] = notifier
        self.store.add(1, "125")
        await notifier.set_subscription(1, True)
        self.products.loc[0, "Цена"] = 30000
        notifier.store.sync(observations(self.products))
        prompt, yes, _ = await self.confirmation()
        await self.press(yes, message=prompt)
        self.assertEqual(self.store.identifiers(1), [])
        self.assertTrue(notifier.store.enabled(1))
        previous = len(self.messages)
        await notifier.tick(self.bot)
        self.assertEqual(len(self.messages), previous)


if __name__ == "__main__":
    unittest.main(buffer=True)
