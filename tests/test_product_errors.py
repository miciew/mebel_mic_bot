import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from handlers.add_product import report_error
from services.product_creation import ProductCreation
from services.product_errors import STAGE, log_product_error


class ProductErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_failure_logs_stage_and_preserves_draft(self):
        draft = {"stage": "collecting", "messages": [{"text": "product"}],
                 "media": [{"file_id": "photo"}], "token": "test", "revision": 1}
        sheets, store = Mock(), Mock()
        sheets.products.side_effect = TimeoutError("handshake timed out")
        store.get.return_value = draft
        creator = ProductCreation(sheets, Mock(), store, parser=Mock())
        message = Mock(answer=AsyncMock())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "errors.log"
            with patch("services.product_errors.LOG", path):
                try:
                    await creator.prepare(1, draft)
                except TimeoutError as error:
                    await report_error(message, creator, error, 1)
                else:
                    self.fail("Expected catalog timeout")
            text = path.read_text(encoding="utf-8")
        self.assertIn("stage=read_catalog_for_parse", text)
        self.assertIn("Traceback", text)
        self.assertIn("TimeoutError: handshake timed out", text)
        self.assertEqual(draft["stage"], "collecting")
        store.put.assert_not_called()
        creator.parser.assert_not_called()
        self.assertEqual(message.answer.await_count, 2)

    def test_secrets_redacted_in_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "errors.log"
            with patch("services.product_errors.LOG", path), patch.dict(
                    os.environ, {"DROPBOX_REFRESH_TOKEN": "private-refresh-value"}):
                STAGE.set("upload_dropbox")
                try:
                    raise RuntimeError("private-refresh-value Authorization: Bearer abc123 sl.secret")
                except RuntimeError as error:
                    log_product_error(error)
            text = path.read_text(encoding="utf-8")
        for secret in ("private-refresh-value", "abc123", "sl.secret"):
            self.assertNotIn(secret, text)
        self.assertIn("stage=upload_dropbox", text)

    def test_unwritable_log_does_not_raise(self):
        with patch("services.product_errors.LOG") as path, self.assertLogs(
                "services.product_errors", level="ERROR"):
            path.parent.mkdir.side_effect = PermissionError("denied")
            log_product_error(RuntimeError("original failure"))
