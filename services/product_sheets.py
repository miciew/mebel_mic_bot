"""Заполнение готового ID: ни append, ни запись строки целиком не разрешены."""
from collections import Counter
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from services.publication_sheets import PublicationSheets
from services.product_parser import PROTECTED_FIELDS, WRITE_FIELDS
from services.product_parser import EDIT_FIELDS
from services.colors import normalize_colors

VACANCY_FIELDS = ("Категория", "Название", "Цена", "Описание", "Фото")
MAX_PRODUCT_MEDIA = 30


class GalleryConflict(ValueError):
    pass


def media_links(product):
    return [line.strip() for line in str(product.get("Фото") or "").splitlines() if line.strip()]

class ProductSheets(PublicationSheets):
    def snapshot(self, *, value_render_option="FORMULA"):
        with self.lock:
            values = self._request("GET", "/values/" + quote(self._range(self._catalog_title()), safe=""),
                                   params={"valueRenderOption": value_render_option}).get("values", [])
            if not values:
                raise ValueError("Лист товаров пуст")
            headers = [str(v).strip() for v in values[0]]
            if "Опт цена" not in headers:
                raise ValueError("В таблице нужен столбец «Опт цена» для исходной цены товара")
            if headers[0] != "ID" or not WRITE_FIELDS.issubset(headers):
                raise ValueError("Структура таблицы изменилась: нужны ID в A и все поля товара")
            if len([h for h in headers if h]) != len(set(h for h in headers if h)):
                raise ValueError("В таблице повторяются заголовки")
            rows = []
            for index, row in enumerate(values[1:], 2):
                cells = [str(v) for v in row] + [""] * max(0, len(headers) - len(row))
                record = dict(zip(headers, cells))
                free = all(not record.get(field, "").strip() for field in VACANCY_FIELDS)
                rows.append({"row": index, "product": record, "free": free})
            return headers, rows

    def products(self):
        return [r["product"] for r in self.snapshot()[1] if not r["free"]]

    def existing_target(self, identifier):
        """Находим также скрытые товары; номер строки никогда не сохраняется в черновике."""
        headers, rows = self.snapshot()
        matches = [r for r in rows if r["product"]["ID"].strip() == identifier]
        if len(matches) != 1 or matches[0]["free"]:
            raise ValueError(f"ID {identifier}: товар отсутствует или ID повторяется")
        return headers, matches[0]

    def media_target(self, identifier):
        headers, row = self.existing_target(identifier)
        if not row["product"].get("Название", "").strip():
            raise ValueError("У товара не заполнено название")
        if str(row["product"].get("Фото", "")).lstrip().startswith("="):
            raise ValueError("Поле «Фото» содержит формулу. Добавление медиа остановлено.")
        return headers, row

    @staticmethod
    def edit_value_matches(field, actual, wanted):
        if field == "Цвет":
            return normalize_colors(actual) == normalize_colors(wanted)
        if str(actual) == str(wanted):
            return True
        if field in ("Цена", "Опт цена"):
            try:
                return Decimal(str(actual)) == Decimal(str(wanted))
            except InvalidOperation:
                return False
        return False

    def edit_state(self, identifier, changes, original):
        """Проверка актуальных значений и повторов после неопределённого результата записи."""
        if not changes or set(changes) - set(EDIT_FIELDS) or set(changes) - original.keys():
            raise ValueError("Некорректные или запрещённые поля при редактировании товара")
        headers, row = self.existing_target(identifier)
        current = row["product"]
        if not str(changes.get("Категория", current.get("Категория", ""))).strip():
            raise ValueError("Без категории товар нельзя сохранить. Укажите «Категория: значение».")
        # Подкатегория и механизм нормализуются в контексте исходной категории.
        if ((changes.get("Подкатегория") or changes.get("Механизм")) and "Категория" not in changes
                and current.get("Категория", "") != original.get("Категория", "")):
            raise ValueError("Категория товара изменена другим администратором. Отмените правки и откройте товар заново.")
        pending = {}
        for field, value in changes.items():
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                raise ValueError(f"Некорректное значение поля «{field}»")
            if field == "Цвет":
                value = normalize_colors(value)
            actual = current.get(field, "")
            if self.edit_value_matches(field, actual, value):
                continue
            if not self.edit_value_matches(field, actual, original[field]):
                raise ValueError(f"Поле «{field}» изменено другим администратором. "
                                 "Отмените правки и откройте товар заново.")
            pending[field] = value
        return headers, row, pending

    def update_product_fields(self, identifier, changes, original):
        """Записываем исключительно переданные поля; пустые строки действительно очищают ячейки."""
        with self.lock:
            headers, row, pending = self.edit_state(identifier, changes, original)
            if not pending:
                return
            data = []
            for field, value in pending.items():
                index, column = headers.index(field) + 1, ""
                while index:
                    index, digit = divmod(index - 1, 26)
                    column = chr(65 + digit) + column
                target = f"{self._range(self._catalog_title())}!{column}{row['row']}"
                data.append({"range": target, "values": [[value]]})
            self._request("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": data})
            if self.edit_state(identifier, changes, original)[2]:
                raise ValueError("Изменения не подтверждены. Повторите «Готово».")

    def append_media(self, identifier, urls):
        """Дописываем только «Фото», повторная попытка не дублирует ссылки.

        Вызывающий сервис держит общую блокировку черновиков между процессами.
        RLock защищает чтение/запись через этот экземпляр внутри процесса.
        """
        if not urls or any(not isinstance(url, str) or not url.strip() or "\n" in url or "\r" in url
                           for url in urls):
            raise ValueError("Некорректные ссылки медиа")
        urls = list(dict.fromkeys(url.strip() for url in urls))
        with self.lock:
            headers, row = self.media_target(identifier)
            old = media_links(row["product"])
            new = [url for url in urls if url not in old]
            if not new:
                return len(old)
            if len(old) + len(new) > MAX_PRODUCT_MEDIA:
                raise ValueError("На один товар можно добавить до 30 файлов. Список медиа изменился; проверьте товар.")
            index = headers.index("Фото") + 1
            column = ""
            while index:
                index, digit = divmod(index - 1, 26)
                column = chr(65 + digit) + column
            # Существующий текст и порядок ссылок сохраняем.
            previous = row["product"].get("Фото", "")
            value = previous + ("\n" if previous and not previous.endswith("\n") else "") + "\n".join(new)
            target = f"{self._range(self._catalog_title())}!{column}{row['row']}"
            self._request("POST", "/values:batchUpdate", json={
                "valueInputOption": "RAW", "data": [{"range": target, "values": [[value]]}]})
            actual = media_links(self.media_target(identifier)[1]["product"])
            if any(url not in actual for url in (*old, *urls)):
                raise ValueError("Добавление ссылок не подтверждено. Повторите «Готово».")
            return len(actual)

    def replace_gallery(self, identifier, original, wanted):
        """Только удаление/перестановка существующих ссылок, без записи иных полей."""
        if (not isinstance(original, list) or not isinstance(wanted, list)
                or any(not isinstance(url, str) or not url or "\n" in url or "\r" in url
                       for url in (*original, *wanted))
                or Counter(wanted) - Counter(original)):
            raise ValueError("Некорректное изменение галереи")
        with self.lock:
            headers, row = self.media_target(identifier)
            current = media_links(row["product"])
            if current == wanted:
                return len(current)
            if current != original:
                raise GalleryConflict("Галерея изменена другим сотрудником. Обновите список файлов.")
            index, column = headers.index("Фото") + 1, ""
            while index:
                index, digit = divmod(index - 1, 26)
                column = chr(65 + digit) + column
            target = f"{self._range(self._catalog_title())}!{column}{row['row']}"
            self._request("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": [
                {"range": target, "values": [["\n".join(wanted)]]}]})
            if media_links(self.media_target(identifier)[1]["product"]) != wanted:
                raise GalleryConflict("Список файлов изменился во время записи. Обновите галерею.")
            return len(wanted)

    def prepend_media(self, identifier, urls):
        """Ставим новые ссылки первыми, сохраняем остальные и не дублируем при повторе."""
        if not urls or any(not isinstance(url, str) or not url.strip() or "\n" in url or "\r" in url
                           for url in urls):
            raise ValueError("Некорректные ссылки медиа")
        urls = list(dict.fromkeys(url.strip() for url in urls))
        with self.lock:
            headers, row = self.media_target(identifier)
            old = media_links(row["product"])
            updated = urls + [url for url in old if url not in urls]
            if updated == old:
                return len(old)
            if len(updated) > MAX_PRODUCT_MEDIA:
                raise ValueError("На один товар можно добавить до 30 файлов. Список медиа изменился; проверьте товар.")
            index, column = headers.index("Фото") + 1, ""
            while index:
                index, digit = divmod(index - 1, 26)
                column = chr(65 + digit) + column
            target = f"{self._range(self._catalog_title())}!{column}{row['row']}"
            self._request("POST", "/values:batchUpdate", json={
                "valueInputOption": "RAW", "data": [{"range": target, "values": [["\n".join(updated)]]}]})
            actual = media_links(self.media_target(identifier)[1]["product"])
            if actual != updated:
                raise ValueError("Главное фото не подтверждено. Повторите «Готово».")
            return len(actual)

    def free_id(self, reserved=()):
        _, rows = self.snapshot()
        counts = Counter(r["product"]["ID"] for r in rows)
        for row in rows:
            identifier = row["product"]["ID"]
            if (identifier.strip() and not identifier.startswith("=") and counts[identifier] == 1
                    and identifier not in reserved and row["free"]):
                return identifier
        raise ValueError("Нет свободного подготовленного ID. Заполните столбец A в свободных строках.")

    def state(self, identifier, expected):
        headers, rows = self.snapshot()
        selected = [r for r in rows if r["product"]["ID"] == identifier]
        if len(selected) != 1:
            raise ValueError("Зарезервированный ID исчез или повторяется в таблице")
        row = selected[0]
        def matches(field):
            actual, wanted = row["product"].get(field, ""), expected.get(field, "")
            if field == "Цвет":
                return normalize_colors(actual) == normalize_colors(wanted)
            if field in ("Цена", "Опт цена") and isinstance(wanted, (int, float)):
                try:
                    return Decimal(actual) == Decimal(str(wanted))
                except InvalidOperation:
                    return False
            return actual == wanted

        # Поля по умолчанию, которых нет в запросе записи, сохраняются как есть.
        if all(matches(k) for k in WRITE_FIELDS if k in expected or k in VACANCY_FIELDS):
            return "written", headers, row
        if row["free"]:
            return "free", headers, row
        raise ValueError("Строка ID уже изменена. Автоматическая перезапись запрещена; нужна проверка администратора.")

    def write_product(self, identifier, product):
        if not product or set(product) - WRITE_FIELDS:
            raise ValueError("Запрещённые поля при записи товара")
        if "Цвет" in product:
            product = dict(product, Цвет=normalize_colors(product["Цвет"]))
        with self.lock:
            state, headers, row = self.state(identifier, product)
            if state == "written":
                return
            data = []
            for field, value in product.items():
                index = headers.index(field) + 1
                column = ""
                while index:
                    index, digit = divmod(index - 1, 26)
                    column = chr(65 + digit) + column
                data.append({"range": f"{self._range(self._catalog_title())}!{column}{row['row']}",
                             "values": [[value]]})
            # RAW не превращает текст администратора/AI в формулы.
            self._request("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": data})
            if self.state(identifier, product)[0] != "written":
                raise ValueError("Запись не подтверждена. Повторите сохранение для проверки результата.")
