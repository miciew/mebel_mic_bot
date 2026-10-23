"""Multipart requests and photo lifecycle, without downloading a DINOv2 model."""
import asyncio
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from PIL import Image

import test_api as base
from api.errors import ApiError
from api.photo_runtime import PhotoRuntime, seed_index
from api.settings import Settings
from api.upload_limits import MAX_MULTIPART_BYTES, PhotoUploadLimit
from services import conversation
from services.card_settings import CardSettings
from services.photo_index import PhotoIndex, PhotoRecord, normalized_vector
from services.photo_search import PhotoIndexNotReady, PhotoSearchBusy, PhotoSearchUnavailable
from services.photo_worker import MAX_IMAGE_BYTES


def photo_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(stream, format="JPEG")
    return stream.getvalue()


class ApiPhotoTests(unittest.TestCase):
    get = base.ApiTests.get
    ids = base.ApiTests.ids

    def setUp(self):
        base.ApiTests.setUp(self)
        self.service = SimpleNamespace(search=AsyncMock(return_value=self.frame.to_dict("records")))
        async def run(operation):
            return await operation(self.service)
        self.client.app.state.photo_runtime.run = run

    def post(self, q=None, *, data=None, content=None, mime="image/jpeg", filename="fixture.jpg"):
        fields = dict(data or {})
        if q is not None:
            fields["q"] = q
        return self.client.post("/api/photo-search", files={"image": (filename,
            photo_bytes() if content is None else content, mime)}, data=fields)

    def test_photo_without_parameters(self):
        response = self.post()
        self.assertEqual(self.ids(response), ["00125", "MIC00002", "MIC00003", "MIC00004"])
        self.assertEqual(response.json()["query"], {"photo": True})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.service.search.await_args.kwargs, {})

    def test_photo_category(self):
        self.assertEqual(self.ids(self.post("кухня")), ["00125", "MIC00002"])
        self.assertEqual(self.service.search.await_args.kwargs["params"]["category"], "кухня")

    def test_photo_color(self):
        self.assertEqual(self.ids(self.post("белый")), ["00125", "MIC00003"])

    def test_photo_price(self):
        self.assertEqual(self.ids(self.post("до 60000")), ["MIC00003"])

    def test_photo_plus_white_kitchen_and_budget(self):
        self.assertEqual(self.ids(self.post("белая кухня до 80000")), ["00125"])
        self.llm.assert_not_called()

    def test_photo_plus_model_and_dimensions(self):
        self.assertEqual(self.ids(self.post("кухня Анна длина от 210 до 230 см белая")), ["00125"])

    def test_unknown_text_is_not_silently_ignored(self):
        response = self.post("!!!")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "QUERY_NOT_RECOGNIZED")
        self.service.search.assert_not_awaited()

    def test_dimension_clarification_does_not_start_inference(self):
        response = self.post("кухня Анна длина от 3 до 2 метров белая")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["needs_clarification"])
        self.assertTrue(response.json()["query"]["photo"])
        self.assertEqual(response.json()["clarification"]["type"], "dimension")
        self.service.search.assert_not_awaited()
        self.assertEqual(self.post("кухня Анна длина от 3 до 2 метров", content=b"invalid").status_code, 422)

    def test_category_model_choice_and_cross_category_choice(self):
        self.frame.loc[0, "Название"] = "Диван"
        self.frame.loc[1, "Название"] = "Диван"
        self.frame.loc[1, "Категория"] = "Шкаф"
        self.assertTrue(self.post("диван").json()["needs_clarification"])
        self.service.search.assert_not_awaited()
        choice = self.post("диван", data={"interpretation": "model"})
        self.assertEqual(choice.json()["clarification"]["type"], "model_category")
        self.assertEqual(self.ids(self.post("диван", data={"interpretation": "model", "category_choice": "кухня"})), ["00125"])
        self.assertEqual(self.post("диван", data={"interpretation": "model", "category_choice": "secret"}).status_code, 422)

    def test_photo_ids_keep_missing_and_ambiguous(self):
        self.runtime.data = pd.concat([self.frame, self.frame.iloc[[1]]], ignore_index=True)
        response = self.post("00125 MIC00002 MIC99999")
        self.assertEqual(self.ids(response), ["00125"])
        self.assertEqual(response.json()["missing_ids"], ["MIC99999"])
        self.assertEqual(response.json()["ambiguous_ids"], ["MIC00002"])

    def test_photo_errors_have_safe_statuses(self):
        for error, status, code in ((PhotoIndexNotReady(), 503, "PHOTO_INDEX_NOT_READY"),
            (PhotoSearchBusy(), 429, "PHOTO_SEARCH_BUSY"),
            (PhotoSearchUnavailable("private /server/model"), 503, "PHOTO_SEARCH_UNAVAILABLE")):
            with self.subTest(code=code):
                self.service.search.side_effect = error
                response = self.post()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)
                self.assertNotIn("/server", response.text)

    def test_empty_and_invalid_image_rejected_before_search(self):
        for content in (b"", b"not an image", b"%PDF-1.0"):
            with self.subTest(content=content):
                response = self.post(content=content)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["code"], "INVALID_IMAGE")
        self.service.search.assert_not_awaited()

    def test_mime_filename_and_resolution_checks(self):
        self.assertEqual(self.post(mime="application/pdf").status_code, 422)
        self.assertEqual(self.post(mime="application/octet-stream", filename="photo.bin").status_code, 200)
        with patch("services.photo_worker.MAX_IMAGE_PIXELS", 10):
            self.assertEqual(self.post().status_code, 422)

    def test_oversized_file_and_body_are_413(self):
        response = self.post(content=b"x" * (MAX_IMAGE_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"]["code"], "PHOTO_TOO_LARGE")
        response = self.post(content=b"x" * (MAX_MULTIPART_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.service.search.assert_not_awaited()

    def test_missing_file_long_query_and_unknown_fields(self):
        self.assertEqual(self.client.post("/api/photo-search", data={"q": "кухня"}).status_code, 422)
        self.assertEqual(self.post("x" * 1001).status_code, 422)
        self.assertEqual(self.post(data={"viewer_id": "admin"}).status_code, 422)
        self.assertEqual(self.post(data={"interpretation": "model"}).status_code, 422)

    def test_hidden_private_fields_and_telegram_sessions(self):
        previous = dict(conversation.SESSIONS)
        with patch("services.card_settings._settings", CardSettings((), (), ("Цвет",))):
            self.assertEqual(self.post("белая кухня").status_code, 422)
            response = self.post()
            self.assertTrue(all(item["colors"] == [] for item in response.json()["items"]))
        for value in ("Опт цена", "42000", "Публиковать в канал", "MIC99999", "NaN"):
            self.assertNotIn(value, response.text)
        self.assertEqual(conversation.SESSIONS, previous)

    def test_live_catalog_is_rechecked_after_inference(self):
        async def changed(_data, **_kwargs):
            self.frame.loc[0, "Цвет"] = "Черный"
            self.frame.loc[1, "Показывать"] = "Нет"
            return self.frame.to_dict("records")
        self.service.search.side_effect = changed
        self.assertEqual(self.ids(self.post("белая кухня")), [])

    def test_unavailable_and_empty_catalog(self):
        self.runtime.loaded = False
        self.assertEqual(self.post().status_code, 503)
        self.service.search.assert_not_awaited()
        self.runtime.loaded = True
        self.runtime.data = self.frame.iloc[:0]
        self.assertEqual(self.ids(self.post()), [])

    def test_cors_post_and_logs_exclude_uploaded_filename(self):
        preflight = self.client.options("/api/photo-search", headers={"Origin": "https://shop.example.test",
            "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(preflight.status_code, 200)
        with self.assertLogs("mebel.api", level="INFO") as logged:
            response = self.post(filename="private-upload-fixture.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("private-upload-fixture", " ".join(logged.output) + response.text)


class PhotoRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.service = SimpleNamespace(index=PhotoIndex(root / "bot.db", "fixture"),
            start=Mock(), request_sync=Mock(), close=AsyncMock())
        self.source = SimpleNamespace(add_catalog_listener=Mock(), remove_catalog_listener=Mock())
        self.runtime = PhotoRuntime(Settings(photo_index_path=str(root / "api.db")), Mock(),
            factory=Mock(return_value=self.service), catalog_source=self.source)
        self.addAsyncCleanup(self.runtime.close)

    async def test_singleton_start_and_listener_cleanup(self):
        await self.runtime.start()
        await self.runtime.start()
        self.runtime.factory.assert_called_once()
        self.service.start.assert_called_once()
        self.source.add_catalog_listener.assert_called_once_with(self.service.request_sync)
        await self.runtime.close()
        self.source.remove_catalog_listener.assert_called_once_with(self.service.request_sync)
        self.service.close.assert_awaited_once()

    async def test_timeout_reserves_slot_until_job_finishes(self):
        self.runtime.settings = Settings(photo_index_path=str(Path(self.temp.name) / "api.db"), photo_timeout=0.02, photo_requests=1)
        await self.runtime.start()
        release = asyncio.Event()
        async def slow(_service):
            await release.wait()
            return "done"
        with self.assertRaises(ApiError):
            await self.runtime.run(slow)
        with self.assertRaises(ApiError) as busy:
            await self.runtime.run(slow)
        self.assertEqual(busy.exception.status, 429)
        release.set()
        await asyncio.sleep(0.01)
        self.assertEqual(await self.runtime.run(slow), "done")

    async def test_start_failure_keeps_other_api_features_available(self):
        self.runtime.factory.side_effect = RuntimeError("private path")
        with self.assertLogs("api.photo_runtime", level="WARNING") as logged:
            await self.runtime.start()
        self.assertNotIn("private path", " ".join(logged.output))
        with self.assertRaises(ApiError) as unavailable:
            await self.runtime.run(AsyncMock())
        self.assertEqual(unavailable.exception.code, "PHOTO_SEARCH_UNAVAILABLE")

    async def test_shutdown_cancels_queries_and_rejects_new_work(self):
        await self.runtime.start()
        entered = asyncio.Event()
        async def slow(_service):
            entered.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(self.runtime.run(slow))
        await entered.wait()
        await self.runtime.close()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.runtime.jobs)
        with self.assertRaises(ApiError):
            await self.runtime.run(slow)

    async def test_seed_copies_existing_vectors_without_shared_writes(self):
        seed = self.service.index
        vector = normalized_vector([1, 0])
        seed.replace([PhotoRecord("fixture", "https://example.test/image.jpg", "hash", vector.tobytes(), 2, 123)], 123)
        target = Path(self.runtime.settings.photo_index_path)
        await self.runtime.start()
        self.assertNotEqual(self.service.index.path, seed.path)
        self.assertEqual(self.service.index.status()["updated_at"], 123)
        self.assertEqual(self.service.index.status()["photos"], 1)
        self.service.index.replace([], 456)
        self.assertEqual(seed.status()["updated_at"], 123)
        with self.assertRaises(ValueError):
            seed_index(target, target)


class StreamingUploadLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_chunked_upload_limit_does_not_trust_content_length(self):
        async def app(_scope, receive, send):
            try:
                await receive()
                await receive()
            except Exception:
                pass
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"not public"})
        chunks = iter([{"type": "http.request", "body": b"x" * MAX_MULTIPART_BYTES, "more_body": True},
                       {"type": "http.request", "body": b"x", "more_body": False}])
        async def receive():
            return next(chunks)
        messages = []
        async def send(message):
            messages.append(message)
        await PhotoUploadLimit(app)({"type": "http", "method": "POST", "path": "/api/photo-search", "headers": []}, receive, send)
        self.assertEqual(messages[0]["status"], 413)
        self.assertIn(b"PHOTO_TOO_LARGE", messages[1]["body"])
        self.assertNotIn(b"not public", messages[1]["body"])
