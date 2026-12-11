"""Google Sheets для публикаций: все товары, без фильтра «Показывать»."""
import re
import threading
import logging
import time
from importlib import import_module
from contextlib import suppress
from urllib.parse import quote, parse_qs, urlparse

# Предварительно загружаем модуль, который Google Auth импортирует через
# совместимый путь requests.packages.urllib3.
import_module("urllib3.util.ssl_")

import requests
from google.auth.exceptions import TransportError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

STATUS = "Публиковать в канал"
PUBLICATION_LINK = "Ссылка на публикацию в канале"
logger = logging.getLogger(__name__)
READ_ATTEMPTS = 3
TRANSIENT_STATUSES = {429, 500, 502, 503, 504}


class SheetsRequestError(RuntimeError):
    """Безопасная причина сбоя без адреса таблицы, токенов и текста запроса."""
    def __init__(self, method, reason):
        self.method = method
        action = "прочитать Google Sheets" if method == "GET" else "подтвердить запись в Google Sheets"
        super().__init__(f"Не удалось {action}: {reason}")


def publication_links(value):
    return list(dict.fromkeys(line.strip() for line in str(value or "").splitlines() if line.strip()))


def valid_publication_link(value):
    return isinstance(value, str) and re.fullmatch(
        r"https://t\.me/(?:c/\d+|[A-Za-z][A-Za-z0-9_]{3,})/[1-9]\d*", value) is not None


