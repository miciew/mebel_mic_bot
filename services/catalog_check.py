"""Проверка свежей таблицы без фильтра видимости и без изменения данных."""
import asyncio
from collections import Counter
from dataclasses import dataclass
import re
import time
from uuid import uuid4

from services.product_parser import numeric_price

ISSUES = {
    "photo": "Без фото",
    "price": "Без цены или с некорректной ценой",
    "size": "Без размеров",
    "subcategory": "Без подкатегории",
    "duplicate": "Повторяющиеся ID",
}
REPORT_TTL = 30 * 60


def text(value):
    value = str(value if value is not None else "").strip()
    return "" if value.casefold() in {"", "-", "—", "nan", "none", "null", "<na>"} else value


def id_key(product):
    return text(product.get("ID")).casefold()


def positive_price(value):
    try:
        return numeric_price(value) > 0
    except (ValueError, TypeError):
        return False


def has_size(product):
    if text(product.get("Размер")):
        return True
    return any(re.fullmatch(r"\d+(?:[.,]\d+)?\s*(?:см|мм|м)?", value, re.I)
               and float(re.sub(r"[^\d.,]", "", value).replace(",", ".")) > 0
               for field in ("Ширина", "Высота", "Глубина", "Длина")
               if (value := text(product.get(field))))


@dataclass(frozen=True)
class CheckItem:
    row: int
    product: dict
    issues: tuple[str, ...]
    duplicate_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class CheckReport:
    token: str
    created: float
    total: int
    items: tuple[CheckItem, ...]

    def indices(self, kind="all"):
        if kind not in ("all", *ISSUES):
            raise ValueError("Неизвестный раздел проверки.")
        return [i for i, item in enumerate(self.items) if kind == "all" or kind in item.issues]


def check_rows(rows, *, now=None):
    counts = Counter(id_key(row["product"]) for row in rows if id_key(row["product"]))
    duplicates = {}
    for row in rows:
        key = id_key(row["product"])
        if key and counts[key] > 1:
            duplicates.setdefault(key, []).append(row["row"])
    items, total = [], 0
    for row in rows:
        product = row["product"]
        duplicate_rows = tuple(duplicates.get(id_key(product), ()))
        # Подготовленные пустые строки — не товары, но повтор ID важен и в них.
        if row["free"] and not duplicate_rows:
            continue
        issues = []
        if not row["free"]:
            total += 1
            if not text(product.get("Фото")):
                issues.append("photo")
            if not positive_price(product.get("Цена")):
                issues.append("price")
            if not has_size(product):
                issues.append("size")
            if not text(product.get("Подкатегория")):
                issues.append("subcategory")
        if duplicate_rows:
            issues.append("duplicate")
        if issues:
            items.append(CheckItem(row["row"], dict(product), tuple(issues), duplicate_rows))
    return CheckReport(uuid4().hex[:12], time.time() if now is None else now, total, tuple(items))


class CatalogCheck:
    def __init__(self, sheets):
        self.sheets = sheets
        self.reports = {}
        self.lock = asyncio.Lock()

    async def scan(self, owner):
        async with self.lock:
            # Получаем результат формул без оформления валюты вроде «р.150 000».
            _, rows = await asyncio.to_thread(self.sheets.snapshot, value_render_option="UNFORMATTED_VALUE")
            report = check_rows(rows)
            self.reports = {user: old for user, old in self.reports.items()
                            if report.created - old.created < REPORT_TTL}
            self.reports[owner] = report
            return report

    def get(self, owner, token):
        report = self.reports.get(owner)
        if report is None or report.token != token or time.time() - report.created >= REPORT_TTL:
            raise ValueError("Отчёт устарел. Запустите /check_catalog заново.")
        return report

    async def current_identifier(self, item):
        identifier = text(item.product.get("ID"))
        if not identifier or identifier.startswith("=") or item.duplicate_rows:
            raise ValueError("Сначала исправьте ID в таблице и повторите /check_catalog.")
        _, rows = await asyncio.to_thread(self.sheets.snapshot)
        matches = [row for row in rows if id_key(row["product"]) == identifier.casefold()]
        if len(matches) != 1 or matches[0]["free"] or text(matches[0]["product"].get("ID")) != identifier:
            raise ValueError("Товар удалён или ID изменён/повторяется. Повторите /check_catalog.")
        return identifier

    def row_url(self, row):
        spreadsheet = self.sheets.base.rsplit("/", 1)[-1]
        return f"https://docs.google.com/spreadsheets/d/{spreadsheet}/edit#gid={self.sheets.gid}&range=A{row}"
