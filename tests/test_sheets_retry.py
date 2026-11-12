"""Повторы только чтений; потерянный ответ записи не приводит к дублям."""
from contextlib import ExitStack
import unittest
from unittest.mock import Mock, patch

import requests
from google.auth.exceptions import TransportError

from services.publication_sheets import PublicationSheets, SheetsRequestError, PUBLICATION_LINK, STATUS
from services.product_creation import ProductCreation


def response(status=200, payload=None):
    return Mock(ok=status < 400, status_code=status, json=Mock(return_value=payload or {"result": "ok"}))


class SheetsRetryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.sleep = self.stack.enter_context(patch("services.publication_sheets.time.sleep"))
        self.credentials = self.stack.enter_context(patch("services.publication_sheets.Credentials.from_service_account_file"))
        self.factory = self.stack.enter_context(patch("services.publication_sheets.AuthorizedSession"))
        self.sheets = PublicationSheets("https://docs.google.com/spreadsheets/d/test/export?gid=0", "unused")
        self.addCleanup(self.sheets.close)

    def sessions(self, *outcomes):
        sessions = []
        for outcome in outcomes:
            session = Mock()
            if isinstance(outcome, Exception):
                session.request.side_effect = outcome
            else:
                session.request.return_value = outcome
            sessions.append(session)
        self.factory.side_effect = sessions
        return sessions

    def test_read_recovers_after_reset_and_timeout_using_new_connections(self):
        sessions = self.sessions(requests.ConnectionError("reset"), requests.ReadTimeout("slow"), response())
        self.assertEqual(self.sheets._request("GET", "/values/test"), {"result": "ok"})
        self.assertEqual(sum(s.request.call_count for s in sessions), 3)
        sessions[0].close.assert_called_once()
        sessions[1].close.assert_called_once()
        self.assertEqual(self.sleep.call_count, 2)

    def test_exhausted_read_reports_google_without_leaking_private_details(self):
        sessions = self.sessions(*(requests.ConnectionError("https://secret-table?token=private") for _ in range(3)))
        with self.assertRaises(SheetsRequestError) as caught:
            self.sheets._request("GET")
        text = ProductCreation.reason(caught.exception)
        self.assertIn("прочитать Google Sheets", text)
        self.assertIn("Черновик сохранён", text)
        self.assertNotIn("private", text)
        self.assertNotIn("secret-table", text)
        self.assertEqual(sum(s.request.call_count for s in sessions), 3)
        self.assertIsNone(self.sheets.session)

    def test_transient_http_statuses_retry_but_access_errors_do_not(self):
        for status in (429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.sheets.close()
                sessions = self.sessions(response(status), response())
                self.sheets._request("GET")
                self.assertEqual(sum(s.request.call_count for s in sessions), 2)
        for status in (400, 401, 403, 404):
            with self.subTest(status=status):
                self.sheets.close()
                self.sleep.reset_mock()
                sessions = self.sessions(response(status))
                with self.assertRaises(SheetsRequestError) as caught:
                    self.sheets._request("GET")
                self.assertIn(str(status), str(caught.exception))
                self.assertEqual(sessions[0].request.call_count, 1)
                self.sleep.assert_not_called()

    def test_auth_transport_failure_and_invalid_json_read_can_recover(self):
        bad_json = response()
        bad_json.json.side_effect = requests.exceptions.JSONDecodeError("invalid", "not-json", 0)
        sessions = self.sessions(TransportError("offline"), bad_json, response())
        self.assertEqual(self.sheets._request("get"), {"result": "ok"})
        self.assertEqual(sum(s.request.call_count for s in sessions), 3)

    def test_writes_are_never_retried_for_network_http_or_json_failure(self):
        bad_json = response()
        bad_json.json.side_effect = requests.exceptions.JSONDecodeError("invalid", "not-json", 0)
        for outcome in (requests.ReadTimeout("lost response"), requests.ConnectionError("reset"), response(503), bad_json):
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                with self.subTest(outcome=type(outcome).__name__, method=method):
                    self.sheets.close()
                    self.sleep.reset_mock()
                    sessions = self.sessions(outcome)
                    with self.assertRaises(SheetsRequestError) as caught:
                        self.sheets._request(method)
                    self.assertIn("сначала проверит", ProductCreation.reason(caught.exception))
                    self.assertEqual(sessions[0].request.call_count, 1)
                    self.sleep.assert_not_called()

    def test_applied_publication_write_with_lost_response_is_verified_not_sent_again(self):
        values = [["ID", STATUS, PUBLICATION_LINK], ["125", "опубликовать", ""]]
        self.sheets.title = "Товары"
        calls = []

        def request(method, url, **kwargs):
            calls.append(method)
            if method == "GET":
                return response(payload={"values": [row.copy() for row in values]})
            for item in kwargs["json"]["data"]:
                field = 2 if "!C2" in item["range"] else 1
                values[1][field] = item["values"][0][0]
            raise requests.ReadTimeout("Google applied the update but response was lost")

        session = Mock(request=Mock(side_effect=request))
        self.factory.side_effect = lambda *args, **kwargs: session
        with self.assertRaises(SheetsRequestError):
            self.sheets.mark_published("125", ["https://t.me/c/123/10"])
        self.assertEqual(values[1], ["125", "Опубликовано", "https://t.me/c/123/10"])
        self.assertTrue(self.sheets.mark_published("125", ["https://t.me/c/123/10"]))
        self.assertEqual(calls.count("POST"), 1)
        self.assertEqual(calls.count("GET"), 2)

    def test_non_network_errors_are_not_retried_or_misreported(self):
        session = self.sessions(RuntimeError("programming error"))[0]
        with self.assertRaisesRegex(RuntimeError, "programming error"):
            self.sheets._request("GET")
        self.assertEqual(session.request.call_count, 1)
        self.sleep.assert_not_called()
