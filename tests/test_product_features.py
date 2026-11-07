"""Долговременное избранное и админские кнопки через настоящий роутинг aiogram."""
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from aiogram import Bot, Dispatcher
from aiogram.types import InlineKeyboardMarkup, Message, Update, User

from config import ADMIN_ID
from handlers import add_media, add_product, dialog, edit_product, favorites, menu, product_actions, start
from keyboards.dynamic import product_callback_id, product_keyboard
from keyboards.main_menu import FAVORITES
from services import catalog, conversation, favorites as storage
from services.favorites import FavoritesStore
from services.media_addition import MediaAddition
from services.media_drafts import MediaDrafts
from services.product_creation import ProductCreation
from services.product_drafts import ProductDrafts
from services.product_edit_drafts import ProductEditDrafts
from services.product_editing import ProductEditing
from test_add_media import MemorySheets, photo


class FavoritesStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nested" / "favorites.db"
        self.store = FavoritesStore(self.path)

    def test_restart_duplicate_click_and_user_isolation(self):
        self.store.add(123, "MIC00001")
        self.store.add(123, "mic00001")
        self.store.add(456, "MIC00002")
        reopened = FavoritesStore(self.path)
        self.assertEqual(reopened.identifiers(123), ["MIC00001"])
        self.assertEqual(reopened.identifiers(456), ["MIC00002"])
        self.assertTrue(reopened.contains(123, "mic00001"))
        reopened.remove(456, "MIC00001")
        self.assertTrue(reopened.contains(123, "MIC00001"))
        reopened.remove(123, "mic00001")
        reopened.remove(123, "mic00001")
        self.assertEqual(reopened.identifiers(123), [])

    def test_order_survives_restart_and_duplicate_add_does_not_reorder(self):
        for identifier in ("older", "newer", "latest"):
            self.store.add(123, identifier)
        self.store.add(123, "older")
        self.assertEqual(FavoritesStore(self.path).identifiers(123), ["latest", "newer", "older"])

    def test_sql_characters_and_long_identifiers_are_stored_literally(self):
        identifier = "x'); DROP TABLE favorites; --" + "я" * 100
        self.store.add(123, identifier)
        self.assertEqual(self.store.identifiers(123), [identifier])
        self.store.add(123, "still-working")
        self.assertEqual(len(self.store.identifiers(123)), 2)


class ProductFeaturesRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.store = FavoritesStore(Path(self.temp) / "favorites.db")
        self.stack.enter_context(patch.object(storage, "_store", self.store))
        self.products = pd.DataFrame([
            {"ID": "125", "Название": "Милан", "Категория": "Диван", "Цена": 40000, "Фото": "", "Показывать": "Да"},
            {"ID": "MIC00002", "Название": "Анна", "Категория": "Кухня", "Цена": 50000, "Фото": "", "Показывать": "Да"},
        ])
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.products))
        self.stack.enter_context(patch.object(catalog, "QUESTIONS_CACHE", pd.DataFrame()))
        self.stack.enter_context(patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("No network")))
        self.stack.enter_context(patch("services.query_parser.ask_llm", side_effect=AssertionError("No LLM")))
        conversation.SESSIONS.clear()
        self.addCleanup(conversation.SESSIONS.clear)
        self.sheets = MemorySheets()
        drafts = Path(self.temp) / "drafts.db"
        self.creator = ProductCreation(self.sheets, Mock(), ProductDrafts(drafts))
        self.media = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(drafts),
                                   lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.editor = ProductEditing(self.sheets, ProductEditDrafts(drafts), lock=self.creator.lock,
                                     refresh=AsyncMock(return_value=True))
        self.dp = Dispatcher(product_creator=self.creator, media_addition=self.media, product_editor=self.editor)
        self.routers = (favorites.router, product_actions.router, edit_product.router, add_media.router,
                        add_product.router, start.router, menu.router, dialog.router)
        self.dp.include_routers(*self.routers)
        self.bot = Bot("123456:offline-token")
        self.bot._me = User(id=123456, is_bot=True, first_name="Bot", username="offline_bot")
        self.calls = []
        self.messages = []
        self.sequence = 0
        self.bot.session.make_request = AsyncMock(side_effect=self.transport)

    async def asyncTearDown(self):
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        await self.bot.session.close()

    async def transport(self, bot, method, **kwargs):
        self.calls.append(method)
        if method.__api_method__ == "sendMediaGroup":
            messages = []
            for item in method.media:
                message = Message(message_id=1000 + len(self.messages), date=datetime.now(timezone.utc),
                                  chat={"id": method.chat_id, "type": "private"}, from_user=self.bot._me,
                                  caption=item.caption, media_group_id="album").as_(bot)
                self.messages.append(message)
                messages.append(message)
            return messages
        if method.__api_method__ in ("sendMessage", "sendPhoto", "sendVideo"):
            message = Message(message_id=1000 + len(self.messages), date=datetime.now(timezone.utc),
                              chat={"id": method.chat_id, "type": "private"}, from_user=self.bot._me,
                              text=getattr(method, "text", None), caption=getattr(method, "caption", None),
                              reply_markup=method.reply_markup if isinstance(method.reply_markup, InlineKeyboardMarkup) else None).as_(bot)
            self.messages.append(message)
            return message
        return True

    async def send(self, text=None, *, user=1, chat_type="private", **fields):
        self.sequence += 1
        message = Message(message_id=self.sequence, date=datetime.now(timezone.utc),
                          chat={"id": user, "type": chat_type},
                          from_user=User(id=user, is_bot=False, first_name="User"), text=text, **fields).as_(self.bot)
        await self.dp.feed_update(self.bot, Update(update_id=self.sequence, message=message))
        return message

    async def press(self, data, *, user=1, message=None, chat_type="private", chat_id=None):
        self.sequence += 1
        if message is None:
            message = Message(message_id=500, date=datetime.now(timezone.utc),
                              chat={"id": chat_id if chat_id is not None else user, "type": chat_type},
                              from_user=self.bot._me, text="card")
        update = Update(update_id=self.sequence, callback_query={
            "id": str(self.sequence), "chat_instance": "offline", "data": data,
            "from_user": {"id": user, "is_bot": False, "first_name": "User"}, "message": message.model_dump(),
        })
        await self.dp.feed_update(self.bot, update)

    def buttons(self, message=None):
        message = message if message is not None else self.messages[-1]
        return [button for row in message.reply_markup.inline_keyboard for button in row]

    async def test_favorites_survive_start_session_expiry_and_store_reopening(self):
        await self.press("fav:add:125")
        await self.press("fav:add:125")
        self.assertEqual(self.store.identifiers(1), ["125"])
        await self.send("/start")
        conversation.SESSIONS.clear()
        storage._store = FavoritesStore(self.store.path)
        await self.send("/favorites")
        self.assertIn("Милан", self.messages[-1].text)
        self.assertIn("❤️ Убрать из избранного", [button.text for button in self.buttons()])
        await self.press("fav:remove:125", message=self.messages[-1])
        self.assertEqual(self.store.identifiers(1), [])
        self.assertTrue(any(call.__api_method__ == "editMessageReplyMarkup" for call in self.calls))

    async def test_opening_favorites_preserves_search_and_loads_latest_prices(self):
        session = conversation.create_session(1)
        session["query"] = {"category": "кухня", "max_price": 60000}
        conversation.set_search_results(1, [self.products.iloc[1].to_dict()])
        await self.press("fav:add:125")
        self.products.loc[0, "Цена"] = 47000
        await self.send(FAVORITES)
        self.assertIn("47 000", self.messages[-1].text)
        self.assertEqual(session["query"], {"category": "кухня", "max_price": 60000})
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "MIC00002")
        self.assertEqual(session["product_message_ids"], set())

    async def test_old_buttons_and_navigation_work_without_session_and_isolate_users(self):
        self.store.add(1, "125")
        self.store.add(1, "MIC00002")
        await self.press("fav:page:1")
        self.assertIn("Милан", self.messages[-1].text)
        await self.press("fav:details:125")
        self.assertIn("Милан", self.messages[-1].text)
        await self.press("fav:remove:125", user=2)
        self.assertTrue(self.store.contains(1, "125"))
        await self.send("/favorites", user=2)
        self.assertIn("пока пусто", self.messages[-1].text)

    async def test_missing_hidden_duplicate_products_are_retained_and_not_disclosed(self):
        self.store.add(1, "125")
        for state in ("hidden", "missing", "duplicate"):
            with self.subTest(state=state):
                if state == "hidden":
                    frame = self.products.copy()
                    frame.loc[0, "Показывать"] = "Нет"
                elif state == "missing":
                    frame = self.products.iloc[1:].copy()
                else:
                    frame = pd.concat([self.products, self.products.iloc[:1]], ignore_index=True)
                with patch.object(catalog, "CATALOG_CACHE", frame):
                    await self.press("fav:add:125", user=2)
                    self.assertFalse(self.store.contains(2, "125"))
                    await self.send("/favorites")
                    self.assertIn("сейчас недоступен", self.messages[-1].text)
                    self.assertNotIn("Милан", self.messages[-1].text)
                    self.assertTrue(self.store.contains(1, "125"))
        await self.press("fav:details:125")
        self.assertIn("Милан", self.messages[-1].text)

    async def test_unavailable_catalog_and_write_failure_do_not_lose_favorites(self):
        self.store.add(1, "125")
        with patch.object(favorites, "get_catalog", return_value=None):
            await self.send("/favorites")
            self.assertIn("избранное сохранено", self.messages[-1].text)
        with (patch.object(self.store, "add", side_effect=sqlite3.OperationalError("locked")),
              self.assertLogs("handlers.favorites", level="ERROR")):
            await self.press("fav:add:MIC00002")
        answers = [call for call in self.calls if call.__api_method__ == "answerCallbackQuery"]
        self.assertIn("временно недоступно", answers[-1].text)
        self.assertEqual(self.store.identifiers(1), ["125"])

    async def test_private_access_and_callback_owner_are_checked(self):
        for data in ("fav:add:125", "adm:media:125", "adm:main:125", "adm:edit:125",
                     "adm:price:125", "adm:wholesale:125"):
            for kwargs in ({"user": ADMIN_ID, "chat_type": "group"},
                           {"user": ADMIN_ID, "chat_id": 98765},
                           {"user": 1, "chat_id": ADMIN_ID}):
                with self.subTest(data=data, kwargs=kwargs):
                    await self.press(data, **kwargs)
        self.assertEqual(self.store.identifiers(ADMIN_ID), [])
        self.assertIsNone(self.media.store.get(ADMIN_ID))
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_card_and_details_show_admin_buttons_only_for_admin(self):
        for user in (1, ADMIN_ID):
            incoming = Message(message_id=1, date=datetime.now(timezone.utc), chat={"id": user, "type": "private"},
                               from_user=User(id=user, is_bot=False, first_name="User")).as_(self.bot)
            conversation.create_session(user)
            conversation.set_search_results(user, [self.products.iloc[0].to_dict()])
            await dialog.send_product(incoming, self.products.iloc[0].to_dict())
            buttons = self.buttons()
            self.assertIn("🤍 В избранное", [button.text for button in buttons])
            self.assertEqual(any((button.callback_data or "").startswith("adm:") for button in buttons), user == ADMIN_ID)
            await self.press("product:details:125", user=user, message=self.messages[-1])
            self.assertEqual(any((button.callback_data or "").startswith("adm:") for button in self.buttons()), user == ADMIN_ID)

    async def test_album_controls_keep_search_navigation_favorites_and_admin_actions(self):
        for index in self.products.index:
            self.products.loc[index, "Фото"] = "https://example.test/a.jpg\nhttps://example.test/b.jpg"
        incoming = Message(message_id=1, date=datetime.now(timezone.utc),
                           chat={"id": ADMIN_ID, "type": "private"},
                           from_user=User(id=ADMIN_ID, is_bot=False, first_name="Admin")).as_(self.bot)
        conversation.create_session(ADMIN_ID)
        conversation.set_search_results(ADMIN_ID, self.products.to_dict("records"))
        await dialog.send_product(incoming, self.products.iloc[0].to_dict(), total=2)
        controls = self.messages[-1]
        self.assertEqual(controls.text, "\u2063")
        self.assertIn(controls.message_id, conversation.get_session(ADMIN_ID)["product_message_ids"])
        self.assertIn("Милан", self.messages[-3].caption)
        self.assertIsNone(self.messages[-2].caption)
        self.assertIsNone(self.messages[-3].reply_markup)
        callbacks = [b.callback_data for b in self.buttons(controls)]
        for data in ("product:next:0", "product:details:125", "fav:add:125", "adm:edit:125"):
            self.assertIn(data, callbacks)
        await self.press("product:next:0", user=ADMIN_ID, message=controls)
        self.assertEqual(self.messages[-1].text, "\u2063")
        self.assertIn("Анна", self.messages[-3].caption)
        self.assertEqual(conversation.get_search_index(ADMIN_ID), 1)
        await self.press("fav:add:125", user=ADMIN_ID, message=controls)
        await self.send(FAVORITES, user=ADMIN_ID)
        self.assertIn("Милан", self.messages[-3].caption)
        self.assertIn("fav:remove:125", [b.callback_data for b in self.buttons()])
        self.assertIn("fav:details:125", [b.callback_data for b in self.buttons()])

    async def test_album_control_failure_does_not_resend_description_or_media(self):
        incoming = Message(message_id=1, date=datetime.now(timezone.utc),
                           chat={"id": 1, "type": "private"},
                           from_user=User(id=1, is_bot=False, first_name="User")).as_(self.bot)
        value = dict(self.products.iloc[0], Фото="https://example.test/a.jpg\nhttps://example.test/b.jpg")
        with patch.object(Message, "answer", side_effect=TimeoutError("controls")):
            with self.assertRaises(TimeoutError):
                await dialog.send_product(incoming, value)
        self.assertEqual([c.__api_method__ for c in self.calls].count("sendMediaGroup"), 1)
        self.assertEqual([c.__api_method__ for c in self.calls].count("sendMessage"), 0)

    async def test_long_product_text_stays_in_album_caption(self):
        incoming = Message(message_id=1, date=datetime.now(timezone.utc),
                           chat={"id": 1, "type": "private"},
                           from_user=User(id=1, is_bot=False, first_name="User")).as_(self.bot)
        value = dict(self.products.iloc[0], Фото="https://example.test/a.jpg\nhttps://example.test/b.jpg")
        text = "<b>Название:</b> Милан\n" + "<b>Цвет:</b> " + "серый " * 300 + "\n💰 <b>40 000 руб</b>"
        with patch.object(dialog, "format_product", return_value=text):
            await dialog.send_product(incoming, value)
        self.assertIn("Милан", self.messages[-3].caption)
        self.assertIn("40 000 руб", self.messages[-3].caption)
        self.assertIn("Подробнее", self.messages[-3].caption)
        self.assertEqual(self.messages[-1].text, "\u2063")
        self.assertEqual([c.__api_method__ for c in self.calls].count("sendMessage"), 1)

    async def test_unavailable_media_falls_back_to_full_text_with_buttons(self):
        incoming = Message(message_id=1, date=datetime.now(timezone.utc),
                           chat={"id": 1, "type": "private"},
                           from_user=User(id=1, is_bot=False, first_name="User")).as_(self.bot)
        with patch.object(dialog, "send_card_media", new=AsyncMock(return_value=[])):
            await dialog.send_product(incoming, self.products.iloc[0].to_dict())
        self.assertIn("Милан", self.messages[-1].text)
        self.assertIn("fav:add:125", [b.callback_data for b in self.buttons()])

    async def test_quick_price_buttons_follow_edit_and_are_not_shown_to_buyers(self):
        markup = product_keyboard("125", whatsapp_url="https://example.test", admin=True)
        rows = markup.inline_keyboard
        index = next(i for i, row in enumerate(rows) if any(b.callback_data == "adm:edit:125" for b in row))
        self.assertEqual([b.text for b in rows[index + 1]], ["✏️ Изменить цену", "✏️ Изменить опт цену"])
        for personal, admin in ((True, False), (False, True)):
            markup = product_keyboard("125", whatsapp_url="https://example.test", personal=personal, admin=admin)
            self.assertFalse(any((b.callback_data or "").startswith("adm:") for row in markup.inline_keyboard for b in row))

    async def test_quick_prices_save_immediately_to_exactly_one_field(self):
        from test_edit_product import sheets
        self.editor.sheets = sheets()
        for action, field, amount in (("price", "Цена", "30к"), ("wholesale", "Опт цена", "30,5к")):
            before = self.editor.sheets.existing_target("125")[1]["product"]
            await self.press(f"adm:{action}:125", user=ADMIN_ID)
            label = "Текущая цена" if field == "Цена" else "Текущая опт цена"
            self.assertEqual(self.messages[-1].text,
                             f"Товар 125: Диван Милан\n{label}: {before[field]} руб\n\nПришлите новую цену.")
            self.assertEqual([b.text for b in self.buttons()], ["Отмена"])
            await self.send(amount, user=ADMIN_ID)
            after = self.editor.sheets.existing_target("125")[1]["product"]
            expected = "30000" if action == "price" else "30500"
            self.assertEqual(after, dict(before, **{field: expected}))
            self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "complete")
            self.assertIn("✅", self.messages[-1].text)
            self.assertIn(field, self.messages[-1].text)
        self.assertEqual(len(self.editor.sheets.writes), 2)

    async def test_quick_price_invalid_input_cancel_and_stale_buttons(self):
        from test_edit_product import sheets
        self.editor.sheets = sheets()
        await self.press("adm:price:125", user=ADMIN_ID)
        cancel = self.buttons()[0].callback_data
        await self.send("30–35к", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["changes"], {})
        self.assertIn("Пришлите новую цену.", self.messages[-1].text)
        await self.press(cancel, user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "cancelled")
        await self.press("adm:wholesale:125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        await self.press(cancel, user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertEqual(self.editor.sheets.writes, [])

    async def test_quick_price_retry_after_lost_response_is_idempotent(self):
        from test_edit_product import sheets
        self.editor.sheets = sheets()
        await self.press("adm:wholesale:125", user=ADMIN_ID)
        self.editor.sheets.lose_response = True
        await self.send("30к", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "saving")
        retry = next(b.callback_data for b in self.buttons() if b.text == "Повторить сохранение")
        await self.press(retry, user=ADMIN_ID)
        await self.press(retry, user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.editor.sheets.writes), 1)

    async def test_admin_media_button_opens_existing_workflow_with_real_owner(self):
        await self.press("adm:media:125", user=1)
        self.assertIsNone(self.media.store.get(1))
        await self.press("adm:media:125", user=ADMIN_ID)
        draft = self.media.store.get(ADMIN_ID)
        self.assertEqual((draft["identifier"], draft["chat"], draft["mode"]), ("125", ADMIN_ID, "append"))
        await self.send(user=ADMIN_ID, photo=[{"file_id": "photo", "file_unique_id": "unique", "width": 20, "height": 20}])
        self.assertEqual(len(self.media.store.get(ADMIN_ID)["media"]), 1)
        self.assertEqual(self.sheets.writes, [])

    async def test_admin_rejects_missing_duplicate_ids_and_preserves_product_draft(self):
        await self.press("adm:media:missing", user=ADMIN_ID)
        with patch.object(catalog, "CATALOG_CACHE", pd.concat([self.products, self.products.iloc[:1]])):
            await self.press("adm:edit:125", user=ADMIN_ID)
        self.assertIsNone(self.media.store.get(ADMIN_ID))
        self.assertIsNone(self.editor.store.get(ADMIN_ID))
        await self.send("/add_product", user=ADMIN_ID)
        token = self.creator.store.get(ADMIN_ID)["token"]
        for action in ("media", "main", "edit", "price", "wholesale"):
            await self.press(f"adm:{action}:125", user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["token"], token)
        self.assertIsNone(self.media.store.get(ADMIN_ID))
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_group_cards_have_no_personal_or_admin_actions(self):
        incoming = Message(message_id=1, date=datetime.now(timezone.utc), chat={"id": -123, "type": "group"},
                           from_user=User(id=ADMIN_ID, is_bot=False, first_name="User")).as_(self.bot)
        await dialog.send_product(incoming, self.products.iloc[0].to_dict())
        self.assertFalse(any((button.callback_data or "").startswith(("adm:", "fav:")) for button in self.buttons()))

    async def test_main_photo_button_saves_through_existing_upload_flow(self):
        self.creator.storage.upload.return_value = "https://test/main.png"
        await self.press("adm:main:125", user=ADMIN_ID)
        self.assertEqual(self.media.store.get(ADMIN_ID)["mode"], "main_photo")
        with patch.object(ProductCreation, "read_media", new=AsyncMock(return_value=photo())):
            await self.send(user=ADMIN_ID, photo=[{"file_id": "photo", "file_unique_id": "unique", "width": 20, "height": 20}])
        self.assertEqual(self.sheets.links()[0], "https://test/main.png")
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "complete")

    async def test_edit_button_opens_editor_and_conflicting_drafts_are_preserved(self):
        await self.press("adm:edit:125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        self.assertEqual(draft["identifier"], "125")
        self.assertEqual(draft["chat"], ADMIN_ID)
        await self.send("Цена: 47000", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["changes"]["Цена"], 47000)
        await self.press("adm:media:125", user=ADMIN_ID)
        self.assertIsNone(self.media.store.get(ADMIN_ID))
        self.assertEqual(self.editor.store.get(ADMIN_ID)["token"], draft["token"])
        self.assertEqual(self.sheets.writes, [])

    async def test_long_ids_hash_once_and_favorites_are_not_limited_by_search_limit(self):
        identifier = "Товар-" + "я" * 40
        self.products.loc[0, "ID"] = identifier
        token = product_callback_id(identifier)
        markup = product_keyboard(identifier, whatsapp_url="https://wa.me/79991234567", admin=True)
        buttons = [button for row in markup.inline_keyboard for button in row]
        self.assertIn(f"fav:add:{token}", [button.callback_data for button in buttons])
        self.assertIn(f"adm:edit:{token}", [button.callback_data for button in buttons])
        self.assertTrue(all(len(button.callback_data.encode()) <= 64 for button in buttons if button.callback_data))
        await self.press(f"fav:add:{token}")
        for index in range(45):
            self.store.add(1, f"missing-{index}")
        with patch("services.card_settings._search_limit", 2):
            await self.press("fav:page:45")
        self.assertIn("Милан", self.messages[-1].text)
        self.assertEqual(len(self.store.identifiers(1)), 46)

    async def test_removed_unavailable_product_can_be_deleted_without_catalog(self):
        self.store.add(1, "deleted")
        with patch.object(favorites, "get_catalog", return_value=None):
            await self.press("fav:remove:deleted")
        self.assertEqual(self.store.identifiers(1), [])


if __name__ == "__main__":
    unittest.main(buffer=True)
