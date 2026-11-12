"""Общий кеш карточки/галереи и адресный сброс после изменений каталога."""
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMediaGroup
from aiogram.types import BufferedInputFile

from services import catalog
from services.product_card_media import send_card_media
from services.product_detail_media import send_detail_media
from services.telegram_media_cache import TelegramMediaCache, invalidate_removed_media


def sent(file_id, video=False):
    media = SimpleNamespace(file_id=file_id)
    return SimpleNamespace(photo=[] if video else [media], video=media if video else None)


class MediaCacheLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "media.db"
        self.now = 100.0
        self.cache = TelegramMediaCache(self.path, clock=lambda: self.now)
        cache_patch = patch("services.telegram_media_cache._cache", self.cache)
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        self.a, self.b, self.c = ("https://test/a.jpg", "https://test/b.mp4", "https://test/c.jpg")
        self.target = SimpleNamespace(bot=SimpleNamespace(id=123), answer_photo=AsyncMock(),
                                      answer_video=AsyncMock(), answer_media_group=AsyncMock())

    async def test_details_share_card_cache_and_download_only_added_files(self):
        self.target.answer_media_group.return_value = [sent("a"), sent("b", video=True)]
        await send_card_media(self.target, {"Фото": self.a + "\n" + self.b}, "Описание", None)
        self.target.answer_media_group.return_value = [sent("a"), sent("b", video=True), sent("c")]
        self.now += 119 * 3600
        with patch("services.product_detail_media.download_photos", AsyncMock(return_value=[b"photo"])) as download:
            failed = await send_detail_media(self.target, {"Фото": "\n".join([self.a, self.b, self.c])})
        self.assertEqual(failed, [])
        download.assert_awaited_once_with([self.c])
        items = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.media for item in items[:2]], ["a", "b"])
        self.assertEqual([item.type for item in items], ["photo", "video", "photo"])
        self.assertIsInstance(items[2].media, BufferedInputFile)
        self.assertEqual(items[2].media.data, b"photo")
        self.target.answer_media_group.return_value = [sent("c"), sent("a"), sent("b", video=True)]
        with patch("services.product_card_media.download_photos", AsyncMock()) as card_download, patch(
                "services.product_detail_media.download_photos", AsyncMock()) as detail_download:
            product = {"Фото": "\n".join([self.c, self.a, self.b])}
            await send_card_media(self.target, product, "Другая цена", None)
            await send_detail_media(self.target, product)
        card_download.assert_not_awaited()
        detail_download.assert_not_awaited()
        self.assertEqual([item.media for item in self.target.answer_media_group.call_args.kwargs["media"]],
                         ["c", "a", "b"])
        self.now += 3600
        self.assertEqual(self.cache.get(123, [self.a, self.b, self.c]), {self.c: ("c", False)})

    async def test_details_recover_one_invalid_video_id_without_redownloading_photo(self):
        self.cache.remember(123, [(self.a, "a", False), (self.b, "bad", True)])
        error = TelegramBadRequest(method=SendMediaGroup(chat_id=1, media=[]), message="wrong file id")
        self.target.answer_media_group.side_effect = error
        self.target.answer_photo.return_value = sent("a")
        self.target.answer_video.side_effect = [error, sent("new-video", video=True)]
        with patch("services.product_detail_media.download_photos", AsyncMock(
                return_value=[b"\x00\x00\x00\x14ftypisom"])) as download:
            self.assertEqual(await send_detail_media(self.target, {"Фото": self.a + "\n" + self.b}), [])
        download.assert_awaited_once_with([self.b])
        self.target.answer_photo.assert_awaited_once_with(photo="a")
        self.assertEqual(self.cache.get(123, [self.a, self.b]),
                         {self.a: ("a", False), self.b: ("new-video", True)})

    async def test_details_timeout_keeps_cache_without_repeating_delivery(self):
        self.cache.remember(123, [(self.a, "a", False), (self.b, "b", True)])
        self.target.answer_media_group.side_effect = TimeoutError()
        with patch("services.product_detail_media.download_photos", AsyncMock()) as download:
            self.assertEqual(await send_detail_media(self.target, {"Фото": self.a + "\n" + self.b}), [1, 2])
        download.assert_not_awaited()
        self.target.answer_photo.assert_not_awaited()
        self.target.answer_video.assert_not_awaited()
        self.assertEqual(len(self.cache.get(123, [self.a, self.b])), 2)

    async def test_changed_sheet_links_are_invalidated_after_refresh_and_restart(self):
        self.cache.remember(123, [(self.a, "a", False), (self.b, "b", True)])
        before = pd.DataFrame([{"ID": "A", "Фото": self.a + "\n" + self.b, "Цена": 100}])
        questions = pd.DataFrame()
        with patch.object(catalog, "CATALOG_CACHE", None), patch.object(catalog, "QUESTIONS_CACHE", None), patch.object(
                catalog, "_catalog_listeners", []), patch("services.catalog.clear_cache"):
            catalog._install_sheets(before, questions)
            # Изменение цены, добавление файла и выбор главного фото не сбрасывают старые file_id.
            added = pd.DataFrame([{"ID": "A", "Фото": self.c + "\n" + self.b + "\n" + self.a, "Цена": 200}])
            catalog._install_sheets(added, questions)
            self.assertEqual(len(self.cache.get(123, [self.a, self.b])), 2)
            restarted = TelegramMediaCache(self.path, clock=lambda: self.now)
            with patch("services.telegram_media_cache._cache", restarted):
                replaced = pd.DataFrame([{"ID": "A", "Фото": self.b + "\n" + self.c, "Цена": 200}])
                catalog._install_sheets(replaced, questions)
            self.assertEqual(self.cache.get(123, [self.a, self.b]), {self.b: ("b", True)})

    async def test_shared_link_is_preserved_until_removed_from_all_products(self):
        self.cache.remember(123, [(self.a, "a", False), (self.b, "b", True)])
        self.cache.sync_catalog(pd.DataFrame([{"Фото": self.a}, {"Фото": self.a + "\n" + self.b}]))
        self.cache.sync_catalog(pd.DataFrame([{"Фото": self.b}, {"Фото": self.a}]))
        self.assertEqual(len(self.cache.get(123, [self.a, self.b])), 2)
        self.cache.sync_catalog(pd.DataFrame([{"Фото": self.b}]))
        self.assertEqual(self.cache.get(123, [self.a, self.b]), {self.b: ("b", True)})

    async def test_direct_delete_preserves_link_still_used_by_another_product(self):
        self.cache.remember(123, [(self.a, "a", False), (self.b, "b", True)])
        products = pd.DataFrame([{"ID": "A", "Фото": self.a + "\n" + self.b}, {"ID": "B", "Фото": self.a}])
        with patch.object(catalog, "CATALOG_CACHE", products):
            invalidate_removed_media([self.a, self.b], [], identifier="A")
        self.assertEqual(self.cache.get(123, [self.a, self.b]), {self.a: ("a", False)})

    async def test_cache_sync_retries_after_database_failure_on_unchanged_catalog(self):
        self.cache.remember(123, [(self.a, "a", False)])
        self.cache.sync_catalog(pd.DataFrame([{"Фото": self.a}]))
        after = pd.DataFrame([{"Фото": self.b}])
        sync = self.cache.sync_catalog
        attempts = []

        def unavailable_once(products):
            if not attempts:
                attempts.append(True)
                raise sqlite3.OperationalError("locked")
            sync(products)

        with patch.object(catalog, "CATALOG_CACHE", None), patch.object(catalog, "QUESTIONS_CACHE", None), patch.object(
                catalog, "_catalog_listeners", []), patch("services.catalog.clear_cache"), patch.object(
                self.cache, "sync_catalog", side_effect=unavailable_once):
            catalog._install_sheets(after, pd.DataFrame())
            self.assertIn(self.a, self.cache.get(123, [self.a]))
            catalog._install_sheets(after.copy(), pd.DataFrame())
        self.assertEqual(self.cache.get(123, [self.a]), {})

    async def test_invalid_extra_link_does_not_invalidate_other_links_in_same_cell(self):
        self.cache.remember(123, [(self.a, "a", False)])
        self.cache.sync_catalog(pd.DataFrame([{"Фото": self.a}]))
        self.cache.sync_catalog(pd.DataFrame([{"Фото": "invalid\n" + self.a}]))
        self.assertEqual(self.cache.get(123, [self.a]), {self.a: ("a", False)})

    async def test_cache_error_does_not_prevent_details_delivery(self):
        self.target.answer_photo.return_value = sent("a")
        with patch.object(self.cache, "get", side_effect=sqlite3.OperationalError("locked")), patch(
                "services.product_detail_media.download_photos", AsyncMock(return_value=[b"photo"])):
            self.assertEqual(await send_detail_media(self.target, {"Фото": self.a}), [])
        self.target.answer_photo.assert_awaited_once()

    async def test_invalid_single_photo_is_downloaded_once_and_reused_by_card(self):
        self.cache.remember(123, [(self.a, "bad", False)])
        error = TelegramBadRequest(method=SendMediaGroup(chat_id=1, media=[]), message="wrong file id")
        self.target.answer_photo.side_effect = [error, sent("fresh"), sent("fresh")]
        with patch("services.product_detail_media.download_photos", AsyncMock(return_value=[b"photo"])) as download:
            self.assertEqual(await send_detail_media(self.target, {"Фото": self.a}), [])
        download.assert_awaited_once_with([self.a])
        await send_card_media(self.target, {"Фото": self.a}, "Описание", None)
        self.assertEqual(self.target.answer_photo.call_args.kwargs["photo"], "fresh")
