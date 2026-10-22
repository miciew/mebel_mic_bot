import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMediaGroup
from aiogram.types import BufferedInputFile

from services.product_detail_media import send_detail_media


class DetailMediaTests(unittest.IsolatedAsyncioTestCase):
    def message(self):
        return SimpleNamespace(answer_photo=AsyncMock(), answer_video=AsyncMock(),
                               answer_media_group=AsyncMock())

    async def test_dropbox_direct_link_and_files_typed_by_contents(self):
        message = self.message()
        data = b"photo", b"\x00\x00\x00\x14ftypisom"
        with patch("services.product_detail_media.download_photos", new=AsyncMock(
                side_effect=[[data[0]], [data[1]]])) as download:
            failed = await send_detail_media(message, {"Фото":
                "https://www.dropbox.com/s/a/file?dl=0&rlkey=abc\nhttps://test/video-without-extension"})
        self.assertEqual(failed, [])
        url = download.call_args_list[0].args[0][0]
        self.assertIn("raw=1", url)
        self.assertIn("rlkey=abc", url)
        self.assertNotIn("dl=0", url)
        media = message.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.type for item in media], ["photo", "video"])
        self.assertTrue(all(isinstance(item.media, BufferedInputFile) for item in media))

    async def test_invalid_url_and_download_failure_do_not_hide_good_photo(self):
        message = self.message()
        with patch("services.product_detail_media.download_photos", new=AsyncMock(
                side_effect=[ValueError("HTTP 404"), [b"good"]])):
            failed = await send_detail_media(message, {"Фото": "invalid\nhttps://test/bad\nhttps://test/good"})
        self.assertEqual(failed, [1, 2])
        message.answer_photo.assert_awaited_once()
        self.assertEqual(message.answer_photo.call_args.kwargs["photo"].data, b"good")

    async def test_rejected_album_retries_separately_and_isolates_bad_file(self):
        message = self.message()
        error = TelegramBadRequest(method=SendMediaGroup(chat_id=1, media=[]), message="bad media")
        message.answer_media_group.side_effect = error
        message.answer_photo.side_effect = [error, None]
        with patch("services.product_detail_media.download_photos", new=AsyncMock(return_value=[b"photo"])):
            failed = await send_detail_media(message, {"Фото": "https://test/a\nhttps://test/b"})
        self.assertEqual(failed, [1])
        self.assertEqual(message.answer_photo.await_count, 2)

    async def test_timeout_does_not_repeat_unknown_album_delivery(self):
        message = self.message()
        message.answer_media_group.side_effect = TimeoutError()
        with patch("services.product_detail_media.download_photos", new=AsyncMock(return_value=[b"photo"])):
            failed = await send_detail_media(message, {"Фото": "https://test/a\nhttps://test/b"})
        self.assertEqual(failed, [1, 2])
        message.answer_photo.assert_not_called()

    async def test_batches_preserve_order_and_limit(self):
        message = self.message()
        with patch("services.product_detail_media.download_photos", new=AsyncMock(
                side_effect=[[str(i).encode()] for i in range(11)])):
            failed = await send_detail_media(message, {"Фото": "\n".join(f"https://test/{i}" for i in range(11))})
        self.assertEqual(failed, [])
        media = message.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.media.data for item in media], [str(i).encode() for i in range(10)])
        self.assertEqual(message.answer_photo.call_args.kwargs["photo"].data, b"10")

    async def test_empty_media_needs_no_network(self):
        message = self.message()
        with patch("services.product_detail_media.download_photos", new=AsyncMock()) as download:
            self.assertEqual(await send_detail_media(message, {"Фото": ""}), [])
        download.assert_not_called()
