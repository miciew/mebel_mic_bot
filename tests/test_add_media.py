"""Офлайн-проверки добавления медиа: настоящие черновики и адресная запись Sheets."""
import asyncio
import copy
import io
import re
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import Message, Update
from PIL import Image

from config import ADMIN_ID
from handlers import add_media, add_product
from services.media_addition import MediaAddition
from services.media_drafts import MediaDrafts
from services.product_creation import ProductCreation
from services.product_drafts import ProductDrafts
from services.product_parser import PRODUCT_FIELDS
from services.product_sheets import ProductSheets, media_links

HEADERS = ["ID", *PRODUCT_FIELDS, "Опт цена", "Фото", "Показывать", "Приоритет", "Публиковать в канал"]
OLD = "https://test/old.png"


def row(identifier="125", links=OLD):
    values = {"ID": identifier, "Название": "Милан", "Категория": "Диван", "Фото": links,
              "Цена": "100", "Опт цена": "80", "Показывать": "Нет", "Приоритет": "1",
              "Публиковать в канал": "Опубликовано"}
    return [values.get(field, "") for field in HEADERS]


def photo():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def video():
    def box(kind, data):
        return (len(data) + 8).to_bytes(4, "big") + kind + data
    handler = box(b"hdlr", b"\0" * 8 + b"vide" + b"\0" * 12)
    return (box(b"ftyp", b"isom\0\0\0\0mp42") +
            box(b"moov", box(b"trak", box(b"mdia", handler))) + box(b"mdat", b"sample"))


class MemorySheets(ProductSheets):
    def __init__(self, links=OLD):
        super().__init__("https://docs.google.com/spreadsheets/d/offline/export?gid=0", "unused")
        self.title = "Товары"
        self.values = [HEADERS.copy(), row(links=links)]
        self.writes = []
        self.lose_response = False

    def _request(self, method, suffix="", **kwargs):
        if method == "GET":
            return {"values": copy.deepcopy(self.values)}
        assert method == "POST" and suffix == "/values:batchUpdate"
        payload = kwargs["json"]
        assert payload["valueInputOption"] == "RAW"
        assert len(payload["data"]) == 1
        cell = payload["data"][0]
        match = re.search(r"!([A-Z]+)(\d+)$", cell["range"])
        index = 0
        for letter in match[1]:
            index = index * 26 + ord(letter) - 64
        assert HEADERS[index - 1] == "Фото"
        self.values[int(match[2]) - 1][index - 1] = cell["values"][0][0]
        self.writes.append(copy.deepcopy(payload))
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("response lost after commit")
        return {}

    def links(self):
        return media_links(self.media_target("125")[1]["product"])


class AppendMediaTests(unittest.TestCase):
    def test_only_photo_cell_changes_order_preserved_and_retry_is_noop(self):
        sheets = MemorySheets(OLD + "\nhttps://test/old.mp4")
        before = sheets.values[1].copy()
        urls = ["https://test/new.png", "https://test/new.mp4"]
        self.assertEqual(sheets.append_media("125", urls), 4)
        for index, field in enumerate(HEADERS):
            if field != "Фото":
                self.assertEqual(sheets.values[1][index], before[index])
        self.assertEqual(sheets.links(), [OLD, "https://test/old.mp4", *urls])
        sheets.append_media("125", urls)
        self.assertEqual(len(sheets.writes), 1)

    def test_missing_duplicate_empty_product_and_formula_rejected(self):
        for kind in ("missing", "duplicate", "empty", "formula"):
            sheets = MemorySheets()
            if kind == "missing":
                sheets.values.pop()
            elif kind == "duplicate":
                sheets.values.append(row())
            elif kind == "empty":
                sheets.values[1] = ["125", *([""] * (len(HEADERS) - 1))]
            else:
                sheets.values[1][HEADERS.index("Фото")] = '=HYPERLINK("url")'
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sheets.append_media("125", ["https://test/new.png"])
            self.assertEqual(sheets.writes, [])

    def test_moved_row_and_new_links_from_another_admin_are_read_again(self):
        sheets = MemorySheets()
        sheets.media_target("125")
        sheets.values.insert(1, row("999", "https://test/other.png"))
        sheets.values[2][HEADERS.index("Фото")] += "\nhttps://test/other_admin.mp4"
        sheets.append_media("125", ["https://test/new.png"])
        self.assertEqual(sheets.links(), [OLD, "https://test/other_admin.mp4", "https://test/new.png"])
        self.assertEqual(sheets.values[1], row("999", "https://test/other.png"))

    def test_limit_checked_at_write_and_lost_response_does_not_duplicate(self):
        sheets = MemorySheets("\n".join(f"https://test/{i}.png" for i in range(30)))
        with self.assertRaises(ValueError):
            sheets.append_media("125", ["https://test/extra.png"])
        self.assertEqual(sheets.writes, [])
        sheets = MemorySheets("")
        sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            sheets.append_media("125", ["https://test/new.png"])
        self.assertEqual(sheets.append_media("125", ["https://test/new.png"]), 1)
        self.assertEqual(len(sheets.writes), 1)


class MediaAdditionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "drafts.db"
        self.sheets = MemorySheets()
        self.storage = Mock()
        self.storage.upload.side_effect = lambda path, data: "https://test" + path
        self.refresh = AsyncMock(return_value=True)
        self.service = MediaAddition(self.sheets, self.storage, MediaDrafts(self.path), refresh=self.refresh)
        self.data = {"photo": photo(), "video": video(), "bad": b"not a photo"}
        async def download(file_id, destination):
            destination.write(self.data[file_id])
        self.bot = SimpleNamespace(download=AsyncMock(side_effect=download))

    async def collected(self, owner=ADMIN_ID, files=("photo", "video")):
        draft = await self.service.begin(owner, owner, "125")
        for index, file_id in enumerate(files, 1):
            message = SimpleNamespace(message_id=index, photo=[], document=None,
                                      video=SimpleNamespace(file_id=file_id, file_size=100))
            draft = self.service.collect(owner, message)
        draft["received_at"] = time.time() - 2
        self.service.store.put(owner, draft)
        return draft

    async def test_mixed_files_append_to_hidden_product_and_refresh(self):
        draft = await self.collected()
        result = await self.service.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["total"], 3)
        self.assertEqual([item["kind"] for item in result["media"]], ["photo", "video"])
        self.assertTrue(self.sheets.links()[2].endswith(".mp4"))
        self.assertEqual(self.sheets.links()[0], OLD)
        self.refresh.assert_awaited_once()

    async def test_append_does_not_forget_existing_telegram_media(self):
        from services.telegram_media_cache import TelegramMediaCache
        cache = TelegramMediaCache(self.path.with_name("media.db"))
        cache.remember(123, [(OLD, "old-id", False)])
        with patch("services.telegram_media_cache._cache", cache):
            draft = await self.collected()
            await self.service.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(cache.get(123, [OLD]), {OLD: ("old-id", False)})

    async def test_product_without_media(self):
        self.sheets.values[1][HEADERS.index("Фото")] = ""
        draft = await self.collected(files=("photo",))
        result = await self.service.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result["total"], 1)

    async def test_restart_after_partial_dropbox_upload(self):
        draft = await self.collected()
        self.storage.upload.side_effect = ["https://test/one.png", TimeoutError("lost")]
        with self.assertRaises(TimeoutError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        failed_path = self.storage.upload.call_args.args[0]
        self.assertEqual(self.sheets.links(), [OLD])
        restarted = MediaAddition(self.sheets, self.storage, MediaDrafts(self.path), refresh=self.refresh)
        self.storage.upload.side_effect = ["https://test/two.mp4"]
        result = await restarted.save(self.bot, ADMIN_ID, restarted.current(ADMIN_ID))
        self.assertEqual(self.storage.upload.call_args.args[0], failed_path)
        self.assertEqual(self.storage.upload.call_count, 3)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(self.sheets.links(), [OLD, "https://test/one.png", "https://test/two.mp4"])

    async def test_lost_sheet_response_and_double_save(self):
        draft = await self.collected()
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        result = await self.service.save(self.bot, ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(result["total"], 3)
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.storage.upload.call_count, 2)
        with self.assertRaises(ValueError):
            await self.service.save(self.bot, ADMIN_ID, result)

    async def test_validation_of_all_files_precedes_upload(self):
        draft = await self.collected(files=("photo", "bad"))
        with self.assertRaises(ValueError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        self.storage.upload.assert_not_called()
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "collecting")

    async def test_album_duplicate_delivery_and_early_done(self):
        draft = await self.collected(files=("photo",))
        message = SimpleNamespace(message_id=1, photo=[], document=None,
                                  video=SimpleNamespace(file_id="photo", file_size=100))
        self.assertEqual(len(self.service.collect(ADMIN_ID, message)["media"]), 1)
        draft["received_at"] = time.time()
        with self.assertRaisesRegex(ValueError, "альбома"):
            await self.service.save(self.bot, ADMIN_ID, draft)
        self.storage.upload.assert_not_called()

    async def test_two_admins_keep_all_links_and_have_distinct_paths(self):
        first = await self.collected(1, files=("photo",))
        second = await self.collected(2, files=("video",))
        async def save(owner, draft):
            async with self.service.lock:
                with self.service.store.exclusive():
                    return await self.service.save(self.bot, owner, draft)
        results = await asyncio.gather(save(1, first), save(2, second))
        self.assertEqual(self.sheets.links(), [OLD, results[0]["media"][0]["url"], results[1]["media"][0]["url"]])
        self.assertNotEqual(results[0]["media"][0]["path"], results[1]["media"][0]["path"])

    async def test_cache_failure_does_not_repeat_sheet_write(self):
        draft = await self.collected(files=("photo",))
        self.refresh.side_effect = TimeoutError()
        result = await self.service.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result["stage"], "complete")
        self.assertFalse(result["cache_refreshed"])
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_resume_cancel_and_catalog_switch(self):
        draft = await self.collected()
        self.assertEqual((await self.service.begin(ADMIN_ID, ADMIN_ID, ""))["token"], draft["token"])
        with self.assertRaises(ValueError):
            await self.service.begin(ADMIN_ID, ADMIN_ID, "999")
        self.sheets.gid = 1
        with self.assertRaises(ValueError):
            self.service.current(ADMIN_ID)
        self.sheets.gid = 0
        cancelled = await self.service.cancel(ADMIN_ID, draft)
        self.assertEqual(cancelled["stage"], "cancelled")
        self.assertEqual(self.sheets.links(), [OLD])

    async def test_cancel_after_uncertain_commit_reconciles_success(self):
        draft = await self.collected(files=("photo",))
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        result = await self.service.cancel(ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["total"], 2)

    async def test_main_photo_restart_after_dropbox_failure_preserves_path_and_mode(self):
        await self.service.begin(ADMIN_ID, ADMIN_ID, "125", mode="main_photo")
        message = SimpleNamespace(message_id=1, photo=[SimpleNamespace(file_id="photo", file_size=100)],
                                  video=None, document=None)
        draft = self.service.collect(ADMIN_ID, message)
        self.storage.upload.side_effect = TimeoutError("upload response lost")
        with self.assertRaises(TimeoutError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        path = self.storage.upload.call_args.args[0]
        self.assertEqual(self.sheets.links(), [OLD])
        restarted = MediaAddition(self.sheets, self.storage, MediaDrafts(self.path), refresh=self.refresh)
        self.storage.upload.side_effect = lambda path, data: "https://test/main.png"
        result = await restarted.save(self.bot, ADMIN_ID, restarted.current(ADMIN_ID))
        self.assertEqual(self.storage.upload.call_args.args[0], path)
        self.assertEqual(result["mode"], "main_photo")
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(self.sheets.links(), ["https://test/main.png", OLD])

    async def test_legacy_draft_without_mode_still_appends(self):
        draft = await self.collected(files=("photo",))
        draft.pop("mode")
        self.service.store.put(ADMIN_ID, draft)
        result = await self.service.save(self.bot, ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(self.sheets.links(), [OLD, result["media"][0]["url"]])

    async def test_cancel_main_photo_after_lost_commit_confirms_first_position(self):
        await self.service.begin(ADMIN_ID, ADMIN_ID, "125", mode="main_photo")
        message = SimpleNamespace(message_id=1, photo=[SimpleNamespace(file_id="photo", file_size=100)],
                                  video=None, document=None)
        draft = self.service.collect(ADMIN_ID, message)
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(self.bot, ADMIN_ID, draft)
        result = await self.service.cancel(ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(self.sheets.links(), [result["media"][0]["url"], OLD])


class PrependMediaTests(unittest.TestCase):
    def test_only_photo_cell_changes_and_original_order_survives_retry(self):
        sheets = MemorySheets(OLD + "\nhttps://test/old.mp4")
        before = sheets.values[1].copy()
        new = "https://test/main.png"
        self.assertEqual(sheets.prepend_media("125", [new]), 3)
        self.assertEqual(sheets.links(), [new, OLD, "https://test/old.mp4"])
        for index, field in enumerate(HEADERS):
            if field != "Фото":
                self.assertEqual(sheets.values[1][index], before[index])
        sheets.prepend_media("125", [new])
        self.assertEqual(len(sheets.writes), 1)

    def test_existing_link_is_moved_to_front_without_duplicate(self):
        sheets = MemorySheets(OLD + "\nhttps://test/main.png\nhttps://test/old.mp4")
        self.assertEqual(sheets.prepend_media("125", ["https://test/main.png"]), 3)
        self.assertEqual(sheets.links(), ["https://test/main.png", OLD, "https://test/old.mp4"])

    def test_fresh_row_and_links_are_used_at_write(self):
        sheets = MemorySheets()
        sheets.media_target("125")
        sheets.values.insert(1, row("999", "https://test/other.png"))
        sheets.values[2][HEADERS.index("Фото")] += "\nhttps://test/other_admin.mp4"
        sheets.prepend_media("125", ["https://test/main.png"])
        self.assertEqual(sheets.links(), ["https://test/main.png", OLD, "https://test/other_admin.mp4"])
        self.assertEqual(sheets.values[1], row("999", "https://test/other.png"))

    def test_limit_and_lost_response(self):
        sheets = MemorySheets("\n".join(f"https://test/{i}.png" for i in range(30)))
        with self.assertRaises(ValueError):
            sheets.prepend_media("125", ["https://test/extra.png"])
        self.assertEqual(sheets.writes, [])
        sheets = MemorySheets()
        sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            sheets.prepend_media("125", ["https://test/main.png"])
        self.assertEqual(sheets.prepend_media("125", ["https://test/main.png"]), 2)
        self.assertEqual(sheets.links(), ["https://test/main.png", OLD])
        self.assertEqual(len(sheets.writes), 1)

    def test_missing_duplicate_and_formula_targets_are_rejected(self):
        for kind in ("missing", "duplicate", "formula"):
            sheets = MemorySheets()
            if kind == "missing":
                sheets.values.pop()
            elif kind == "duplicate":
                sheets.values.append(row())
            else:
                sheets.values[1][HEADERS.index("Фото")] = '=HYPERLINK("url")'
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sheets.prepend_media("125", ["https://test/main.png"])
            self.assertEqual(sheets.writes, [])


class AddMediaRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "drafts.db"
        self.sheets = MemorySheets()
        self.creator = ProductCreation(self.sheets, Mock(), ProductDrafts(path))
        self.service = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(path),
                                     lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.creator.storage.upload.side_effect = lambda path, data: "https://test" + path
        self.dp = Dispatcher(media_addition=self.service, product_creator=self.creator)
        self.dp.include_router(add_media.router)
        self.dp.include_router(add_product.router)
        self.bot = Bot("123456:offline_test_token")
        self.reply_id = 1000
        async def request(bot, method, **kwargs):
            if isinstance(method, SendMessage):
                self.reply_id += 1
                return Message.model_validate({"message_id": self.reply_id, "date": datetime.now(timezone.utc),
                                               "chat": {"id": method.chat_id, "type": "private"}, "text": method.text})
            return True
        self.bot.session.make_request = AsyncMock(side_effect=request)

    async def asyncTearDown(self):
        for router in (add_media.router, add_product.router):
            router._parent_router = None
        self.dp.sub_routers.clear()
        await self.bot.session.close()

    async def send(self, text=None, user=ADMIN_ID, chat_type="private", identifier=1, **fields):
        payload = {"message_id": identifier, "date": datetime.now(timezone.utc),
                   "chat": {"id": user, "type": chat_type},
                   "from": {"id": user, "is_bot": False, "first_name": "User"}, **fields}
        if text is not None:
            payload["text"] = text
        await self.dp.feed_update(self.bot, Update(update_id=identifier, message=Message.model_validate(payload)))

    async def press(self, data, user=ADMIN_ID):
        update = Update.model_validate({"update_id": 500, "callback_query": {
            "id": "callback", "from": {"id": user, "is_bot": False, "first_name": "User"},
            "chat_instance": "chat", "data": data,
            "message": {"message_id": 100, "date": datetime.now(timezone.utc),
                        "chat": {"id": ADMIN_ID, "type": "private"}, "text": "media"}}})
        await self.dp.feed_update(self.bot, update)

    async def test_non_admin_group_missing_id_and_unknown_product(self):
        for command, kwargs in (("/add_media 125", {"user": 123}),
                                ("/add_media 125", {"chat_type": "group"}),
                                ("/add_media", {}), ("/add_media missing", {})):
            await self.send(command, **kwargs)
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        self.assertIsNone(self.service.store.get(123))

    async def test_both_admin_workflows_cannot_collect_at_once(self):
        await self.send("/add_product")
        await self.send("/add_media 125", identifier=2)
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        await self.send("/cancel", identifier=3)
        await self.send("/add_media 125", identifier=4)
        await self.send("/add_product", identifier=5)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "collecting")

    async def test_album_stale_and_forged_callbacks_and_double_done(self):
        await self.send("/add_media 125")
        initial = self.service.current(ADMIN_ID)
        old = add_media.keyboard(initial).inline_keyboard[0][0].callback_data
        await self.send(identifier=2, media_group_id="album", photo=[
            {"file_id": "photo", "file_unique_id": "photo", "width": 20, "height": 20, "file_size": 100}])
        await self.send(identifier=3, media_group_id="album", video={
            "file_id": "video", "file_unique_id": "video", "width": 20, "height": 20,
            "duration": 1, "file_size": 100})
        draft = self.service.current(ADMIN_ID)
        self.assertEqual(len(draft["media"]), 2)
        draft["received_at"] = time.time() - 2
        self.service.store.put(ADMIN_ID, draft)
        data = add_media.keyboard(draft).inline_keyboard[0][0].callback_data
        await self.press(old)
        await self.press(data, user=123)
        self.assertEqual(self.sheets.writes, [])
        async def download(file_id, destination):
            destination.write(photo() if file_id == "photo" else video())
        with patch.object(Bot, "download", new=AsyncMock(side_effect=download)):
            await self.press(data)
            await self.press(data)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_resume_without_id_and_cancel_routes_to_media(self):
        await self.send("/add_media 125")
        token = self.service.current(ADMIN_ID)["token"]
        await self.send("/add_media", identifier=2)
        self.assertEqual(self.service.current(ADMIN_ID)["token"], token)
        await self.send("/cancel", identifier=3)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "cancelled")

    def main_photo_fields(self, file_id="photo"):
        return {"caption": "/main_photo 125", "photo": [
            {"file_id": file_id, "file_unique_id": file_id, "width": 20, "height": 20, "file_size": 100}]}

    async def test_main_photo_caption_saves_immediately_and_same_update_is_noop(self):
        self.sheets.values[1][HEADERS.index("Фото")] += "\nhttps://test/old.mp4"
        with patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))):
            await self.send(**self.main_photo_fields())
            result = self.service.store.get(ADMIN_ID)
            self.assertEqual(result["stage"], "complete")
            self.assertEqual(self.sheets.links(), [result["media"][0]["url"], OLD, "https://test/old.mp4"])
            self.service.refresh.assert_awaited_once()
            await self.send(**self.main_photo_fields())
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.creator.storage.upload.call_count, 1)
        texts = [call.args[1].text for call in self.bot.session.make_request.call_args_list
                 if isinstance(call.args[1], SendMessage)]
        self.assertTrue(any("Главное фото товара ID 125 обновлено" in text for text in texts))

    async def test_main_photo_restart_after_lost_sheet_response(self):
        self.sheets.lose_response = True
        with (patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))),
              patch.object(add_media, "log_product_error")):
            await self.send(**self.main_photo_fields())
            draft = self.service.current(ADMIN_ID)
            self.assertEqual(draft["mode"], "main_photo")
            self.assertEqual(draft["stage"], "saving")
            self.assertEqual(self.sheets.links(), [draft["media"][0]["url"], OLD])
            self.service = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(self.service.store.path),
                                         lock=self.creator.lock, refresh=AsyncMock(return_value=True))
            self.dp["media_addition"] = self.service
            await self.send("/main_photo", identifier=2)
            self.assertEqual(self.service.current(ADMIN_ID)["token"], draft["token"])
            await self.press(add_media.keyboard(draft).inline_keyboard[0][0].callback_data)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.creator.storage.upload.call_count, 1)

    async def test_main_photo_photo_document_and_product_without_media(self):
        self.sheets.values[1][HEADERS.index("Фото")] = ""
        with patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))):
            await self.send(caption="/main_photo 125", document={
                "file_id": "document", "file_unique_id": "document", "file_name": "photo.png", "file_size": 100})
        result = self.service.store.get(ADMIN_ID)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(self.sheets.links(), [result["media"][0]["url"]])

    async def test_main_photo_redelivery_resumes_failed_upload_without_new_draft(self):
        self.creator.storage.upload.side_effect = [TimeoutError("upload response lost"), "https://test/main.png"]
        with (patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))),
              patch.object(add_media, "log_product_error")):
            await self.send(**self.main_photo_fields())
            draft = self.service.current(ADMIN_ID)
            self.assertEqual(draft["stage"], "saving")
            path = self.creator.storage.upload.call_args.args[0]
            await self.send(**self.main_photo_fields())
        result = self.service.store.get(ADMIN_ID)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["token"], draft["token"])
        self.assertEqual(self.creator.storage.upload.call_args.args[0], path)
        self.assertEqual(self.sheets.links(), ["https://test/main.png", OLD])

    async def test_main_photo_rejects_access_album_video_and_missing_id(self):
        with patch.object(add_media, "log_product_error"):
            await self.send(user=123, **self.main_photo_fields())
            await self.send(chat_type="group", **self.main_photo_fields())
            await self.send(media_group_id="album", **self.main_photo_fields())
            await self.send(caption="/main_photo 125", video={
                "file_id": "video", "file_unique_id": "video", "width": 20, "height": 20, "duration": 1})
            fields = self.main_photo_fields()
            fields["caption"] = "/main_photo"
            await self.send(**fields)
            await self.send("/main_photo missing")
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        self.assertIsNone(self.service.store.get(123))
        self.creator.storage.upload.assert_not_called()
        self.assertEqual(self.sheets.writes, [])

    async def test_main_photo_rejects_video_disguised_as_photo_document(self):
        with (patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(video()))),
              patch.object(add_media, "log_product_error")):
            await self.send(caption="/main_photo 125", document={
                "file_id": "video", "file_unique_id": "video", "file_name": "photo.png", "file_size": 100})
        self.creator.storage.upload.assert_not_called()
        self.assertEqual(self.sheets.links(), [OLD])
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "collecting")

    async def test_main_photo_cannot_mix_with_existing_workflows(self):
        with patch.object(add_media, "log_product_error"):
            await self.send("/add_product")
            await self.send(identifier=2, **self.main_photo_fields())
            self.assertIsNone(self.service.store.get(ADMIN_ID))
            await self.send("/cancel", identifier=3)
            await self.send("/add_media 125", identifier=4)
            token = self.service.current(ADMIN_ID)["token"]
            await self.send(identifier=5, **self.main_photo_fields())
            self.assertEqual(self.service.current(ADMIN_ID)["token"], token)
            self.assertEqual(self.service.current(ADMIN_ID)["media"], [])
        self.creator.storage.upload.assert_not_called()

    async def test_main_photo_command_then_photo_saves_automatically(self):
        self.sheets.values[1][HEADERS.index("Фото")] += "\nhttps://test/old.mp4"
        await self.send("/main_photo 125")
        draft = self.service.current(ADMIN_ID)
        self.assertEqual(draft["mode"], "main_photo")
        self.assertEqual(draft["stage"], "collecting")
        self.assertEqual(draft["media"], [])
        self.creator.storage.upload.assert_not_called()
        prompt = self.bot.session.make_request.call_args.args[1]
        self.assertIn("Милан", prompt.text)
        self.assertIn("Пришлите одну фотографию", prompt.text)
        self.assertEqual([button.text for button in prompt.reply_markup.inline_keyboard[0]], ["Отмена"])
        fields = self.main_photo_fields()
        fields.pop("caption")
        with patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))):
            await self.send(identifier=2, **fields)
        result = self.service.store.get(ADMIN_ID)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["token"], draft["token"])
        self.assertEqual(self.sheets.links(), [result["media"][0]["url"], OLD, "https://test/old.mp4"])
        self.creator.storage.upload.assert_called_once()
        self.service.refresh.assert_awaited_once()

    async def test_main_photo_waiting_can_resume_after_restart_and_accept_document(self):
        await self.send("/main_photo 125")
        token = self.service.current(ADMIN_ID)["token"]
        self.service = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(self.service.store.path),
                                     lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.dp["media_addition"] = self.service
        await self.send("/main_photo", identifier=2)
        self.assertEqual(self.service.current(ADMIN_ID)["token"], token)
        with patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))):
            await self.send(identifier=3, document={"file_id": "photo", "file_unique_id": "photo",
                            "file_name": "photo.png", "file_size": 100})
        result = self.service.store.get(ADMIN_ID)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["token"], token)
        self.assertEqual(self.sheets.links(), [result["media"][0]["url"], OLD])

    async def test_main_photo_cancel_before_photo(self):
        await self.send("/main_photo 125")
        await self.send("/cancel", identifier=2)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.sheets.links(), [OLD])
        self.creator.storage.upload.assert_not_called()
        self.assertEqual(self.sheets.writes, [])

    async def test_main_photo_waiting_rejects_video_album_and_accepts_single_photo(self):
        await self.send("/main_photo 125")
        fields = self.main_photo_fields()
        fields.pop("caption")
        with patch.object(add_media, "log_product_error"):
            await self.send(identifier=2, media_group_id="album", **fields)
            await self.send(identifier=3, video={"file_id": "video", "file_unique_id": "video",
                            "width": 20, "height": 20, "duration": 1})
        self.assertEqual(self.service.current(ADMIN_ID)["media"], [])
        self.creator.storage.upload.assert_not_called()
        with patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))):
            await self.send(identifier=4, **fields)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "complete")

    async def test_main_photo_command_then_photo_lost_commit_can_retry(self):
        await self.send("/main_photo 125")
        fields = self.main_photo_fields()
        fields.pop("caption")
        self.sheets.lose_response = True
        with (patch.object(Bot, "download", new=AsyncMock(side_effect=lambda file_id, destination: destination.write(photo()))),
              patch.object(add_media, "log_product_error")):
            await self.send(identifier=2, **fields)
            draft = self.service.current(ADMIN_ID)
            self.assertEqual(draft["stage"], "saving")
            await self.press(add_media.keyboard(draft).inline_keyboard[0][0].callback_data)
        result = self.service.store.get(ADMIN_ID)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(self.sheets.links(), [result["media"][0]["url"], OLD])
        self.assertEqual(len(self.sheets.writes), 1)
        self.creator.storage.upload.assert_called_once()

    async def test_main_photo_waiting_does_not_switch_id_or_mix_workflows(self):
        await self.send("/main_photo 125")
        token = self.service.current(ADMIN_ID)["token"]
        with patch.object(add_media, "log_product_error"):
            await self.send("/main_photo 999", identifier=2)
            await self.send("/add_media 125", identifier=3)
            await self.send("/add_product", identifier=4)
        self.assertEqual(self.service.current(ADMIN_ID)["token"], token)
        self.assertEqual(self.service.current(ADMIN_ID)["identifier"], "125")
        self.assertEqual(self.service.current(ADMIN_ID)["mode"], "main_photo")
        self.assertIsNone(self.creator.store.get(ADMIN_ID))
        self.creator.storage.upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
