"""Проверенные причины пустой выдачи и устойчивый кеш Telegram без сети."""
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMediaGroup

from services.product_card_media import send_card_media
from services.search_explanation import explain_empty_search, relaxed_query
from services.telegram_media_cache import TelegramMediaCache


class EmptySearchTests(unittest.TestCase):
    def setUp(self):
        self.catalog = pd.DataFrame([
            {"ID": "A", "Название": "Милан", "Категория": "Диван", "Цвет": "Белый", "Цена": 40000, "Показывать": "Да"},
            {"ID": "B", "Название": "Милан", "Категория": "Диван", "Цвет": "Серый", "Цена": 20000, "Показывать": "Да"},
            {"ID": "C", "Название": "Анна", "Категория": "Кухня", "Цвет": "Белый", "Цена": 10000, "Показывать": "Да"},
        ])

    def test_known_model_explains_conditions_and_does_not_change_query(self):
        query = {"name": "милан", "category": "диван", "color": "белый", "max_price": 30000}
        result = explain_empty_search(self.catalog, query)
        self.assertIn("есть в каталоге", result["text"])
        counts = {tuple(option["groups"]): option["count"] for option in result["options"]}
        self.assertEqual(counts[("color",)], 1)
        self.assertEqual(counts[("budget",)], 1)
        self.assertEqual(query, {"name": "милан", "category": "диван", "color": "белый", "max_price": 30000})
        relaxed = relaxed_query(query, ["color"])
        self.assertNotIn("color", relaxed)
        self.assertEqual(relaxed["max_price"], 30000)
        self.assertEqual(relaxed["name"], "милан")

    def test_two_conflicting_conditions_can_be_removed_together(self):
        query = {"name": "милан", "color": "красный", "max_price": 1000}
        result = explain_empty_search(self.catalog, query)
        self.assertEqual(result["options"][0]["groups"], ["color", "budget"])
        self.assertEqual(result["options"][0]["count"], 2)

    def test_missing_model_and_photo_never_offer_unrelated_products(self):
        for query in ({"name": "неттакоймодели", "max_price": 1}, {"photo": True, "max_price": 1}):
            result = explain_empty_search(self.catalog, query)
            self.assertEqual(result["options"], [])
        self.assertIn("не найдена", explain_empty_search(self.catalog, {"name": "неттакоймодели"})["text"])

    def test_counts_are_before_limit_and_hidden_products_are_excluded(self):
        rows = [dict(self.catalog.iloc[0], ID=str(i)) for i in range(50)]
        rows.append(dict(rows[0], ID="hidden", Показывать="Нет"))
        result = explain_empty_search(pd.DataFrame(rows), {"name": "милан", "max_price": 1})
        self.assertEqual(result["options"][0]["count"], 50)

    def test_dimension_removal_preserves_model_category_and_color(self):
        query = {"name": "милан", "category": "диван", "color": "серый", "max_width_cm": 100,
                 "min_length_cm": 200, "dimension_pair": {"mode": "max"}, "corner_size_mode": "max"}
        relaxed = relaxed_query(query, ["dimensions"])
        self.assertEqual(relaxed, {"name": "милан", "category": "диван", "color": "серый"})

    def test_unavailable_catalog_does_not_propose_relaxation(self):
        self.assertEqual(explain_empty_search(None, {"color": "белый"})["options"], [])


class TelegramCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "media.db"
        self.now = 100.0
        self.cache = TelegramMediaCache(self.path, ttl=10, clock=lambda: self.now)
        self.addCleanup(patch.stopall)
        patch("services.telegram_media_cache._cache", self.cache).start()
        self.urls = ["https://example.test/a.jpg", "https://example.test/b.jpg"]
        self.product = {"Фото": "\n".join(self.urls)}
        self.messages = [SimpleNamespace(photo=[SimpleNamespace(file_id=f"file-{i}")], video=None) for i in range(2)]
        self.target = SimpleNamespace(bot=SimpleNamespace(id=123),
            answer_media_group=AsyncMock(return_value=self.messages), answer_photo=AsyncMock(), answer_video=AsyncMock())

    async def test_second_album_reuses_file_ids_with_new_caption(self):
        await send_card_media(self.target, self.product, "Цена 100", None)
        first = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.media for item in first], self.urls)
        await send_card_media(self.target, self.product, "Цена 200", None)
        second = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.media for item in second], ["file-0", "file-1"])
        self.assertEqual(second[0].caption, "Цена 200")
        self.assertIsNone(second[1].caption)

    async def test_cache_survives_restart_and_is_separate_for_each_bot(self):
        await send_card_media(self.target, self.product, "Товар", None)
        restarted = TelegramMediaCache(self.path, ttl=10, clock=lambda: self.now)
        self.assertEqual(restarted.get(123, self.urls)[self.urls[0]][0], "file-0")
        self.assertEqual(restarted.get(456, self.urls), {})

    async def test_rejected_album_preserves_valid_ids_and_reloads_only_rejected_file(self):
        await send_card_media(self.target, self.product, "Товар", None)
        self.target.answer_media_group.reset_mock()
        error = TelegramBadRequest(method=SendMediaGroup(chat_id=1, media=[]), message="wrong file id")
        self.target.answer_media_group.side_effect = error
        replacement = SimpleNamespace(photo=[SimpleNamespace(file_id="replacement")], video=None)
        self.target.answer_photo.side_effect = [self.messages[0], error, replacement]
        with patch("services.product_card_media.download_photos", new=AsyncMock(return_value=[b"photo"])) as download:
            await send_card_media(self.target, self.product, "Товар", None)
        self.assertEqual(self.target.answer_media_group.await_count, 1)
        download.assert_awaited_once_with([self.urls[1]])
        self.assertEqual(self.cache.get(123, self.urls), {
            self.urls[0]: ("file-0", False), self.urls[1]: ("replacement", False)})

    async def test_timeout_does_not_duplicate_cached_album(self):
        await send_card_media(self.target, self.product, "Товар", None)
        self.target.answer_media_group.reset_mock()
        self.target.answer_media_group.side_effect = TimeoutError()
        self.assertEqual(await send_card_media(self.target, self.product, "Товар", None), [])
        self.target.answer_media_group.assert_awaited_once()
        self.assertEqual(len(self.cache.get(123, self.urls)), 2)

    async def test_url_change_and_expiry_force_fresh_source(self):
        await send_card_media(self.target, self.product, "Товар", None)
        changed = {"Фото": self.urls[0] + "\nhttps://example.test/new.jpg"}
        await send_card_media(self.target, changed, "Товар", None)
        self.assertEqual([m.media for m in self.target.answer_media_group.call_args.kwargs["media"]],
                         ["file-0", "https://example.test/new.jpg"])
        self.now = 109
        await send_card_media(self.target, self.product, "Товар", None)
        self.now = 111
        await send_card_media(self.target, self.product, "Товар", None)
        self.assertEqual([m.media for m in self.target.answer_media_group.call_args.kwargs["media"]], self.urls)

    async def test_cache_failure_does_not_prevent_delivery(self):
        with patch.object(self.cache, "get", side_effect=sqlite3.OperationalError("locked")):
            sent = await send_card_media(self.target, self.product, "Товар", None)
        self.assertEqual(sent, self.messages)

    async def test_single_video_and_photo_use_correct_cached_type(self):
        for video in (False, True):
            media = SimpleNamespace(file_id="video-id" if video else "photo-id")
            message = SimpleNamespace(photo=[] if video else [media], video=media if video else None)
            sender = self.target.answer_video if video else self.target.answer_photo
            sender.return_value = message
            url = "https://example.test/single." + ("mp4" if video else "jpg")
            await send_card_media(self.target, {"Фото": url}, "Один", None)
            await send_card_media(self.target, {"Фото": url}, "Один", None)
            self.assertEqual(sender.call_args.kwargs["video" if video else "photo"], media.file_id)
