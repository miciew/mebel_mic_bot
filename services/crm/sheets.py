"""Транспорт CRM Google Sheets, независимый от ProductSheets и каталога."""
import re
import threading
from typing import Protocol

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

from .schema import TABLES, CRMError


class SheetsTransport(Protocol):
    spreadsheet_id: str
    writer_email: str

    def structure(self) -> dict: ...
    def values(self, titles: list[str]) -> dict[str, list[list]]: ...
    def batch_update(self, requests: list[dict]) -> None: ...
    def close(self) -> None: ...


class GoogleSheetsTransport:
    def __init__(self, spreadsheet_id, credentials_file):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", spreadsheet_id):
            raise ValueError("Некорректный ID таблицы CRM")
        self.spreadsheet_id = spreadsheet_id
        self.credentials_file = credentials_file
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + spreadsheet_id
        self.session = None
        self.credentials = None
        self.lock = threading.RLock()

    def _authorize(self):
        if self.session is None:
            self.credentials = Credentials.from_service_account_file(self.credentials_file,
                scopes=["https://www.googleapis.com/auth/spreadsheets"])
            self.session = AuthorizedSession(self.credentials, refresh_timeout=25)

    @property
    def writer_email(self):
        with self.lock:
            self._authorize()
            return self.credentials.service_account_email

    def _request(self, method, suffix="", **kwargs):
        with self.lock:
            self._authorize()
            response = self.session.request(method, self.base + suffix, timeout=25, **kwargs)
            if not response.ok:
                # Не включаем ответ Google, URL, токены или содержимое запроса в исключение.
                raise CRMError(f"CRM Google Sheets: HTTP {response.status_code}")
            return response.json()

    def structure(self):
        return self._request("GET", params={"fields": "properties(timeZone),developerMetadata,sheets(properties,protectedRanges)"})

    def values(self, titles):
        if not titles:
            return {}
        ranges = ["'" + title.replace("'", "''") + "'" for title in titles]
        response = self._request("GET", "/values:batchGet", params={"ranges": ranges,
            "valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "SERIAL_NUMBER"})
        result = response.get("valueRanges", [])
        if len(result) != len(titles):
            raise CRMError("CRM Google Sheets: неполный ответ чтения")
        return {title: entry.get("values", []) for title, entry in zip(titles, result)}

    def batch_update(self, requests):
        if requests:
            self._request("POST", ":batchUpdate", json={"requests": requests})

    def close(self):
        with self.lock:
            if self.session is not None:
                self.session.close()
                self.session = None


def read_workbook(transport):
    structure = transport.structure()
    titles = {s["properties"]["title"] for s in structure.get("sheets", [])}
    values = transport.values([t.title for t in TABLES if t.title in titles])
    return structure, values
