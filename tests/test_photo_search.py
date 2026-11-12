"""Офлайн-проверки индекса, очереди и сценариев Telegram. Без внешних API."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.types import Message, Update, User
import numpy as np
import pandas as pd
from PIL import Image

from config import ADMIN_ID, ITEM_MENU_PHOTO_SEARCH, ITEM_MENU_SEARCH
from handlers import dialog, menu, photo_search, start
from keyboards.main_menu import ID_SEARCH, NAME_SEARCH, main_menu
from services import catalog, conversation
from services.photo_index import PhotoIndex, PhotoRecord, catalog_photos, normalized_vector
from services.photo_search import PhotoSearch, PhotoIndexNotReady, PhotoSearchBusy, PhotoSearchUnavailable
from services.photo_worker import InvalidPhoto, MAX_IMAGE_BYTES, read_image
from services.product_creation import ProductCreation


URL = "https://example.test/a.jpg"


def product(identifier="A", photo=URL, **kwargs):
    return {"ID": identifier, "Название": identifier, "Фото": photo,
            "Показывать": "Да", "Цена": 100, **kwargs}


def record(identifier, url=URL, vector=(1, 0), digest="hash", checked=0):
    value = normalized_vector(vector)
    return PhotoRecord(identifier.casefold(), url, digest, value.tobytes(), value.size, checked)


def image_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(stream, format="JPEG")
    return stream.getvalue()


class PhotoIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "photos.db"
        self.index = PhotoIndex(self.path, "model/revision/v1")

    def test_dropbox_links_all_photos_and_video_exclusion(self):
        dropbox = "https://www.dropbox.com/scl/fi/test/a.jpg?rlkey=key&dl=0"
        data = pd.DataFrame([product(photo=dropbox + "\n" + URL + "\n" + URL + "\nhttps://test/v.mp4\ninvalid")])
        products, targets = catalog_photos(data)
        self.assertEqual(set(products), {"a"})
        self.assertEqual(targets, {("a", URL), ("a", "https://www.dropbox.com/scl/fi/test/a.jpg?rlkey=key&raw=1")})

    def test_hidden_ambiguous_and_blank_ids_are_excluded(self):
        data = pd.DataFrame([product("A"), product("a"), product("B", **{"Показывать": "Нет"}),
                             product(""), product("C")])
        self.assertEqual(set(catalog_photos(data)[0]), {"c"})

    def test_maximum_per_product_threshold_and_current_price(self):
        self.index.replace([record("A", vector=(0, 1)), record("A", "https://test/second.jpg"),
                            record("B", vector=(0.8, 0.6)), record("C", vector=(-1, 0))], 123)
        data = pd.DataFrame([product("A", URL + "\nhttps://test/second.jpg", Цена=700), product("B"), product("C")])
        found = self.index.search([1, 0], data, 10, 0.7, max_score_drop=0.25)
        self.assertEqual([p["ID"] for p in found], ["A", "B"])
        self.assertEqual(found[0]["Цена"], 700)
        self.assertNotIn("score", found[0])

    def test_clear_winner_excludes_nine_weaker_products_and_logs_candidates(self):
        values = [("A", 0.96)] + [(f"B{i}", 0.79 - i * 0.01) for i in range(9)]
        self.index.replace([record(key, vector=(score, np.sqrt(1 - score ** 2)))
                            for key, score in values], 123)
        data = pd.DataFrame([product(key) for key, _ in values])
        with self.assertLogs("services.photo_index", level="INFO") as logs:
            found = self.index.search([1, 0], data, 10, 0.65)
        self.assertEqual([p["ID"] for p in found], ["A"])
        self.assertIn("0.79", logs.output[0])
        self.assertIn("итоговый порог=0.9100", logs.output[0])
        self.assertNotIn(URL, logs.output[0])
        self.assertEqual(self.index.status()["photos"], 10)

    def test_close_variants_and_inclusive_score_gap_are_preserved(self):
        values = [("A", 0.96), ("B", 0.93), ("C", 0.91), ("D", 0.909)]
        self.index.replace([record(key, vector=(score, np.sqrt(1 - score ** 2)))
                            for key, score in values], 123)
        data = pd.DataFrame([product(key) for key, _ in values])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, 10, 0.65)], ["A", "B", "C"])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, 10, 0.65, max_score_drop=0)], ["A"])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, 10, 0.65, max_score_drop=0.1)],
                         ["A", "B", "C", "D"])

    def test_relative_gap_does_not_relax_absolute_minimum(self):
        values = [("A", 0.64), ("B", 0.63)]
        self.index.replace([record(key, vector=(score, np.sqrt(1 - score ** 2)))
                            for key, score in values], 123)
        self.assertEqual(self.index.search([1, 0], pd.DataFrame([product(key) for key, _ in values]), 10, 0.65), [])

    def test_hidden_best_match_does_not_raise_threshold_for_visible_products(self):
        self.index.replace([record("hidden"), record("A", vector=(0.8, 0.6))], 123)
        data = pd.DataFrame([product("hidden", **{"Показывать": "Нет"}), product("A")])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, 10, 0.65)], ["A"])

    def test_removed_links_hidden_products_and_changed_model_do_not_match(self):
        self.index.replace([record("A"), record("B")], 123)
        data = pd.DataFrame([product("A", "https://test/new.jpg"), product("B", **{"Показывать": "Нет"})])
        self.assertEqual(self.index.search([1, 0], data, 10, 0), [])
        other = PhotoIndex(self.path, "other-model/v2")
        self.assertEqual(other.status()["photos"], 0)
        self.assertEqual(other.search([1, 0], pd.DataFrame([product()]), 10, 0), [])

    def test_persistence_replace_rollback_and_old_profile_survives(self):
        self.index.replace([record("A")], 123)
        with self.assertRaises(Exception):
            self.index.replace([record("B"), record("B")], 456)
        reopened = PhotoIndex(self.path, self.index.profile)
        self.assertEqual(reopened.status(), {"photos": 1, "products": 1, "updated_at": 123})
        self.assertEqual(set(reopened.records()), {("a", URL)})
        other = PhotoIndex(self.path, "v2")
        other.replace([], 789)
        self.assertEqual(reopened.status()["photos"], 1)

    def test_optional_index_limit_stable_sort_and_dimension_mismatch(self):
        ids = [str(i).zfill(2) for i in range(20)]
        self.index.replace([record(i) for i in reversed(ids)] + [record("bad", vector=(1, 0, 0))], 123)
        data = pd.DataFrame([product(i) for i in ids + ["bad"]])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, 10, 0.6)], ids[:10])
        self.assertEqual([p["ID"] for p in self.index.search([1, 0], data, threshold=0.6)], ids)

    def test_empty_invalid_vectors_and_no_matches(self):
        for value in ([], [0, 0], [float("nan"), 1], [[1, 2]]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalized_vector(value)
        self.index.replace([record("A", vector=(0, 1))], 123)
        self.assertEqual(self.index.search([1, 0], pd.DataFrame([product()]), 10, 0.65), [])


class PhotoImageTests(unittest.TestCase):
    def test_valid_image_is_rgb_and_invalid_files_rejected(self):
        image = read_image(image_bytes())
        self.assertEqual((image.mode, image.size), ("RGB", (40, 30)))
        image.close()
        for data in (b"", b"not an image", b"\0\0\0\x14ftypisom"):
            with self.subTest(data=data), self.assertRaises(InvalidPhoto):
                read_image(data)

    def test_resolution_and_buffer_limits(self):
        with patch("services.photo_worker.MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(InvalidPhoto):
                read_image(image_bytes())
        with photo_search.LimitedPhotoBuffer() as stream:
            with patch("handlers.photo_search.MAX_IMAGE_BYTES", 3):
                stream.write(b"12")
                with self.assertRaises(InvalidPhoto):
                    stream.write(b"34")


class PhotoServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_product_downloads_only_current_main_photo_when_not_indexed(self):
        self.data = pd.DataFrame([product("A", "https://example.test/new.jpg"), product("B")])
        self.index.replace([record("A"), record("B", vector=(0.8, 0.6))], 123)
        found = await self.service.search_product(self.data.iloc[0].to_dict())
        self.assertEqual([p["ID"] for p in found], ["B"])
        self.download.assert_awaited_once_with("https://example.test/new.jpg")
        self.encoder.encode.assert_awaited_once()

    async def test_search_product_obeys_queue_limit(self):
        self.service.active_queries = self.service.queue_size
        with self.assertRaises(PhotoSearchBusy):
            await self.service.search_product(product())
        self.download.assert_not_awaited()

    async def test_search_product_uses_main_photo_index_and_excludes_self_before_cutoff(self):
        self.data = pd.DataFrame([product("A", Категория="Диван"), product("B", Категория="Диван")])
        self.index.replace([record("A"), record("B", vector=(0.8, 0.6))], 123)
        found = await self.service.search_product(self.data.iloc[0].to_dict(), params={"category": "диван"})
        self.assertEqual([p["ID"] for p in found], ["B"])
        self.download.assert_not_awaited()
        self.encoder.encode.assert_not_awaited()
        self.assertEqual(self.service.active_queries, 0)

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.index = PhotoIndex(Path(self.temp.name) / "photos.db", "v1")
        self.encoder = SimpleNamespace(encode=AsyncMock(return_value=np.array([1, 0])), close=Mock())
        self.data = pd.DataFrame([product()])
        self.download = AsyncMock(return_value=b"image")
        self.service = PhotoSearch(self.index, self.encoder, lambda: self.data, downloader=self.download)
        # Запускаем только очередь; сверку вызываем явно, чтобы тесты не зависели от таймеров.
        self.service.tasks = [asyncio.create_task(self.service._work_loop())]

    async def asyncTearDown(self):
        await self.service.close()

    async def test_sync_reuses_vectors_and_hashes_then_rechecks_content(self):
        await self.service.sync(self.data)
        self.assertEqual(self.encoder.encode.await_count, 1)
        await self.service.sync(self.data)
        self.assertEqual(self.download.await_count, 1)
        await self.service.sync(self.data, force=True)
        self.assertEqual(self.download.await_count, 2)
        self.assertEqual(self.encoder.encode.await_count, 1)
        self.download.return_value = b"new-image"
        await self.service.sync(self.data, force=True)
        self.assertEqual(self.encoder.encode.await_count, 2)

    async def test_duplicate_content_multiple_views_and_video_not_encoded(self):
        data = pd.DataFrame([product("A", URL + "\nhttps://test/second.jpg\nhttps://test/video"), product("B")])
        self.download.side_effect = lambda url: None if url.endswith("video") else b"same"
        await self.service.sync(data)
        self.assertEqual(self.encoder.encode.await_count, 1)
        self.assertEqual(self.index.status()["photos"], 3)
        self.assertEqual(len(self.index.records()), 4)

    async def test_download_failure_preserves_previous_photo_but_deletion_removes(self):
        await self.service.sync(self.data)
        self.download.side_effect = aiohttp.ClientConnectionError("secret url must not be logged")
        await self.service.sync(self.data, force=True)
        self.assertEqual(self.index.status()["photos"], 1)
        self.assertEqual(self.service.progress["failed"], 1)
        await self.service.sync(pd.DataFrame([product(photo="")]), force=True)
        self.assertEqual(self.index.status()["photos"], 0)

    async def test_model_failure_preserves_complete_snapshot_and_invalid_media_is_skipped(self):
        await self.service.sync(self.data)
        self.download.return_value = b"new"
        self.encoder.encode.side_effect = PhotoSearchUnavailable("model error")
        with self.assertRaises(PhotoSearchUnavailable):
            await self.service.sync(self.data, force=True)
        self.assertEqual(self.index.status()["photos"], 1)
        self.encoder.encode.side_effect = InvalidPhoto("invalid")
        await self.service.sync(self.data, force=True)
        self.assertEqual(self.index.status()["photos"], 0)

    async def test_search_uses_latest_catalog_after_inference(self):
        await self.service.sync(self.data)
        async def encode(_):
            self.data = pd.DataFrame([product(Цена=999)])
            return [1, 0]
        self.encoder.encode.side_effect = encode
        self.assertEqual((await self.service.search(b"query"))[0]["Цена"], 999)

    async def test_service_passes_configurable_gap_without_changing_index(self):
        self.index.replace([record("A"), record("B", vector=(0.8, 0.6))], 123)
        self.data = pd.DataFrame([product("A"), product("B")])
        self.assertEqual([p["ID"] for p in await self.service.search(b"query")], ["A"])
        self.service.max_score_drop = 0.25
        self.assertEqual([p["ID"] for p in await self.service.search(b"query")], ["A", "B"])
        self.assertEqual(self.index.status()["updated_at"], 123)

    async def test_service_returns_all_matching_products_beyond_ten(self):
        ids = [str(i).zfill(2) for i in range(24)]
        self.index.replace([record(key) for key in ids] + [record("weak", vector=(0.8, 0.6))], 123)
        self.data = pd.DataFrame([product(key) for key in ids + ["weak"]])
        with patch("services.card_settings._search_limit", 2):
            self.assertEqual([p["ID"] for p in await self.service.search(b"query")], ids)

    async def test_queue_capacity_empty_index_and_shutdown(self):
        with self.assertRaises(PhotoIndexNotReady):
            await self.service.search(b"query")
        self.assertEqual(self.service.active_queries, 0)
        self.service.active_queries = self.service.queue_size
        with self.assertRaises(PhotoSearchBusy):
            await self.service.search(b"query")
        self.service.active_queries = 0
        await self.service.close()
        with self.assertRaises(PhotoSearchUnavailable):
            await self.service.search(b"query")

    async def test_search_priority_over_waiting_index_jobs(self):
        for task in self.service.tasks:
            task.cancel()
        await asyncio.gather(*self.service.tasks, return_exceptions=True)
        index_job = asyncio.create_task(self.service._embed(b"index", 10))
        query_job = asyncio.create_task(self.service._embed(b"query", 0))
        await asyncio.sleep(0)
        self.service.tasks = [asyncio.create_task(self.service._work_loop())]
        await asyncio.gather(index_job, query_job)
        self.assertEqual([call.args[0] for call in self.encoder.encode.await_args_list], [b"query", b"index"])

    async def test_catalog_listener_notifies_only_on_change_and_can_be_removed(self):
        listener = Mock()
        with patch.object(catalog, "CATALOG_CACHE", self.data), patch.object(catalog, "QUESTIONS_CACHE", pd.DataFrame()):
            catalog.add_catalog_listener(listener)
            try:
                catalog._install_sheets(self.data.copy(), pd.DataFrame())
                listener.assert_not_called()
                catalog._install_sheets(pd.DataFrame([product("B")]), pd.DataFrame())
                listener.assert_called_once()
            finally:
                catalog.remove_catalog_listener(listener)

    async def test_new_product_refreshes_catalog_without_rolling_back_saved_row(self):
        refresh = AsyncMock()
        store = Mock()
        creator = ProductCreation(Mock(), Mock(), store, refresh=refresh)
        draft = {"stage": "saving"}
        await creator.finish(1, draft)
        refresh.assert_awaited_once()
        self.assertEqual(draft["stage"], "complete")
        refresh.side_effect = RuntimeError("offline")
        await creator.finish(1, draft)
        self.assertEqual(draft["stage"], "complete")


class PhotoJourneys(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.dp = Dispatcher()
        cls.dp.include_routers(start.router, menu.router, photo_search.router, dialog.router)

    @classmethod
    def tearDownClass(cls):
        for router in (start.router, menu.router, photo_search.router, dialog.router):
            router._parent_router = None
        cls.dp.sub_routers.clear()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        conversation.SESSIONS.clear()
        self.addCleanup(conversation.SESSIONS.clear)
        self.products = pd.DataFrame([product("A", ""), product("B", "")])
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.products))
        self.stack.enter_context(patch.object(catalog, "QUESTIONS_CACHE", pd.DataFrame()))
        self.stack.enter_context(patch.object(catalog, "_fetch_sheets", side_effect=AssertionError("Network forbidden")))
        self.bot = Bot("123456:offline-test-token")
        self.bot._me = User(id=123456, is_bot=True, first_name="Offline", username="offline_bot")
        self.calls = []
        self.counter = 0
        self.last_card = 0
        self.service = SimpleNamespace(search=AsyncMock(return_value=self.products.to_dict("records")),
                                       request_sync=Mock(), status=AsyncMock(return_value={
                                           "photos": 2, "products": 2, "updated_at": None,
                                           "indexing": False, "queued": False, "error": None,
                                           "progress": {"done": 2, "total": 2, "failed": 0}}))
        self.dp["photo_search"] = self.service
        self.stack.enter_context(patch.object(self.bot.session, "make_request", new=AsyncMock(side_effect=self.transport)))
        async def download(file_id, destination):
            destination.write(image_bytes())
        self.stack.enter_context(patch.object(self.bot, "download", new=AsyncMock(side_effect=download)))

    async def asyncTearDown(self):
        await self.bot.session.close()

    async def transport(self, bot, method, **kwargs):
        self.calls.append(method)
        if method.__api_method__ in ("sendMessage", "sendPhoto"):
            self.counter += 1
            if getattr(getattr(method, "reply_markup", None), "inline_keyboard", None):
                self.last_card = self.counter
            return Message(message_id=self.counter, date=datetime.now(timezone.utc),
                           chat={"id": method.chat_id, "type": "private"}, from_user=self.bot._me,
                           text=getattr(method, "text", None)).as_(bot)
        return True

    async def send(self, text=None, user=1, chat_type="private", **extra):
        self.counter += 1
        message = {"message_id": self.counter, "date": datetime.now(timezone.utc),
                   "chat": {"id": user, "type": chat_type},
                   "from_user": {"id": user, "is_bot": False, "first_name": "Customer"}, **extra}
        if text is not None:
            message["text"] = text
            if text.startswith("/"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        return await self.dp.feed_update(self.bot, Update(update_id=self.counter, message=message))

    async def click(self, data):
        self.counter += 1
        return await self.dp.feed_update(self.bot, Update(update_id=self.counter, callback_query={
            "id": str(self.counter), "chat_instance": "offline", "data": data,
            "from_user": {"id": 1, "is_bot": False, "first_name": "Customer"},
            "message": {"message_id": self.last_card, "date": datetime.now(timezone.utc),
                        "chat": {"id": 1, "type": "private"}, "from_user": self.bot._me}}))

    async def send_photo(self, **extra):
        await self.send(photo=[{"file_id": "photo", "file_unique_id": "photo", "width": 40,
                               "height": 30, "file_size": 100}], **extra)

    def texts(self):
        return [call.text for call in self.calls if call.__api_method__ == "sendMessage"]

    async def test_photo_menu_search_cards_pagination_and_second_query(self):
        self.assertIn(ITEM_MENU_SEARCH, [b.text for row in main_menu.keyboard for b in row])
        await self.send(ITEM_MENU_SEARCH)
        await self.send_photo()
        self.service.search.assert_awaited_once()
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["A", "B"])
        self.assertTrue(any("Нашёл 2" in t and "По фотографии" in t for t in self.texts()))
        self.assertFalse(any("%" in t for t in self.texts()))
        await self.click("product:next:0")
        self.assertEqual(conversation.get_search_index(1), 1)
        await self.send_photo()
        self.assertEqual(self.service.search.await_count, 2)

    async def test_all_photo_results_are_available_when_parameter_search_limit_is_small(self):
        self.products = pd.DataFrame([product(str(i).zfill(2), "") for i in range(23)])
        catalog.CATALOG_CACHE = self.products
        self.service.search.return_value = self.products.to_dict("records")
        with patch("services.card_settings._search_limit", 2):
            await self.send(ITEM_MENU_PHOTO_SEARCH)
            await self.send_photo()
        self.assertEqual(len(conversation.get_search_results(1)), 23)
        self.assertTrue(any("Нашёл 23" in text for text in self.texts()))
        await self.click("product:prev:0")
        self.assertEqual(conversation.get_search_index(1), 22)

    async def test_text_video_album_and_oversized_files_do_not_search(self):
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        await self.send("обычный текст")
        await self.send(video={"file_id": "v", "file_unique_id": "v", "width": 40, "height": 30, "duration": 1})
        await self.send_photo(media_group_id="album")
        await self.send(document={"file_id": "big", "file_unique_id": "big", "mime_type": "image/jpeg",
                                  "file_size": MAX_IMAGE_BYTES + 1})
        self.service.search.assert_not_awaited()

    async def test_document_no_results_and_mode_navigation(self):
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        self.service.search.return_value = []
        await self.send(document={"file_id": "doc", "file_unique_id": "doc", "mime_type": "image/png", "file_size": 100})
        self.assertTrue(any("товаров не найдено" in t for t in self.texts()))
        self.assertEqual(conversation.get_search_results(1), [])
        await self.send(ID_SEARCH)
        self.assertEqual(conversation.get_session(1)["search_mode"], "id")
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        await self.send("🏠 Главное меню")
        self.assertNotIn("search_mode", conversation.get_session(1))

    async def test_photo_without_mode_and_document_search_automatically(self):
        await self.send_photo()
        self.service.search.assert_awaited_once()
        self.service.search.reset_mock()
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        await self.send(document={"file_id": "doc", "file_unique_id": "doc", "file_name": "furniture.JPG",
                                  "mime_type": "application/octet-stream", "file_size": 100})
        self.service.search.assert_awaited_once()

    async def test_errors_have_user_response_and_release_busy_flag(self):
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        for error in (PhotoIndexNotReady(), PhotoSearchBusy(), InvalidPhoto("Нужна фотография"),
                      PhotoSearchUnavailable(), RuntimeError()):
            with self.subTest(error=type(error).__name__):
                self.service.search.side_effect = error
                await self.send_photo()
                self.assertFalse(conversation.get_session(1)["photo_busy"])
                self.assertEqual(conversation.get_search_results(1), [])

    async def test_stale_request_after_main_menu_does_not_send_cards(self):
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        entered, release = asyncio.Event(), asyncio.Event()
        async def search(_):
            entered.set()
            await release.wait()
            return self.products.to_dict("records")
        self.service.search.side_effect = search
        task = asyncio.create_task(self.send_photo())
        await entered.wait()
        await self.send("🏠 Главное меню")
        release.set()
        await task
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertEqual(self.last_card, 0)

    async def test_concurrent_photo_rejected_and_hidden_result_filtered(self):
        await self.send(ITEM_MENU_PHOTO_SEARCH)
        conversation.get_session(1)["photo_busy"] = True
        await self.send_photo()
        self.service.search.assert_not_awaited()
        conversation.get_session(1)["photo_busy"] = False
        self.products.loc[0, "Показывать"] = "Нет"
        await self.send_photo()
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["B"])

    async def test_admin_commands_and_group_restrictions(self):
        await self.send("/reindex_photos")
        self.service.request_sync.assert_not_called()
        await self.send("/reindex_photos", user=ADMIN_ID)
        self.service.request_sync.assert_called_once_with(force=True)
        await self.send("/photo_index_status", user=ADMIN_ID)
        self.service.status.assert_awaited_once()
        await self.send(ITEM_MENU_PHOTO_SEARCH, chat_type="group")
        self.assertIsNone(conversation.get_session(1))