def normalized(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def product_id(product):
    return str(product.get("ID", product.get("id", ""))).strip()


def records(values):
    if not values:
        raise ValueError("Лист товаров пуст")
    headers = [str(v).strip() for v in values[0]]
    if STATUS not in headers or not ({"ID", "id"} & set(headers)):
        raise ValueError("В таблице нужны колонки ID и «Публиковать в канал»")
    filled = [h for h in headers if h]
    if len(filled) != len(set(filled)):
        raise ValueError("Повторяющиеся заголовки в листе товаров")
    return [dict(zip(headers, [str(v).strip() for v in row] + [""] * (len(headers) - len(row))))
            for row in values[1:]]


def routes_from_values(values):
    if not values:
        raise ValueError("Лист правил каналов пуст")
    headers = [normalized(v) for v in values[0]]
    pairs = [i for i in range(len(headers) - 1)
             if headers[i] == "категории" and headers[i + 1] == "ссылки на каналы"]
    if len(pairs) != 1:
        raise ValueError("Нужна одна пара колонок «Категории» / «Ссылки на каналы»")
    index = pairs[0]
    routes = []
    for row in values[1:]:
        categories = row[index] if len(row) > index else ""
        link = str(row[index + 1]).strip() if len(row) > index + 1 else ""
        if categories:
            routes.append(({normalized(c) for c in re.split(r"[,;\n]+", str(categories)) if c.strip()}, link))
    return routes


def channel_reference(value):
    value = value.strip()
    if re.fullmatch(r"-100\d+", value):
        return int(value)
    if re.fullmatch(r"@[A-Za-z0-9_]+", value):
        return value.lower()
    parsed = urlparse(value if "://" in value else "https://" + value)
    parts = parsed.path.strip("/").split("/")
    if parsed.hostname not in ("t.me", "www.t.me", "telegram.me"):
        raise ValueError("Некорректная ссылка на Telegram-канал")
    if len(parts) == 2 and parts[0] == "c" and parts[1].isdigit():
        return int("-100" + parts[1])
    if len(parts) == 1 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", parts[0]):
        return "@" + parts[0].lower()
    raise ValueError("Нужна ссылка на канал, не приглашение и не ссылка на сообщение")


def destinations(product, routes):
    category = normalized(product.get("Категория", ""))
    result = []
    for categories, link in routes:
        if category and category in categories:
            if not link:
                raise ValueError("У категории отсутствует ссылка на канал")
            reference = channel_reference(link)
            if reference not in result:
                result.append(reference)
    if not result:
        raise ValueError("Для категории товара не найден канал")
    return result


class PublicationSheets:
    def __init__(self, catalog_url, credentials_file, data_sheet="Данные"):
        match = re.search(r"/d/([^/]+)", catalog_url)
        if not match:
            raise ValueError("Некорректный DOC_SHEETS_URL")
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + match.group(1)
        self.gid = int(parse_qs(urlparse(catalog_url).query).get("gid", ["0"])[0])
        self.data_sheet = data_sheet
        self.credentials_file = credentials_file
        self.session = None
        self.title = None
        self.lock = threading.RLock()

    def _request(self, method, suffix="", **kwargs):
        method = method.upper()
        attempts = READ_ATTEMPTS if method == "GET" else 1
        # Сессия общая у чтения и записи. Не закрываем её из соседнего потока.
        with self.lock:
            for attempt in range(attempts):
                retryable = True
                try:
                    if self.session is None:
                        credentials = Credentials.from_service_account_file(
                            self.credentials_file, scopes=["https://www.googleapis.com/auth/spreadsheets"])
                        self.session = AuthorizedSession(credentials, refresh_timeout=25)
                    response = self.session.request(method, self.base + suffix, timeout=25, **kwargs)
                    if response.ok:
                        return response.json()
                    status = response.status_code
                    response.close()
                    retryable = status in TRANSIENT_STATUSES
                    if status in (401, 403):
                        reason = f"нет доступа к таблице (HTTP {status}). Проверьте права сервисного аккаунта."
                    elif status == 429:
                        reason = "Google временно ограничил частоту запросов (HTTP 429)."
                    else:
                        reason = f"сервер Google вернул HTTP {status}."
                    kind = f"HTTP {status}"
                except requests.exceptions.Timeout:
                    reason, kind = "сервер не ответил за отведённое время.", "TimeoutError"
                except (requests.exceptions.ConnectionError, TransportError):
                    reason, kind = "соединение с Google было прервано.", "ConnectionError"
                except requests.exceptions.JSONDecodeError:
                    reason, kind = "сервер Google вернул некорректный ответ.", "JSONDecodeError"
                if self.session is not None:
                    with suppress(Exception):
                        self.session.close()
                    self.session = None
                logger.warning("Google Sheets %s: %s; попытка %s/%s", method, kind, attempt + 1, attempts)
                if not retryable or attempt + 1 == attempts:
                    raise SheetsRequestError(method, reason) from None
                time.sleep(attempt + 1)

    def _catalog_title(self):
        if self.title is None:
            sheets = self._request("GET", params={"fields": "sheets.properties"})["sheets"]
            self.title = next((s["properties"]["title"] for s in sheets
                               if s["properties"]["sheetId"] == self.gid), None)
            if self.title is None:
                raise ValueError("Лист товаров не найден по gid")
        return self.title

    @staticmethod
    def _range(title):
        return "'" + title.replace("'", "''") + "'"

    def _values(self, title):
        return self._request("GET", "/values/" + quote(self._range(title), safe=""),
                             params={"valueRenderOption": "FORMATTED_VALUE"}).get("values", [])

    def read(self):
        with self.lock:
            values = self._values(self._catalog_title())
            if not values or PUBLICATION_LINK not in [str(value).strip() for value in values[0]]:
                raise ValueError(f"В листе товаров нужна колонка «{PUBLICATION_LINK}»")
            return records(values), routes_from_values(self._values(self.data_sheet))

    def close(self):
        with self.lock:
            if self.session is not None:
                self.session.close()
                self.session = None

    def current(self, identifier):
        with self.lock:
            matches = [p for p in records(self._values(self._catalog_title())) if product_id(p) == identifier]
            if len(matches) != 1:
                raise ValueError(f"ID #{identifier}: товар отсутствует или ID повторяется")
            return matches[0]

    def all_products(self):
        with self.lock:
            return records(self._values(self._catalog_title()))

    def mark_published(self, identifier, links):
        """Ссылки и статус записываются одним запросом; ручную отмену сохраняем."""
        if (not isinstance(links, (list, tuple)) or not links or any(
                not valid_publication_link(link) for link in links)):
            raise ValueError("Некорректные ссылки публикации")
        with self.lock:
            values = self._values(self._catalog_title())
            products = records(values)
            headers = [str(value).strip() for value in values[0]]
            if PUBLICATION_LINK not in headers:
                raise ValueError(f"В листе товаров нужна колонка «{PUBLICATION_LINK}»")
            positions = [i for i, p in enumerate(products, 2) if product_id(p) == identifier]
            if len(positions) != 1:
                raise ValueError(f"ID #{identifier}: невозможно однозначно найти строку для записи статуса")
            row = positions[0]
            current = products[row - 2]
            link_value = "\n".join(dict.fromkeys([*publication_links(current.get(PUBLICATION_LINK)), *links]))
            status = normalized(current.get(STATUS))
            changes = {PUBLICATION_LINK: link_value}
            if status == "опубликовать":
                changes[STATUS] = "Опубликовано"
            data = []
            for field, value in changes.items():
                if current.get(field, "") == value:
                    continue
                number = headers.index(field) + 1
                column = ""
                while number:
                    number, digit = divmod(number - 1, 26)
                    column = chr(65 + digit) + column
                target = f"{self._range(self._catalog_title())}!{column}{row}"
                data.append({"range": target, "values": [[value]]})
            if data:
                self._request("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": data})
            return status in ("опубликовать", "опубликовано")

    def add_publication_link(self, identifier, link):
        """Add a validated publication URL without changing the product status."""
        if not valid_publication_link(link):
            raise ValueError("Некорректная ссылка на публикацию")
        with self.lock:
            values = self._values(self._catalog_title())
            products = records(values)
            headers = [str(value).strip() for value in values[0]]
            if PUBLICATION_LINK not in headers:
                raise ValueError(f"В листе товаров нужна колонка «{PUBLICATION_LINK}»")
            positions = [i for i, product in enumerate(products, 2) if product_id(product) == identifier]
            if len(positions) != 1:
                raise ValueError(f"ID #{identifier}: товар отсутствует или ID повторяется")
            row = positions[0]
            current = products[row - 2]
            links = publication_links(current.get(PUBLICATION_LINK))
            updated = list(dict.fromkeys([*links, link]))
            if updated == links:
                return False
            number = headers.index(PUBLICATION_LINK) + 1
            column = ""
            while number:
                number, digit = divmod(number - 1, 26)
                column = chr(65 + digit) + column
            target = f"{self._range(self._catalog_title())}!{column}{row}"
            self._request("POST", "/values:batchUpdate", json={
                "valueInputOption": "RAW",
                "data": [{"range": target, "values": [["\n".join(updated)]]}],
            })
            return True

    def remove_publication_link(self, identifier, link):
        """Удаляем выбранное значение, а не строку по устаревшему индексу."""
        with self.lock:
            values = self._values(self._catalog_title())
            products = records(values)
            headers = [str(value).strip() for value in values[0]]
            if PUBLICATION_LINK not in headers:
                raise ValueError(f"В листе товаров нужна колонка «{PUBLICATION_LINK}»")
            matches = [(i, p) for i, p in enumerate(products, 2) if product_id(p) == identifier]
            if len(matches) != 1:
                raise ValueError("Товар отсутствует или ID повторяется")
            row, product = matches[0]
            links = publication_links(product.get(PUBLICATION_LINK))
            if link not in links:
                return links
            links.remove(link)
            number, column = headers.index(PUBLICATION_LINK) + 1, ""
            while number:
                number, digit = divmod(number - 1, 26)
                column = chr(65 + digit) + column
            self._request("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": [
                {"range": f"{self._range(self._catalog_title())}!{column}{row}", "values": [["\n".join(links)]]}
            ]})
            return links
