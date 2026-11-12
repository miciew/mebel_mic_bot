"""Галерея: адресная запись, восстановление и настоящий Telegram routing без сети."""
import copy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiogram.types import Message

from config import ADMIN_ID
from handlers import admin_mode, product_gallery
from keyboards.admin_menu import EXIT_ADMIN
from keyboards.dynamic import product_keyboard
from services import conversation
from services.media_addition import MediaAddition
from services.media_drafts import MediaDrafts
from services.product_gallery import ProductGallery
from services.product_sheets import GalleryConflict
from test_add_media import HEADERS, MemorySheets, OLD, photo, row, video
import test_admin_search as search_tests

SECOND = "https://test/second.png"
VIDEO = "https://test/movie.mp4"


class GallerySheetTests(unittest.TestCase):
    def test_reorder_only_photo_cell_and_repeat_is_noop(self):
        sheets = MemorySheets(OLD + "\n" + SECOND)
        before = sheets.values[1].copy()
        self.assertEqual(sheets.replace_gallery("125", [OLD, SECOND], [SECOND, OLD]), 2)
        for index, field in enumerate(HEADERS):
            if field != "Фото":
                self.assertEqual(before[index], sheets.values[1][index])
        self.assertEqual(sheets.links(), [SECOND, OLD])
        sheets.replace_gallery("125", [OLD, SECOND], [SECOND, OLD])
        self.assertEqual(len(sheets.writes), 1)

    def test_remove_last_file_and_repeat(self):
        sheets = MemorySheets()
        self.assertEqual(sheets.replace_gallery("125", [OLD], []), 0)
        self.assertEqual(sheets.values[1][HEADERS.index("Фото")], "")
        sheets.replace_gallery("125", [OLD], [])
        self.assertEqual(len(sheets.writes), 1)

    def test_reject_new_links_duplicate_increase_and_changed_list(self):
        sheets = MemorySheets()
        for wanted in ([SECOND], [OLD, OLD], [OLD + "\n" + SECOND]):
            with self.subTest(wanted=wanted), self.assertRaises(ValueError):
                sheets.replace_gallery("125", [OLD], wanted)
        sheets.values[1][HEADERS.index("Фото")] += "\n" + SECOND
        with self.assertRaises(GalleryConflict):
            sheets.replace_gallery("125", [OLD], [])
        self.assertEqual(sheets.writes, [])

    def test_moved_row_and_invalid_targets(self):
        sheets = MemorySheets()
        sheets.values.insert(1, row("999", SECOND))
        sheets.replace_gallery("125", [OLD], [])
        self.assertEqual(sheets.values[1], row("999", SECOND))
        self.assertEqual(sheets.links(), [])
        for kind in ("missing", "duplicate", "formula", "column"):
            sheets = MemorySheets()
            if kind == "missing":
                sheets.values.pop()
            elif kind == "duplicate":
                sheets.values.append(row())
            elif kind == "formula":
                sheets.values[1][HEADERS.index("Фото")] = '=HYPERLINK("url")'
            else:
                sheets.values[0][HEADERS.index("Фото")] = "Other"
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sheets.replace_gallery("125", [OLD], [])
            self.assertEqual(sheets.writes, [])


class GalleryServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "drafts.db"
        self.sheets = MemorySheets(OLD + "\n" + SECOND)
        self.storage = Mock()
        self.refresh = AsyncMock(return_value=True)
        self.media = MediaAddition(self.sheets, self.storage, MediaDrafts(self.path), refresh=self.refresh)
        self.service = ProductGallery(self.media)
        self.draft = await self.media.begin(ADMIN_ID, ADMIN_ID, "125", mode="gallery")

    async def test_media_cache_survives_main_selection_and_only_deleted_file_is_forgotten(self):
        from services.telegram_media_cache import TelegramMediaCache
        cache = TelegramMediaCache(self.path.with_name("media.db"))
        cache.remember(123, [(OLD, "old-id", False), (SECOND, "second-id", False)])
        with patch("services.telegram_media_cache._cache", cache):
            self.service.move(ADMIN_ID, self.draft, 1)
            with patch("services.product_gallery.download_photos", AsyncMock(return_value=[photo()])):
                await self.service.make_main(ADMIN_ID, self.draft)
            self.assertEqual(len(cache.get(123, [OLD, SECOND])), 2)
            self.service.confirm_delete(ADMIN_ID, self.draft)
            await self.service.delete(ADMIN_ID, self.draft)
        self.assertEqual(cache.get(123, [OLD, SECOND]), {OLD: ("old-id", False)})

    async def test_failed_gallery_write_does_not_invalidate_and_confirmed_lost_write_does(self):
        from services.telegram_media_cache import TelegramMediaCache
        cache = TelegramMediaCache(self.path.with_name("media.db"))
        cache.remember(123, [(OLD, "old-id", False), (SECOND, "second-id", False)])
        with patch("services.telegram_media_cache._cache", cache):
            self.service.confirm_delete(ADMIN_ID, self.draft)
            with patch.object(self.sheets, "replace_gallery", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    await self.service.delete(ADMIN_ID, self.draft)
            self.assertEqual(len(cache.get(123, [OLD, SECOND])), 2)
            self.sheets.lose_response = True
            with self.assertRaises(TimeoutError):
                await self.service.retry(ADMIN_ID, self.draft)
            self.assertEqual(len(cache.get(123, [OLD, SECOND])), 2)
            await self.service.close(ADMIN_ID, self.draft, cancelled=True)
        self.assertEqual(cache.get(123, [OLD, SECOND]), {SECOND: ("second-id", False)})

    async def test_select_existing_photo_preserves_others_and_never_uses_dropbox(self):
        self.service.move(ADMIN_ID, self.draft, 1)
        with patch("services.product_gallery.download_photos", AsyncMock(return_value=[photo()])):
            await self.service.make_main(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.links(), [SECOND, OLD])
        self.assertEqual(self.draft["gallery_index"], 0)
        self.assertEqual(self.draft["product"]["Фото"], SECOND + "\n" + OLD)
        self.storage.assert_not_called()
        self.assertEqual(self.storage.mock_calls, [])
        self.refresh.assert_awaited_once()

    async def test_video_or_bad_content_cannot_be_main_even_with_photo_extension(self):
        for data in (video(), b"invalid image"):
            with self.subTest(data=data[:12]):
                with patch("services.product_gallery.download_photos", AsyncMock(return_value=[data])):
                    with self.assertRaises(ValueError):
                        await self.service.make_main(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_confirmation_keep_delete_and_last_file(self):
        with self.assertRaises(ValueError):
            await self.service.delete(ADMIN_ID, self.draft)
        self.service.confirm_delete(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.writes, [])
        self.service.keep(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.writes, [])
        self.service.confirm_delete(ADMIN_ID, self.draft)
        await self.service.delete(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.links(), [SECOND])
        self.service.confirm_delete(ADMIN_ID, self.draft)
        await self.service.delete(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.links(), [])
        self.assertEqual(self.storage.mock_calls, [])

    async def test_lost_write_response_restart_retry_no_duplicate(self):
        self.service.confirm_delete(ADMIN_ID, self.draft)
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.delete(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.links(), [SECOND])
        restarted = ProductGallery(MediaAddition(self.sheets, self.storage, MediaDrafts(self.path), refresh=self.refresh))
        draft = restarted.current(ADMIN_ID)
        self.assertEqual(draft["stage"], "saving")
        await restarted.retry(ADMIN_ID, draft)
        self.assertEqual(draft["stage"], "browsing")
        self.assertEqual(draft["gallery_links"], [SECOND])
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_failed_write_keeps_draft_and_unconfirmed_cancel_is_blocked(self):
        self.service.confirm_delete(ADMIN_ID, self.draft)
        with patch.object(self.sheets, "replace_gallery", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                await self.service.delete(ADMIN_ID, self.draft)
        with self.assertRaisesRegex(ValueError, "Сохранение не подтверждено"):
            await self.service.close(ADMIN_ID, self.draft, cancelled=True)
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "saving")
        await self.service.retry(ADMIN_ID, self.draft)
        self.assertEqual(self.sheets.links(), [SECOND])

    async def test_conflict_cannot_overwrite_other_admin_and_refresh_accepts_current(self):
        self.service.confirm_delete(ADMIN_ID, self.draft)
        self.sheets.values[1][HEADERS.index("Фото")] += "\n" + VIDEO
        with self.assertRaises(GalleryConflict):
            await self.service.delete(ADMIN_ID, self.draft)
        self.assertEqual(self.draft["stage"], "conflict")
        self.assertEqual(self.sheets.writes, [])
        await self.service.refresh(ADMIN_ID, self.draft)
        self.assertEqual(self.draft["gallery_links"], [OLD, SECOND, VIDEO])
        self.assertEqual(self.draft["stage"], "browsing")

    async def test_stale_revision_owner_and_second_workflow_rejected(self):
        token, revision = self.draft["token"], self.draft["revision"]
        self.service.move(ADMIN_ID, self.draft, 1)
        with self.assertRaises(ValueError):
            self.service.current(ADMIN_ID, token, revision)
        with self.assertRaises(ValueError):
            self.service.current(ADMIN_ID + 1, token, self.draft["revision"])
        with self.assertRaises(ValueError):
            await self.media.begin(ADMIN_ID, ADMIN_ID, "125", mode="append")
        with self.assertRaises(ValueError):
            await self.service.begin(ADMIN_ID, ADMIN_ID, "999")

    async def test_full_gallery_can_be_managed_and_resume_keeps_selected_file(self):
        await self.service.close(ADMIN_ID, self.draft)
        links = [f"https://test/{i}.png" for i in range(30)]
        self.sheets.values[1][HEADERS.index("Фото")] = "\n".join(links)
        self.draft = await self.service.begin(ADMIN_ID, ADMIN_ID, "125")
        self.service.move(ADMIN_ID, self.draft, -1)
        resumed = await ProductGallery(self.media).begin(ADMIN_ID, ADMIN_ID, "125")
        self.assertEqual(resumed["gallery_index"], 29)
        self.service.confirm_delete(ADMIN_ID, resumed)
        await self.service.delete(ADMIN_ID, resumed)
        self.assertEqual(self.sheets.links(), links[:-1])

    async def test_cache_failure_does_not_undo_write_close_reads_latest_product(self):
        self.refresh.side_effect = RuntimeError("cache unavailable")
        self.service.confirm_delete(ADMIN_ID, self.draft)
        await self.service.delete(ADMIN_ID, self.draft)
        self.assertFalse(self.draft["cache_refreshed"])
        self.sheets.values[1][HEADERS.index("Цена")] = "321"
        closed = await self.service.close(ADMIN_ID, self.draft)
        self.assertEqual(closed["product"]["Фото"], SECOND)
        self.assertEqual(closed["product"]["Цена"], "321")

    async def test_cancel_browsing_works_offline_and_does_not_undo_saved_delete(self):
        self.service.confirm_delete(ADMIN_ID, self.draft)
        await self.service.delete(ADMIN_ID, self.draft)
        with patch.object(self.sheets, "media_target", side_effect=TimeoutError):
            await self.service.close(ADMIN_ID, self.draft, cancelled=True)
        self.assertEqual(self.draft["stage"], "cancelled")
        self.assertEqual(self.sheets.links(), [SECOND])


class GalleryRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = search_tests.AdminSearchTests.send
    press = search_tests.AdminSearchTests.press
    buttons = search_tests.AdminSearchTests.buttons
    mode = search_tests.AdminSearchTests.mode
    reply_keyboard = search_tests.AdminSearchTests.reply_keyboard
    prompt_data = search_tests.AdminSearchTests.prompt_data
    asyncTearDown = search_tests.AdminSearchTests.asyncTearDown

    async def asyncSetUp(self):
        await search_tests.AdminSearchTests.asyncSetUp(self)
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        routers = list(self.routers)
        routers.insert(routers.index(admin_mode.router) + 1, product_gallery.router)
        self.routers = tuple(routers)
        self.dp.include_routers(*self.routers)
        self.stack.enter_context(patch("services.product_card_media.get_media_cache", return_value=None))
        self.sheets.values[1][HEADERS.index("Фото")] = OLD + "\n" + SECOND + "\n" + VIDEO
        self.sheets.values[1][HEADERS.index("Показывать")] = "Да"

    async def transport(self, bot, method, **kwargs):
        api = method.__api_method__
        if api in ("sendPhoto", "sendVideo", "editMessageMedia", "editMessageReplyMarkup"):
            self.calls.append(method)
            if api == "editMessageReplyMarkup":
                for i, message in enumerate(self.messages):
                    if message.message_id == method.message_id:
                        message = message.model_copy(update={"reply_markup": method.reply_markup}).as_(bot)
                        self.messages[i] = message
                        return message
                return True
            kind = method.media.type if api == "editMessageMedia" else ("video" if api == "sendVideo" else "photo")
            file = {"file_id": "test-file", "file_unique_id": "test-unique", "width": 20, "height": 20}
            fields = {"video": dict(file, duration=1)} if kind == "video" else {"photo": [file]}
            message = Message(message_id=method.message_id if api == "editMessageMedia" else 1000 + len(self.messages),
                              date=datetime.now(timezone.utc), chat={"id": method.chat_id, "type": "private"},
                              from_user=self.bot._me, caption=method.media.caption if api == "editMessageMedia" else method.caption,
                              reply_markup=method.reply_markup, **fields).as_(bot)
            if api == "editMessageMedia":
                self.messages[:] = [message if old.message_id == message.message_id else old for old in self.messages]
            else:
                self.messages.append(message)
            return message
        return await search_tests.AdminSearchTests.transport(self, bot, method, **kwargs)

    async def open_gallery(self, *, from_search=False, client=False):
        if from_search:
            if not client:
                await search_tests.AdminSearchTests.open_search(self)
            else:
                await self.send("🔎 Поиск мебели", user=ADMIN_ID)
            await self.send("125 MIC00002", user=ADMIN_ID)
            await self.press("adm:gallery:125", user=ADMIN_ID, message=self.messages[-1])
        else:
            await self.press("adm:gallery:125", user=ADMIN_ID)
        return self.messages[-1]

    async def action(self, action):
        message = self.gallery_message()
        data = next(b.callback_data for b in self.buttons(message) if (b.callback_data or "").endswith(":" + action))
        await self.press(data, user=ADMIN_ID, message=message)

    def gallery_message(self):
        return next(message for message in reversed(self.messages) if message.reply_markup
                    and any((b.callback_data or "").startswith("gal:") for b in self.buttons(message)))

    async def test_card_gallery_button_is_only_private_admin_action(self):
        for admin, private in ((True, True), (False, True), (True, False)):
            buttons = [b for row in product_keyboard("125", whatsapp_url="https://test/manager",
                                                     admin=admin, personal=private).inline_keyboard for b in row]
            callbacks = [b.callback_data for b in buttons]
            self.assertEqual("adm:gallery:125" in callbacks, admin and private)
            self.assertNotIn("adm:main:125", callbacks)

    async def test_browse_updates_one_preview_make_main_and_video_cannot_be_main(self):
        first = await self.open_gallery()
        self.assertTrue(first.photo)
        self.assertIn("⭐ Главное фото", [b.text for b in self.buttons()])
        await self.action("next")
        self.assertEqual(self.messages[-1].message_id, first.message_id)
        self.assertIn("2/3", [b.text for b in self.buttons()])
        with patch("services.product_gallery.download_photos", AsyncMock(return_value=[photo()])):
            await self.action("main")
        self.assertEqual(self.sheets.links(), [SECOND, OLD, VIDEO])
        await self.action("prev")
        self.assertTrue(self.messages[-1].video)
        self.assertFalse(any("Главн" in b.text or "главн" in b.text for b in self.buttons()))
        self.assertEqual(sum(c.__api_method__ == "sendPhoto" for c in self.calls), 1)
        self.assertGreaterEqual(sum(c.__api_method__ == "editMessageMedia" for c in self.calls), 3)
        self.assertEqual(self.creator.storage.mock_calls, [])

    async def test_delete_confirmation_no_and_stale_yes_cannot_delete_twice(self):
        await self.open_gallery()
        await self.action("delete")
        self.assertIn("Удалить этот файл", self.messages[-1].caption)
        self.assertEqual(self.sheets.writes, [])
        await self.action("keep")
        self.assertEqual(self.sheets.writes, [])
        await self.action("delete")
        stale = next(b.callback_data for b in self.buttons() if b.callback_data.endswith(":delete_yes"))
        await self.action("delete_yes")
        self.assertEqual(self.sheets.links(), [SECOND, VIDEO])
        await self.press(stale, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.sheets.links(), [SECOND, VIDEO])
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_deleted_last_file_empty_gallery_and_back_shows_current_product(self):
        self.sheets.values[1][HEADERS.index("Фото")] = OLD
        await self.open_gallery()
        await self.action("delete")
        self.assertIn("последний файл", self.messages[-1].caption)
        await self.action("delete_yes")
        self.assertIn("Галерея пуста", self.messages[-1].text)
        await self.action("back")
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(conversation.get_search_results(ADMIN_ID)[0]["Фото"], "")
        self.assertIn("Милан", self.messages[-1].text)

    async def test_back_restores_search_context_and_fresh_gallery_even_when_cache_is_stale(self):
        for client in (True, False):
            with self.subTest(client=client):
                await self.open_gallery(from_search=True, client=client)
                query = copy.deepcopy(self.media.store.get(ADMIN_ID)["search_return"]["query"])
                await self.action("delete")
                await self.action("delete_yes")
                await self.action("back")
                session = conversation.get_session(ADMIN_ID)
                self.assertEqual(session["query"], query)
                self.assertEqual([p["ID"] for p in session["search_results"]], ["125", "MIC00002"])
                self.assertEqual(session["search_results"][0]["Фото"], "\n".join(self.sheets.links()))
                self.assertEqual(self.mode(), "client" if client else "admin")

    async def test_access_denied_for_other_users_groups_and_foreign_chat(self):
        message = await self.open_gallery()
        draft = self.media.store.get(ADMIN_ID)
        data = product_gallery.keyboard(draft).inline_keyboard[-1][0].callback_data
        for arguments in ({"user": 1}, {"user": ADMIN_ID, "chat_type": "group"},
                          {"user": ADMIN_ID, "chat_id": ADMIN_ID + 1}):
            with self.subTest(arguments=arguments):
                await self.press(data, **arguments)
        self.assertEqual(self.media.store.get(ADMIN_ID), draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_crm_draft_blocks_gallery_and_gallery_blocks_edit_resume_exit(self):
        await search_tests.AdminSearchTests.open_search(self)
        crm = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_order", {"items": ["125"]})
        await self.press("adm:gallery:125", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), crm)
        self.assertIsNone(self.media.store.get(ADMIN_ID))
        self.drafts.cancel(ADMIN_ID, ADMIN_ID, crm["token"], crm["revision"])
        await self.open_gallery()
        token = self.media.store.get(ADMIN_ID)["token"]
        await self.press("adm:edit:125", user=ADMIN_ID)
        self.assertIsNone(self.editor.store.get(ADMIN_ID))
        await self.press(self.prompt_data("continue"), user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.media.store.get(ADMIN_ID)["token"], token)
        self.assertTrue(self.messages[-1].photo)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.press(self.prompt_data("cancel"), user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.mode(), "client")

    async def test_invalid_link_can_be_removed_without_preview_or_network(self):
        self.sheets.values[1][HEADERS.index("Фото")] = "broken link"
        await self.open_gallery()
        self.assertIn("Файл недоступен", self.messages[-1].text)
        await self.action("delete")
        await self.action("delete_yes")
        self.assertEqual(self.sheets.links(), [])

    async def test_lost_response_has_retry_button_and_recovers_after_service_restart(self):
        await self.open_gallery()
        await self.action("delete")
        self.sheets.lose_response = True
        await self.action("delete_yes")
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "saving")
        self.assertIn("🔄 Повторить сохранение", [b.text for b in self.buttons(self.gallery_message())])
        self.media = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(self.media.store.path),
                                   lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.dp["media_addition"] = self.media
        self.admin.legacy["add_media"] = self.media
        await self.action("retry")
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "browsing")
        self.assertEqual(self.sheets.links(), [SECOND, VIDEO])
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_conflict_requires_refresh_before_more_edits(self):
        await self.open_gallery()
        await self.action("delete")
        self.sheets.values[1][HEADERS.index("Фото")] += "\nhttps://test/new.png"
        await self.action("delete_yes")
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "conflict")
        self.assertFalse(any(b.text == "🗑 Удалить" for b in self.buttons(self.gallery_message())))
        await self.action("refresh")
        self.assertEqual(len(self.media.store.get(ADMIN_ID)["gallery_links"]), 4)
        self.assertEqual(self.sheets.writes, [])

    async def test_old_add_media_buttons_cannot_upload_or_save_while_in_gallery(self):
        await self.open_gallery()
        draft = self.media.store.get(ADMIN_ID)
        await self.press(f"med:{draft['token']}:{draft['revision']}:done", user=ADMIN_ID,
                         message=self.messages[-1])
        self.assertEqual(self.media.store.get(ADMIN_ID), draft)
        self.assertEqual(self.sheets.writes, [])
        self.assertEqual(self.creator.storage.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
