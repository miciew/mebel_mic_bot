"""Альбом карточки: подпись, лимиты и безопасные отказы Telegram без сети."""
from html import unescape
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMediaGroup
from aiogram.types import BufferedInputFile

from services.product_card_media import card_caption, card_media_urls, send_card_media


def product(count=2):
    return {"Фото": "\n".join(f"https://example.test/{index}.jpg" for index in range(count))}


def rejected():
    return TelegramBadRequest(method=SendMediaGroup(chat_id=1, media=[]), message="bad media")


class CardCaptionTests(unittest.TestCase):
    def visible(self, text):
        return unescape(re.sub(r"</?b>", "", text))

    def test_short_caption_and_escaped_characters_are_preserved(self):
        text = "<b>Название:</b> А &amp; Б\n💰 <b>72 000 руб</b>"
        self.assertEqual(card_caption(text), text)
        # Лимит применяется после разбора HTML, а не к длине &amp;.
        text = "<b>Название:</b> " + "&amp;" * 900
        self.assertEqual(card_caption(text), text)

    def test_long_caption_keeps_identifier_name_price_and_valid_html(self):
        text = ("<b>Артикул:</b> #MIC00077\n<b>Название:</b> Орлеан\n"
                + "<b>Цвет:</b> " + "хаки &amp; серый 🎨 " * 100
                + "\n💰 <b>72 000 руб</b>\n<b>Фабрика:</b> " + "А" * 1000)
        caption = card_caption(text)
        self.assertLessEqual(len(self.visible(caption).encode("utf-16-le")) // 2, 1024)
        for value in ("#MIC00077", "Орлеан", "72 000 руб", "Подробнее"):
            self.assertIn(value, caption)
        self.assertEqual(caption.count("<b>"), caption.count("</b>"))
        self.assertIsNone(re.search(r"&(?!amp;)", re.sub(r"&amp;", "", caption)))

    def test_utf16_limit_handles_emoji_and_does_not_cut_entities(self):
        for value in ("😀", "&lt;", "&#128512;", "А"):
            with self.subTest(value=value):
                caption = card_caption("<b>Название:</b> " + value * 2000)
                self.assertLessEqual(len(self.visible(caption).encode("utf-16-le")) // 2, 1024)
                self.assertEqual(caption.count("<b>"), caption.count("</b>"))
                self.assertTrue(caption.endswith("Подробнее»."))

    def test_exact_caption_boundary(self):
        self.assertEqual(card_caption("я" * 1024), "я" * 1024)
        self.assertIn("Подробнее", card_caption("я" * 1025))

    def test_links_normalized_deduplicated_and_limited(self):
        value = product(12)
        value["Фото"] = "invalid\n\n" + value["Фото"] + "\nhttps://example.test/0.jpg"
        self.assertEqual(card_media_urls(value), [f"https://example.test/{i}.jpg" for i in range(10)])
        urls = card_media_urls({"Фото": "https://www.dropbox.com/s/a/file?dl=0&rlkey=abc"})
        self.assertIn("raw=1", urls[0])
        self.assertIn("rlkey=abc", urls[0])
        self.assertNotIn("dl=0", urls[0])


class CardMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.target = SimpleNamespace(answer_photo=AsyncMock(return_value="photo"),
                                      answer_video=AsyncMock(return_value="video"),
                                      answer_media_group=AsyncMock(return_value=["one", "two"]),
                                      answer=AsyncMock())
        self.text = "<b>Название:</b> Орлеан\n💰 <b>72 000 руб</b>"
        self.keyboard = object()

    async def test_album_has_only_one_caption_and_no_separate_description(self):
        sent = await send_card_media(self.target, product(12), self.text, self.keyboard)
        self.assertEqual(sent, ["one", "two"])
        media = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual(len(media), 10)
        self.assertEqual([item.media for item in media], card_media_urls(product(12)))
        self.assertEqual(media[0].caption, self.text)
        self.assertTrue(all(item.caption is None for item in media[1:]))
        self.target.answer.assert_not_awaited()
        self.target.answer_photo.assert_not_awaited()

    async def test_single_photo_and_video_keep_caption_and_buttons(self):
        for suffix, kind in (("jpg", "photo"), ("mp4?raw=1", "video")):
            with self.subTest(kind=kind):
                sender = getattr(self.target, "answer_" + kind)
                sent = await send_card_media(self.target, {"Фото": f"https://example.test/a.{suffix}"},
                                             self.text, self.keyboard)
                self.assertEqual(sent, [kind])
                self.assertEqual(sender.call_args.kwargs["caption"], self.text)
                self.assertIs(sender.call_args.kwargs["reply_markup"], self.keyboard)
        self.target.answer_media_group.assert_not_awaited()

    async def test_mixed_album_preserves_order(self):
        await send_card_media(self.target, {"Фото": "https://example.test/a.jpg\nhttps://example.test/b.mp4"},
                              self.text, self.keyboard)
        media = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.type for item in media], ["photo", "video"])
        self.assertEqual(media[0].caption, self.text)
        self.assertIsNone(media[1].caption)

    async def test_rejected_urls_retry_as_one_uploaded_album(self):
        self.target.answer_media_group.side_effect = [rejected(), ["one", "two"]]
        video = b"\x00\x00\x00\x14ftypisom"
        with patch("services.product_card_media.download_photos", new=AsyncMock(
                side_effect=[[b"photo"], [video]])):
            sent = await send_card_media(self.target, product(), self.text, self.keyboard)
        self.assertEqual(sent, ["one", "two"])
        media = self.target.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.type for item in media], ["photo", "video"])
        self.assertTrue(all(isinstance(item.media, BufferedInputFile) for item in media))
        self.assertEqual(media[0].caption, self.text)
        self.assertIsNone(media[1].caption)
        self.target.answer_photo.assert_not_awaited()

    async def test_bad_link_does_not_hide_good_photo_or_caption(self):
        self.target.answer_media_group.side_effect = rejected()
        with patch("services.product_card_media.download_photos", new=AsyncMock(
                side_effect=[ValueError("404"), [b"photo"]])):
            sent = await send_card_media(self.target, product(), self.text, self.keyboard)
        self.assertEqual(sent, ["photo"])
        self.assertEqual(self.target.answer_photo.call_args.kwargs["caption"], self.text)
        self.assertIs(self.target.answer_photo.call_args.kwargs["reply_markup"], self.keyboard)
        self.assertEqual(self.target.answer_media_group.await_count, 1)

    async def test_timeout_does_not_retry_uncertain_media_delivery(self):
        self.target.answer_media_group.side_effect = TimeoutError()
        with patch("services.product_card_media.download_photos", new=AsyncMock()) as download:
            self.assertEqual(await send_card_media(self.target, product(), self.text, self.keyboard), [])
        self.assertEqual(self.target.answer_media_group.await_count, 1)
        download.assert_not_awaited()
        self.target.answer_photo.assert_not_awaited()

    async def test_all_bad_links_allow_text_fallback(self):
        self.target.answer_media_group.side_effect = rejected()
        with patch("services.product_card_media.download_photos", new=AsyncMock(side_effect=ValueError("404"))):
            self.assertEqual(await send_card_media(self.target, product(), self.text, self.keyboard), [])
        self.target.answer_photo.assert_not_awaited()

    async def test_rejected_uploaded_album_is_not_split_into_messages(self):
        self.target.answer_media_group.side_effect = rejected()
        with patch("services.product_card_media.download_photos", new=AsyncMock(return_value=[b"photo"])):
            self.assertEqual(await send_card_media(self.target, product(), self.text, self.keyboard), [])
        self.assertEqual(self.target.answer_media_group.await_count, 2)
        self.target.answer_photo.assert_not_awaited()

    async def test_empty_or_invalid_media_needs_no_network(self):
        for value in ("", None, "invalid"):
            self.assertEqual(await send_card_media(self.target, {"Фото": value}, self.text, self.keyboard), [])
        self.target.answer_media_group.assert_not_awaited()
        self.target.answer_photo.assert_not_awaited()
