"""Постоянные ссылки, приватность, выбор товаров и настоящие маршруты aiogram без сети."""
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from config import ADMIN_ID
from handlers import shared_collections
from keyboards.main_menu import MY_COLLECTIONS, SHARE_COLLECTION, favorites_menu_for
from services import catalog, conversation
from services.favorites import FavoritesStore
from services.shared_collections import DEFAULT_TITLE, SharedCollectionStore
import test_product_features as product_features


class SharedCollectionStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "favorites.db"
        self.favorites = FavoritesStore(self.path)
        self.store = SharedCollectionStore(self.favorites)
        for identifier in ("MIC00001", "MIC00002", "MIC00003"):
            self.favorites.add(1, identifier)
        self.favorites.add(2, "PRIVATE")

    def create(self, owner=1):
        draft = self.store.begin(owner)
        self.store.select(owner, draft["token"])
        return self.store.publish(owner, draft["token"])

    def test_selection_is_frozen_and_exposes_no_owner_or_unselected_favorites(self):
        draft = self.store.begin(1)
        self.store.select(1, draft["token"], 1, True)
        item = self.store.publish(1, draft["token"])
        self.favorites.remove(1, "MIC00002")
        self.favorites.add(1, "LATER")
        public = self.store.public(item["token"])
        self.assertEqual(public["identifiers"], ["MIC00002"])
        self.assertEqual(set(public), {"token", "title", "identifiers"})

    def test_random_url_safe_link_survives_restart_and_rename(self):
        item = self.create()
        self.assertRegex(item["token"], r"^[A-Za-z0-9_-]{24}$")
        reopened = SharedCollectionStore(FavoritesStore(self.path))
        reopened.register_prompt(1, 10, "rename", item["token"])
        reopened.apply_title(1, 10, " Мебель   для спальни ")
        self.assertEqual(self.store.public(item["token"])["title"], "Мебель для спальни")
        self.assertEqual(len(reopened.public(item["token"])["identifiers"]), 3)

    def test_publish_is_idempotent_and_cannot_reactivate_revoked_link(self):
        draft = self.store.begin(1)
        self.store.select(1, draft["token"])
        first = self.store.publish(1, draft["token"])
        self.assertEqual(self.store.publish(1, draft["token"]), first)
        self.assertEqual(self.store.list_owned(1)[1], 1)
        self.store.revoke(1, first["token"])
        self.assertTrue(self.store.publish(1, draft["token"])["revoked"])
        with self.assertRaises(ValueError):
            self.store.public(first["token"])

    def test_another_user_cannot_modify_draft_rename_revoke_or_manage_collection(self):
        draft = self.store.begin(1)
        for action in (lambda: self.store.select(2, draft["token"]), lambda: self.store.publish(2, draft["token"]),
                       lambda: self.store.register_prompt(2, 11, "draft", draft["token"])):
            with self.assertRaises(ValueError):
                action()
        self.store.select(1, draft["token"])
        item = self.store.publish(1, draft["token"])
        for action in (lambda: self.store.owned(2, item["token"]), lambda: self.store.revoke(2, item["token"]),
                       lambda: self.store.register_prompt(2, 12, "rename", item["token"])):
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(len(self.store.public(item["token"])["identifiers"]), 3)
        self.assertEqual(self.store.list_owned(2)[1], 0)

    def test_only_owner_can_enable_same_link_and_status_survives_restart(self):
        item = self.create()
        original = self.store.public(item["token"])
        self.store.revoke(1, item["token"])
        for owner, token in ((2, item["token"]), (1, "missing")):
            with self.assertRaises(ValueError):
                self.store.enable(owner, token)
        with self.assertRaises(ValueError):
            self.store.public(item["token"])
        self.favorites.clear(1)
        self.store.enable(1, item["token"])
        self.store.enable(1, item["token"])
        reopened = SharedCollectionStore(FavoritesStore(self.path))
        self.assertEqual(reopened.public(item["token"]), original)
        self.assertFalse(reopened.owned(1, item["token"])["revoked"])
        self.assertEqual(reopened.list_owned(1)[1], 1)

    def test_empty_selection_missing_favorite_and_forged_index_are_rejected(self):
        draft = self.store.begin(1)
        with self.assertRaises(ValueError):
            self.store.publish(1, draft["token"])
        for index in (-1, 100):
            with self.assertRaises(ValueError):
                self.store.select(1, draft["token"], index)
        self.store.select(1, draft["token"], 0)
        self.favorites.remove(1, draft["identifiers"][0])
        with self.assertRaises(ValueError):
            self.store.publish(1, draft["token"])

    def test_delete_is_durable_and_keeps_favorites_other_collections_and_owner_isolation(self):
        other = self.create()
        foreign = self.create(2)
        draft = self.store.begin(1)
        self.store.select(1, draft["token"])
        item = self.store.publish(1, draft["token"])
        self.store.register_prompt(1, 10, "rename", item["token"])
        before = self.favorites.identifiers(1)
        with self.assertRaises(ValueError):
            self.store.delete(2, item["token"])
        self.assertFalse(self.store.owned(1, item["token"])["revoked"])
        self.store.delete(1, item["token"])
        reopened = SharedCollectionStore(FavoritesStore(self.path))
        for action in (lambda: reopened.public(item["token"]), lambda: reopened.enable(1, item["token"]),
                       lambda: reopened.publish(1, draft["token"])):
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(self.favorites.identifiers(1), before)
        self.assertEqual(reopened.list_owned(1)[0][0]["token"], other["token"])
        self.assertEqual(len(reopened.public(foreign["token"])["identifiers"]), 1)
        self.assertFalse(reopened.prompt(1, 10)["active"])
        with reopened.favorites.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shared_collection_items WHERE token=?",
                                        (item["token"],)).fetchone()[0], 0)

    def test_delete_preserves_unfinished_draft_for_new_collection(self):
        item = self.create()
        self.store.revoke(1, item["token"])
        draft = self.store.begin(1)
        self.store.select(1, draft["token"], 0)
        self.store.delete(1, item["token"])
        new_item = self.store.publish(1, draft["token"])
        self.assertNotEqual(new_item["token"], item["token"])
        self.assertEqual(len(self.store.public(new_item["token"])["identifiers"]), 1)

    def test_failed_delete_rolls_back_items_draft_and_rename_prompt(self):
        draft = self.store.begin(1)
        self.store.select(1, draft["token"])
        item = self.store.publish(1, draft["token"])
        original = self.store.public(item["token"])
        self.store.register_prompt(1, 10, "rename", item["token"])
        with self.favorites.connect() as db:
            db.execute("""CREATE TRIGGER fail_delete BEFORE DELETE ON shared_collections
                BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        with self.assertRaises(sqlite3.Error):
            self.store.delete(1, item["token"])
        self.assertEqual(self.store.public(item["token"]), original)
        self.assertEqual(self.store.publish(1, draft["token"]), item)
        self.assertTrue(self.store.prompt(1, 10)["active"])

    def test_repeat_selection_and_select_all_are_idempotent(self):
        draft = self.store.begin(1)
        for _ in range(2):
            self.store.select(1, draft["token"], 0, True)
        self.assertEqual(len(self.store.draft(1, draft["token"])["selected"]), 1)
        self.store.select(1, draft["token"], None, True)
        self.assertEqual(len(self.store.draft(1, draft["token"])["selected"]), 3)
        self.store.select(1, draft["token"], None, False)
        self.assertEqual(self.store.draft(1, draft["token"])["selected"], [])

    def test_superseded_prompt_and_cancel_cannot_change_title(self):
        draft = self.store.begin(1)
        self.store.register_prompt(1, 10, "draft", draft["token"])
        self.store.register_prompt(1, 11, "draft", draft["token"])
        with self.assertRaises(ValueError):
            self.store.apply_title(1, 10, "Старое название")
        self.assertIsNone(self.store.prompt(2, 11))
        self.store.cancel(1)
        with self.assertRaises(ValueError):
            self.store.apply_title(1, 11, "Отменённое название")

    def test_title_validation_and_sql_characters_are_literal(self):
        draft = self.store.begin(1)
        self.store.register_prompt(1, 10, "draft", draft["token"])
        for text in (None, " ", "x" * 81):
            with self.assertRaises(ValueError):
                self.store.apply_title(1, 10, text)
        name = "x'); DROP TABLE shared_collections; --"
        self.store.apply_title(1, 10, name)
        self.store.select(1, draft["token"])
        self.assertEqual(self.store.publish(1, draft["token"])["title"], name)
        with self.assertRaises(ValueError):
            self.store.public("' OR 1=1 --")

    def test_transaction_failure_does_not_publish_partial_collection(self):
        first = self.create()
        draft = self.store.begin(1)
        self.store.select(1, draft["token"])
        with patch("services.shared_collections.secrets.token_urlsafe", return_value=first["token"]):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.publish(1, draft["token"])
        self.assertIsNone(self.store.draft(1, draft["token"])["completed_token"])
        self.assertEqual(self.store.list_owned(1)[1], 1)
        self.store.publish(1, draft["token"])
        self.assertEqual(self.store.list_owned(1)[1], 2)

    def test_owned_pagination_and_new_draft_keep_existing_links(self):
        tokens = [self.create()["token"] for _ in range(10)]
        page, total, index = self.store.list_owned(1, 1)
        self.assertEqual((total, index, len(page)), (10, 1, 2))
        self.assertEqual({item["token"] for item in page}, set(tokens[:2]))
        self.assertEqual(self.store.list_owned(2)[1], 0)
        self.store.begin(1)
        for token in tokens:
            self.assertEqual(len(self.store.public(token)["identifiers"]), 3)


class SharedCollectionRoutingTests(unittest.IsolatedAsyncioTestCase):
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        shared_collections._delete_requests.clear()
        self.addCleanup(shared_collections._delete_requests.clear)
        self.shared = SharedCollectionStore(self.store)
        self.dp["shared_collections"] = self.shared
        self.dp.include_router(shared_collections.router)
        self.dp.sub_routers.remove(shared_collections.router)
        self.dp.sub_routers.insert(0, shared_collections.router)
        self.routers = (shared_collections.router, *self.routers)
        self.store.add(1, "125")
        self.store.add(1, "MIC00002")

    async def tap(self, prefix, user=1):
        buttons = [button for button in self.buttons() if button.text.startswith(prefix)]
        self.assertEqual(len(buttons), 1, prefix)
        await self.press(buttons[0].callback_data, user=user)

    def create(self, owner=1):
        draft = self.shared.begin(owner)
        self.shared.select(owner, draft["token"])
        return self.shared.publish(owner, draft["token"])

    async def test_create_name_link_share_button_and_deep_link_open(self):
        await self.send(SHARE_COLLECTION)
        await self.tap("Выбрать все")
        await self.tap("✏️ Задать название")
        prompt = self.messages[-1]
        await self.send("Моя спальня", reply_to_message=prompt)
        await self.tap("🔗 Создать ссылку")
        text = self.messages[-1].text
        self.assertIn("Моя спальня", text)
        token = re.search(r"start=set_([A-Za-z0-9_-]{24})", text)[1]
        self.assertTrue(any(button.url and button.url.startswith("https://t.me/share/url?") for button in self.buttons()))
        await self.send(f"/start set_{token}", user=2)
        self.assertIn("Анна", self.messages[-1].text)
        self.assertEqual(self.store.identifiers(2), [])
        await self.tap("➡️ Следующий", user=2)
        self.assertIn("Милан", self.messages[-1].text)
        await self.tap("ℹ️ Подробнее", user=2)
        self.assertIn("Милан", self.messages[-1].text)
        await self.tap("🤍 В избранное", user=2)
        self.assertEqual(self.store.identifiers(2), ["125"])

    async def test_current_price_order_and_unavailable_products(self):
        item = self.create()
        self.products.loc[1, "Цена"] = 47000
        catalog.CATALOG_CACHE = self.products.iloc[::-1].reset_index(drop=True)
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertIn("47 000", self.messages[-1].text)
        self.assertIn("Анна", self.messages[-1].text)
        catalog.CATALOG_CACHE.loc[catalog.CATALOG_CACHE["ID"] == "MIC00002", "Показывать"] = "Нет"
        await self.press(f"sh:detail:{item['token']}:0", user=2)
        self.assertIn("сейчас недоступен", self.messages[-1].text)
        self.assertNotIn("Анна", self.messages[-1].text)
        await self.press(f"sh:view:{item['token']}:1", user=2)
        self.assertIn("Милан", self.messages[-1].text)

    async def test_revoked_link_blocks_old_buttons_and_new_start(self):
        item = self.create()
        await self.send(f"/start set_{item['token']}", user=2)
        detail = next(button.callback_data for button in self.buttons() if button.text.startswith("ℹ️"))
        await self.press(f"sh:revoke:{item['token']}")
        for action in (lambda: self.press(detail, user=2), lambda: self.send(f"/start set_{item['token']}", user=2)):
            await action()
            self.assertIn("Подборка недоступна", self.messages[-1].text)
        self.assertTrue(self.shared.owned(1, item["token"])["revoked"])

    async def test_only_owner_can_manage_rename_or_revoke(self):
        item = self.create()
        for data in (f"sh:manage:{item['token']}", f"sh:revoke:{item['token']}", f"sh:title:rename:{item['token']}"):
            await self.press(data, user=2)
            self.assertIn("не найдена в вашем списке", self.messages[-1].text)
        self.assertFalse(self.shared.owned(1, item["token"])["revoked"])

    async def test_enable_restores_original_link_and_old_view_buttons_for_recipients(self):
        item = self.create()
        await self.send(f"/start set_{item['token']}", user=2)
        detail = next(button.callback_data for button in self.buttons() if button.text.startswith("ℹ️"))
        await self.press(f"sh:revoke:{item['token']}")
        self.assertIn("✅ Включить ссылку", [button.text for button in self.buttons()])
        self.assertFalse(any(button.url for button in self.buttons()))
        await self.press(f"sh:enable:{item['token']}", user=2)
        self.assertIn("не найдена в вашем списке", self.messages[-1].text)
        self.assertTrue(self.shared.owned(1, item["token"])["revoked"])
        await self.press(f"sh:manage:{item['token']}")
        await self.tap("✅ Включить ссылку")
        self.assertIn(f"start=set_{item['token']}", self.messages[-1].text)
        self.assertIn("⛔ Отключить ссылку", [button.text for button in self.buttons()])
        self.assertNotIn("✅ Включить ссылку", [button.text for button in self.buttons()])
        await self.press(detail, user=2)
        self.assertIn("Анна", self.messages[-1].text)
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertIn("Анна", self.messages[-1].text)
        await self.press(f"sh:revoke:{item['token']}")
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertIn("Подборка недоступна", self.messages[-1].text)

    async def test_enable_database_failure_keeps_link_revoked(self):
        item = self.create()
        self.shared.revoke(1, item["token"])
        with (patch.object(self.shared, "enable", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.shared_collections", level="ERROR")):
            await self.press(f"sh:enable:{item['token']}")
        self.assertIn("временно недоступны", self.messages[-1].text)
        with self.assertRaises(ValueError):
            self.shared.public(item["token"])

    async def test_rename_changes_title_but_keeps_the_same_link(self):
        item = self.create()
        await self.send(MY_COLLECTIONS)
        await self.tap("🔗 " + DEFAULT_TITLE)
        await self.tap("✏️ Переименовать")
        await self.send("Новый вариант", reply_to_message=self.messages[-1])
        self.assertIn(f"start=set_{item['token']}", self.messages[-1].text)
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertIn("Новый вариант", self.messages[-2].text)

    async def test_delete_confirmation_cancel_then_delete_revoked_collection(self):
        item = self.create()
        await self.send(f"/start set_{item['token']}", user=2)
        detail = next(button.callback_data for button in self.buttons() if button.text.startswith("ℹ️"))
        await self.press(f"sh:manage:{item['token']}")
        await self.tap("🗑 Удалить подборку")
        prompt = self.messages[-1]
        self.assertIn("Вы уверены?", prompt.text)
        self.assertEqual([button.text for button in self.buttons()], ["Да", "Нет"])
        self.assertEqual(self.shared.list_owned(1)[1], 1)
        yes, no = [button.callback_data for button in self.buttons()]
        await self.press(no, message=prompt)
        self.assertIn("🗑 Удалить подборку", [button.text for button in self.buttons()])
        await self.press(yes, message=prompt)
        self.assertEqual(self.shared.list_owned(1)[1], 1)

        await self.press(f"sh:revoke:{item['token']}")
        await self.tap("🗑 Удалить подборку")
        prompt = self.messages[-1]
        yes = self.buttons()[0].callback_data
        await self.press(yes, message=prompt)
        self.assertIn("пока нет созданных подборок", self.messages[-1].text)
        self.assertEqual(self.shared.list_owned(1)[1], 0)
        self.assertEqual(self.store.identifiers(1), ["MIC00002", "125"])
        for action in (lambda: self.press(detail, user=2),
                       lambda: self.send(f"/start set_{item['token']}", user=2)):
            await action()
            self.assertIn("Подборка недоступна", self.messages[-1].text)
        await self.press(yes, message=prompt)
        self.assertIn("Подтверждение устарело", self.messages[-1].text)

    async def test_delete_requires_owner_private_chat_and_matching_current_confirmation(self):
        item = self.create()
        for action in ("delete", "delete_yes", "delete_no"):
            await self.press(f"sh:{action}:{item['token']}", user=2)
            self.assertEqual(self.shared.list_owned(1)[1], 1)
        await self.press(f"sh:delete_yes:{item['token']}")
        self.assertIn("Подтверждение устарело", self.messages[-1].text)
        await self.press(f"sh:delete:{item['token']}")
        old_prompt = self.messages[-1]
        await self.press(f"sh:delete:{item['token']}")
        prompt = self.messages[-1]
        yes = self.buttons()[0].callback_data
        for kwargs in ({"message": old_prompt}, {"message": prompt, "user": 2},
                       {"chat_type": "group"}, {"chat_id": 9999}):
            await self.press(yes, **kwargs)
        self.assertEqual(self.shared.list_owned(1)[1], 1)
        await self.press(yes, message=prompt)
        self.assertEqual(self.shared.list_owned(1)[1], 0)

    async def test_expired_confirmation_and_database_failure_do_not_delete(self):
        item = self.create()
        await self.press(f"sh:delete:{item['token']}")
        prompt = self.messages[-1]
        yes = self.buttons()[0].callback_data
        expires = shared_collections._delete_requests[1][2]
        with patch.object(shared_collections.time, "monotonic", return_value=expires + 1):
            await self.press(yes, message=prompt)
        self.assertIn("Подтверждение устарело", self.messages[-1].text)
        await self.press(f"sh:delete:{item['token']}")
        prompt = self.messages[-1]
        yes = self.buttons()[0].callback_data
        with (patch.object(self.shared, "delete", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.shared_collections", level="ERROR")):
            await self.press(yes, message=prompt)
        self.assertIn("временно недоступны", self.messages[-1].text)
        self.assertEqual(self.shared.list_owned(1)[1], 1)
        self.assertEqual(len(self.shared.public(item["token"])["identifiers"]), 2)

    async def test_selection_and_links_are_not_limited_by_search_limit(self):
        for index in range(45):
            self.store.add(1, f"missing-{index}")
        with patch("services.card_settings._search_limit", 1):
            await self.send("/share_selection")
            await self.tap("Выбрать все")
            await self.tap("🔗 Создать ссылку")
        item = self.shared.list_owned(1)[0][0]
        self.assertEqual(len(self.shared.public(item["token"])["identifiers"]), 47)
        await self.press(f"sh:view:{item['token']}:46", user=2)
        self.assertIn("Милан", self.messages[-1].text)

    async def test_empty_favorites_and_missing_catalog_do_not_lose_collection(self):
        await self.send(SHARE_COLLECTION, user=3)
        self.assertIn("Сначала добавьте", self.messages[-1].text)
        item = self.create()
        with patch.object(catalog, "CATALOG_CACHE", pd.DataFrame()):
            await self.send(f"/start set_{item['token']}", user=2)
            self.assertIn("сейчас недоступен", self.messages[-1].text)
        self.assertEqual(len(self.shared.public(item["token"])["identifiers"]), 2)

    async def test_private_chat_and_callback_owner_are_checked(self):
        item = self.create()
        await self.send(f"/start set_{item['token']}", user=2, chat_type="group")
        self.assertIn("в личном чате", self.messages[-1].text)
        for data in ("sh:new", f"sh:view:{item['token']}:0", f"sh:revoke:{item['token']}", f"sh:enable:{item['token']}"):
            for kwargs in ({"chat_type": "group"}, {"chat_id": 9999}):
                await self.press(data, **kwargs)
                self.assertTrue(self.calls[-1].show_alert)
        self.assertFalse(self.shared.owned(1, item["token"])["revoked"])

    async def test_public_view_never_uses_author_admin_rights(self):
        self.store.add(ADMIN_ID, "125")
        self.products.loc[0, "Опт цена"] = "SECRET_WHOLESALE"
        item = self.create(ADMIN_ID)
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertNotIn("SECRET_WHOLESALE", self.messages[-1].text)
        self.assertFalse(any((button.callback_data or "").startswith("adm:") for button in self.buttons()))

    async def test_reply_title_preserves_product_draft_and_search_state(self):
        self.store.add(ADMIN_ID, "125")
        await self.send("/add_product", user=ADMIN_ID)
        before = self.creator.store.get(ADMIN_ID)
        session = conversation.create_session(ADMIN_ID)
        session["query"] = {"category": "шкаф"}
        await self.send(SHARE_COLLECTION, user=ADMIN_ID)
        await self.tap("✏️ Задать название", user=ADMIN_ID)
        await self.send("Подборка администратора", user=ADMIN_ID, reply_to_message=self.messages[-1])
        self.assertEqual(self.creator.store.get(ADMIN_ID), before)
        self.assertEqual(session["query"], {"category": "шкаф"})

    async def test_invalid_and_stale_title_replies_are_safe(self):
        await self.send(SHARE_COLLECTION)
        await self.tap("✏️ Задать название")
        old_prompt = self.messages[-1]
        await self.send("x" * 81, reply_to_message=old_prompt)
        new_prompt = self.messages[-1]
        await self.send("Правильное название", reply_to_message=new_prompt)
        await self.send("Старое название", reply_to_message=old_prompt)
        self.assertIn("устарел", self.messages[-1].text)

    async def test_malformed_links_database_failures_and_long_ids(self):
        await self.send("/start set_invalid", user=2)
        self.assertIn("Подборка недоступна", self.messages[-1].text)
        with (patch.object(self.shared, "begin", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.shared_collections", level="ERROR")):
            await self.send(SHARE_COLLECTION)
        self.assertIn("временно недоступны", self.messages[-1].text)
        identifier = "я" * 100
        self.store.add(1, identifier)
        self.products.loc[0, "ID"] = identifier
        item = self.create()
        await self.send(f"/start set_{item['token']}", user=2)
        for button in self.buttons():
            if button.callback_data:
                self.assertLessEqual(len(button.callback_data.encode()), 64)
        self.assertIn(SHARE_COLLECTION, [button.text for row in favorites_menu_for(1).keyboard for button in row])

    async def test_duplicate_ids_and_forged_details_do_not_disclose_other_products(self):
        item = self.create()
        catalog.CATALOG_CACHE = pd.concat([self.products, self.products.iloc[[1]]])
        await self.send(f"/start set_{item['token']}", user=2)
        self.assertIn("сейчас недоступен", self.messages[-1].text)
        self.assertNotIn("Анна", self.messages[-1].text)
        await self.press(f"sh:detail:{item['token']}:999", user=2)
        self.assertIn("Товар отсутствует", self.messages[-1].text)


if __name__ == "__main__":
    unittest.main()
