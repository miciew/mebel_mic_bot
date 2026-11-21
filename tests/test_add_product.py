"""Офлайн-проверки создания: настоящая логика, подменены только внешние API."""
import copy
import io
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage, DeleteMessage
from aiogram.types import Message, Update

from config import ADMIN_ID
from handlers import add_product
from services.product_parser import (PRODUCT_FIELDS, PROTECTED_FIELDS, validate_product,
                                     parse_product, apply_markup, format_product_edit, parse_product_edit,
                                     missing_important_fields)
from services.product_sheets import ProductSheets
from services.product_drafts import ProductDrafts
from services.product_creation import ProductCreation
from services.product_duplicates import find_duplicates
from services.product_media import validate_media, video_url
from services.dropbox_storage import DropboxStorage, content_hash, media_path
from services.channel_publisher import ChannelPublisher
from services.product_pricing import MATTRESS_IDS

HEADERS = ["ID", *PRODUCT_FIELDS, "Опт цена", "Фото", "Приоритет", "Хит продаж", "Показывать", "Публиковать в канал"]
PRODUCT = {"Название": "Мия", "Категория": "Кухня", "Размер": "390 см", "Цвет": "Белый", "Цена": "120000"}


def row(identifier, **values):
    values = dict(ID=identifier, Приоритет="1", **values)
    values.setdefault("Хит продаж", "Нет")
    values.setdefault("Показывать", "Да")
    values.setdefault("Публиковать в канал", "Опубликовать")
    return [values.get(h, "") for h in HEADERS]


def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def video():
    def box(kind, data):
        return (8 + len(data)).to_bytes(4, "big") + kind + data
    # Минимальный структурный fixture контейнера; не используется как воспроизводимое видео.
    handler = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
    movie = box(b"moov", box(b"trak", box(b"mdia", handler)))
    return box(b"ftyp", b"isom\x00\x00\x00\x00mp42") + movie + box(b"mdat", b"sample")


class MemorySheets(ProductSheets):
    def __init__(self, rows=None):
        super().__init__("https://docs.google.com/spreadsheets/d/offline/export?gid=0", "unused")
        self.title = "Товары"
        self.values = [HEADERS.copy(), *(rows if rows is not None else [row("READY-001"), row("READY-002")])]
        self.writes = []
        self.lose_response = False

    def _request(self, method, suffix="", **kwargs):
        if method == "GET":
            return {"values": copy.deepcopy(self.values)}
        if method != "POST" or suffix != "/values:batchUpdate":
            raise AssertionError("Only precise batchUpdate allowed")
        payload = kwargs["json"]
        assert payload["valueInputOption"] == "RAW"
        for cell in payload["data"]:
            match = re.search(r"!([A-Z]+)(\d+)$", cell["range"])
            col = 0
            for char in match[1]:
                col = col * 26 + ord(char) - 64
            assert col != 1 and HEADERS[col - 1] not in PROTECTED_FIELDS
            self.values[int(match[2]) - 1][col - 1] = cell["values"][0][0]
        self.writes.append(copy.deepcopy(payload))
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("response lost after commit")
        return {}


class ProductValidationTests(unittest.TestCase):
    def test_important_field_warnings_do_not_treat_zero_as_missing(self):
        value = {"Категория": "Кухня", "Название": "Анна", "Цена": 0, "Подкатегория": " ", "Цвет": None, "Размер": "nan"}
        self.assertEqual(missing_important_fields(value), ("Подкатегория", "Цвет", "Размер"))
        self.assertEqual(missing_important_fields({**PRODUCT, "Подкатегория": "Прямой"}), ())
        self.assertEqual(missing_important_fields({"Категория": "Кухня", "Название": "Анна"}),
                         ("Цена", "Подкатегория", "Цвет", "Размер"))
    def test_manual_text_roundtrip_and_reject_invalid_fields(self):
        product = apply_markup(validate_product(dict(PRODUCT, Описание="✅ Мия\n\nЦвет: строка описания\n➖ Текст")))
        text = format_product_edit(product)
        self.assertEqual(parse_product_edit(text), product)
        for invalid in ("ID: 100\n" + text, "Название: Другое\n" + text,
                        text.replace("Категория: Кухня", "Категория:"),
                        text.replace("Цвет: белый\n", ""),
                        text.replace("Опт цена: 120000", "Опт цена: -1")):
            with self.subTest(text=invalid), self.assertRaises(ValueError):
                parse_product_edit(invalid)

    def test_no_protected_or_unknown_fields(self):
        for field in (*PROTECTED_FIELDS, "Фото", "unexpected"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_product(dict(PRODUCT, **{field: "danger"}))

    def test_required_fields_and_bad_prices(self):
        for product in ({}, {"Название": "Мия"}, dict(PRODUCT, Цена="NaN"),
                        dict(PRODUCT, Цена="-1"), dict(PRODUCT, Цена=True), dict(PRODUCT, Цвет=[])):
            with self.subTest(product=product), self.assertRaises(ValueError):
                validate_product(product)

    def test_ai_markdown_preserves_cleaned_description_and_numeric_price(self):
        parsed = dict(PRODUCT, Цена=130000, Описание="Мия, комплектация: 2 шкафа")
        with patch("services.llm.ask_llm", return_value={"success": True, "content": "```json\n" + json.dumps(parsed) + "\n```"}):
            product = parse_product("✨ Мия, комплектация: 2 шкафа\nЦена: 100000 руб.")
        self.assertEqual(product["Описание"], parsed["Описание"])
        self.assertEqual(product["Цена"], 130000)

    def test_numeric_prices_and_markup(self):
        for price in ("80.000 ₽", "80 000", "80\u00a0000 руб.", "80 тыс", 80000):
            parsed = validate_product(dict(PRODUCT, Цена=price))
            self.assertEqual(parsed["Цена"], 80000)
            product = apply_markup(parsed)
            self.assertEqual(product["Опт цена"], 80000)
            self.assertEqual(product["Цена"], 104000)
            self.assertIsInstance(product["Цена"], int)
        for category in ("Стол", "Столы", "Стул", "Стулья", " СТУЛЬЯ "):
            product = apply_markup(validate_product(dict(PRODUCT, Категория=category, Цена=80000)))
            self.assertEqual(product["Цена"], 108000)

    def test_rounding_zero_missing_and_ambiguous_prices(self):
        self.assertEqual(apply_markup(validate_product(dict(PRODUCT, Цена=5)))["Цена"], 7)
        product = apply_markup(validate_product(dict(PRODUCT, Цена="100,50")))
        self.assertEqual(product["Опт цена"], 100.5)
        self.assertEqual(product["Цена"], 131)
        self.assertEqual(apply_markup(validate_product(dict(PRODUCT, Цена=0)))["Опт цена"], 0)
        product = apply_markup(validate_product(dict(PRODUCT, Цена="")))
        self.assertNotIn("Цена", product)
        self.assertNotIn("Опт цена", product)
        for price in ("от 80000", "80000 / 90000", "80,000", "1e5", "-100", True):
            with self.subTest(price=price), self.assertRaises(ValueError):
                validate_product(dict(PRODUCT, Цена=price))

    def test_ai_failure_or_malformed(self):
        for response in ({"success": False}, {"success": True, "content": "bad"},
                         {"success": True, "content": "[]"}):
            with patch("services.llm.ask_llm", return_value=response), self.assertRaises(ValueError):
                parse_product("Описание")

    def test_duplicate_normalization_and_hidden_records(self):
        existing = dict(PRODUCT, ID="HIDDEN", Размер="3.9 м", Показывать="Нет")
        result = find_duplicates(dict(PRODUCT, Название=" МИЯ "), [existing])
        self.assertEqual(result[0]["id"], "HIDDEN")
        self.assertTrue(find_duplicates(PRODUCT, [dict(PRODUCT, ID="BARE", Размер="390")]))

    def test_compound_dimensions_and_partial_axes(self):
        existing = dict(PRODUCT, ID="1", Размер="390x280x90")
        self.assertTrue(find_duplicates(dict(PRODUCT, Размер="длина 3.9 м ширина 2.8 м"), [existing]))
        self.assertFalse(find_duplicates(dict(PRODUCT, Размер="390x270x90"), [existing]))

    def test_distinct_variants_are_not_duplicates(self):
        for field, value in (("Размер", "280 см"), ("Цвет", "Чёрный"), ("Фабрика", "Другая")):
            existing = dict(PRODUCT, ID="1", Фабрика="Первая")
            candidate = dict(existing, **{field: value})
            self.assertEqual(find_duplicates(candidate, [existing]), [])
    def test_description_and_its_traits_are_not_compared_for_duplicates(self):
        product = dict(PRODUCT, Подкатегория="Прямой", Фабрика="Фабрика", Производитель="Ставрополь")
        for left, right in (("3 двери", "4 двери"), ("Механизм: еврокнижка", "Механизм: дельфин"),
                            ("Комплектация: 2 шкафа", "Комплектация: 3 шкафа"), ("", "Другой текст")):
            with self.subTest(left=left, right=right):
                result = find_duplicates(dict(product, Описание=left), [dict(product, ID="1", Описание=right)])
                self.assertEqual(len(result), 1)
                self.assertTrue(result[0]["exact"])

    def test_missing_properties_are_possible_not_exact_duplicate(self):
        result = find_duplicates({"Название": "Мия"}, [dict(PRODUCT, ID="1")])
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]["exact"])

    def test_duplicate_colors_are_unordered_sets_and_subsets_are_possible(self):
        product = dict(PRODUCT, Подкатегория="Угловой", Фабрика="Фабрика", Производитель="Ставрополь",
                       Цвет="Хаки, зелёный, золото")
        same = dict(product, ID="same", Цвет=" ЗОЛОТО,хаки , зеленый, Хаки ")
        result = find_duplicates(product, [same])
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["exact"])
        larger = dict(product, ID="larger", Цвет="Хаки, Зеленый, Дуб вотан, Золото")
        for left, right in ((product, larger), (larger, dict(product, ID="smaller"))):
            result = find_duplicates(left, [right])
            self.assertEqual(len(result), 1)
            self.assertFalse(result[0]["exact"])
        for color in ("Белый", "Хаки, серебро"):
            self.assertEqual(find_duplicates(product, [dict(product, ID="other", Цвет=color)]), [])
        result = find_duplicates(product, [dict(product, ID="unknown", Цвет="")])
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]["exact"])

    def test_lorina_two_shared_color_values_warn_about_mic00069(self):
        product = dict(PRODUCT, Название="Лорина", Подкатегория="Прямой", Размер="420",
                       Фабрика="Фараон - GOLD", Производитель="Ставрополь", Цена=96200,
                       Цвет="Белый, матовый, таксус, деревянный")
        existing = dict(product, ID="MIC00069", Цвет="Белый, Матовый, Такус")
        for color in (product["Цвет"], " ДЕРЕВЯННЫЙ, МАТОВЫЙ , белый, таксус, Белый "):
            with self.subTest(color=color):
                candidate = dict(product, Цвет=color)
                result = find_duplicates(candidate, [existing])
                self.assertEqual([match["id"] for match in result], ["MIC00069"])
                self.assertFalse(result[0]["exact"])
                reverse = find_duplicates(existing, [dict(candidate, ID="NEW")])
                self.assertEqual([match["id"] for match in reverse], ["NEW"])
                self.assertFalse(reverse[0]["exact"])

    def test_repeated_color_value_does_not_count_as_two_shared_values(self):
        product = dict(PRODUCT, Цвет="Белый, БЕЛЫЙ, серый")
        existing = dict(product, ID="other", Цвет="Белый, чёрный")
        self.assertEqual(find_duplicates(product, [existing]), [])
        self.assertEqual(find_duplicates(existing, [product]), [])

    def test_two_shared_colors_do_not_override_other_variant_conflicts(self):
        product = dict(PRODUCT, Подкатегория="Прямой", Фабрика="Фараон - GOLD",
                       Производитель="Ставрополь", Размер="420", Цвет="Белый, матовый, таксус")
        existing = dict(product, ID="other", Цвет="Белый, матовый, серый")
        for field, value in (("Название", "Другая модель"), ("Категория", "Шкаф"),
                             ("Подкатегория", "Угловой"), ("Фабрика", "Другая фабрика"),
                             ("Производитель", "Москва"), ("Размер", "480")):
            with self.subTest(field=field):
                self.assertEqual(find_duplicates(product, [dict(existing, **{field: value})]), [])

    def test_content_not_filename_defines_media(self):
        self.assertEqual(validate_media(picture()), ("photo", "png"))
        self.assertEqual(validate_media(video()), ("video", "mp4"))
        for data in (b"<html>not a photo</html>", b"", video()[:-1], b"1234ftypisom",
                     video().replace(b"vide", b"soun")):
            with self.assertRaises(ValueError):
                validate_media(data)

    def test_path_fallback_sanitization_and_sequence(self):
        path = media_path(dict(PRODUCT, Название="Мия/тест"), "READY-001", 2, "mp4")
        self.assertEqual(path, "/Мебель/Общие/Кухня_Мия_тест_READY-001_02.mp4")
        self.assertTrue(video_url("https://www.dropbox.com/s/a/file.mp4?raw=1"))


class SheetsCreationTests(unittest.TestCase):
    def test_missing_wholesale_column_is_reported_before_writing(self):
        sheets = MemorySheets()
        sheets.values[0][HEADERS.index("Опт цена")] = ""
        with self.assertRaisesRegex(ValueError, "Опт цена"):
            sheets.products()
        self.assertEqual(sheets.writes, [])

    def test_first_truly_free_prepared_id(self):
        sheets = MemorySheets([row("", Название="Без ID"), row("P1", Цвет="частично"), row("P2"), row("P3")])
        self.assertEqual(sheets.free_id(), "P1")
        self.assertEqual(sheets.free_id(["P1"]), "P2")

    def test_duplicate_and_formula_ids_not_used(self):
        sheets = MemorySheets([row("DUP"), row("DUP"), row("=ROW()"), row("VALID")])
        self.assertEqual(sheets.free_id(), "VALID")

    def test_formula_in_price_is_occupied_but_other_columns_are_ignored(self):
        sheets = MemorySheets([row("FORMULA", Цена='=IF(1,"","")'), row("EXTRA") + ["occupied"], row("OK")])
        self.assertEqual(sheets.free_id(), "EXTRA")

    def test_each_required_empty_field_blocks_occupied_rows(self):
        for field in ("Категория", "Название", "Цена", "Описание", "Фото"):
            with self.subTest(field=field):
                sheets = MemorySheets([row("OCCUPIED", **{field: "данные"}), row("FREE")])
                self.assertEqual(sheets.free_id(), "FREE")

    def test_defaults_are_preserved_when_not_in_write_payload(self):
        sheets = MemorySheets([row("DEFAULTS", Материал="ЛДСП", Наличие="Да", Стиль="Классика")])
        self.assertEqual(sheets.free_id(), "DEFAULTS")
        self.assertEqual(sheets.products(), [])
        payload = dict(PRODUCT, Фото="https://example.test/photo.png")
        sheets.write_product("DEFAULTS", payload)
        self.assertEqual(sheets.state("DEFAULTS", payload)[0], "written")
        for field, value in (("Материал", "ЛДСП"), ("Наличие", "Да"), ("Стиль", "Классика")):
            self.assertEqual(sheets.values[1][HEADERS.index(field)], value)

    def test_no_free_ids_never_appends(self):
        sheets = MemorySheets([row("FULL", **PRODUCT), row("")])
        with self.assertRaises(ValueError):
            sheets.free_id()
        self.assertEqual(sheets.writes, [])

    def test_precise_write_preserves_id_and_statuses(self):
        sheets = MemorySheets()
        before = copy.deepcopy(sheets.values)
        sheets.write_product("READY-001", dict(PRODUCT, Фото="https://example.test/a.png"))
        for i, header in enumerate(HEADERS):
            if header in PROTECTED_FIELDS:
                self.assertEqual(sheets.values[1][i], before[1][i])
        self.assertEqual(sheets.values[2], before[2])
        sheets.write_product("READY-001", dict(PRODUCT, Фото="https://example.test/a.png"))
        self.assertEqual(len(sheets.writes), 1)

    def test_moved_row_found_again_by_id(self):
        sheets = MemorySheets()
        identifier = sheets.free_id()
        sheets.values[1], sheets.values[2] = sheets.values[2], sheets.values[1]
        sheets.write_product(identifier, PRODUCT)
        self.assertEqual(sheets.values[2][HEADERS.index("Название")], "Мия")

    def test_concurrent_manual_edit_prevents_overwrite(self):
        sheets = MemorySheets()
        sheets.values[1][HEADERS.index("Название")] = "Вручную"
        with self.assertRaises(ValueError):
            sheets.write_product("READY-001", PRODUCT)
        self.assertEqual(sheets.writes, [])

    def test_forbidden_write_fields_rejected(self):
        for field in PROTECTED_FIELDS:
            with self.assertRaises(ValueError):
                MemorySheets().write_product("READY-001", dict(PRODUCT, **{field: "new"}))


class MattressPricingTests(unittest.TestCase):
    def setUp(self):
        self.mattresses = [
            {"ID": identifier, "Категория": "Матрас", "Подкатегория": "Простой",
             "Размер": f"{width}*{length}", "Опт цена": f"р.{price:,}".replace(",", "\u00a0"),
             "Цена": 99999, "Показывать": "Нет"}
            for ((width, length), identifier), price in zip(MATTRESS_IDS.items(), (4400, 5300, 7000, 7100))
        ]

    def product(self, **fields):
        return {"Категория": "Кровать", "Название": "Анна", "Цена": 10000, **fields}

    def test_all_sizes_categories_and_wholesale_source(self):
        for category in ("Кровать", "Кровати", "Спальня", "Спальни"):
            for mattress in self.mattresses:
                with self.subTest(category=category, size=mattress["Размер"]):
                    product = self.product(Категория=category, Описание="Спальное место: " + mattress["Размер"])
                    original = copy.deepcopy(product)
                    result = apply_markup(product, self.mattresses)
                    wholesale = int(mattress["Опт цена"][2:].replace("\u00a0", ""))
                    self.assertEqual(result["Цена"], (10000 + wholesale) * 13 // 10)
                    self.assertEqual(result["Опт цена"], 10000)
                    self.assertEqual(product, original)

    def test_size_formats_units_and_reversed_sides(self):
        for size in ("90*200", "200х90", "90 × 200 см", "0,9*2 м", "900х2000 мм", "900х2000", "90/200"):
            with self.subTest(size=size):
                result = apply_markup(self.product(Размер=size), self.mattresses)
                self.assertEqual(result["Цена"], 18720)

    def test_missing_size_defaults_and_bedroom_wardrobe_is_ignored(self):
        for product in (self.product(), self.product(Категория="Спальня", Размер="270*237*60"),
                        self.product(Категория="Спальня", Размер="270*237*60",
                                     Описание="Шкаф 270*237*60\nКровать\nВ1300хД2120хГ2200мм")):
            self.assertEqual(apply_markup(product, self.mattresses)["Цена"], 22230)

    def test_explicit_sleeping_size_overrides_overall_dimensions(self):
        product = self.product(Размер="210*170*100", Описание="Габариты 210*170*100\nСпальное место: 160*200")
        self.assertEqual(apply_markup(product, self.mattresses)["Цена"], 22100)
        product = self.product(Категория="Спальня", Размер="270*237*60")
        for description in ("Шкаф 270*237*60\nКровать 120*200", "Размер матраса\n2000х1200мм"):
            self.assertEqual(apply_markup(product, self.mattresses, description=description)["Цена"], 19890)

    def test_bed_label_size_is_used_without_confusing_overall_dimensions(self):
        for category in ("Спальня", "Кровать"):
            for label in ("Кровать", "Спальное место"):
                for size, expected in (("180*200", 22230), ("90*200", 18720), ("160*200", 22100)):
                    for text in (f"*{label} ({size}):* 2400*2200*1110мм",
                                 f"{label}: {size}, габариты 2400*2200*1110 мм",
                                 f"{label}:\n{size}\nГабариты: 2400*2200*1110 мм"):
                        with self.subTest(category=category, text=text):
                            product = self.product(Категория=category, Размер="271*229*60")
                            self.assertEqual(apply_markup(product, self.mattresses, description=text)["Цена"], expected)
                            self.assertEqual(apply_markup(dict(product, Описание=text), self.mattresses)["Цена"], expected)

    def test_no_sleeping_size_defaults_even_if_overall_dimensions_are_present(self):
        for category in ("Спальня", "Кровать"):
            for description in ("Кровать: 2400*2200*1110мм", "Спальное место:",
                                "Спальное место: неизвестно", "Кровать:\nШкаф: 270*60",
                                "Кровать с подъёмным механизмом", ""):
                with self.subTest(category=category, description=description):
                    product = self.product(Категория=category, Размер="240*220*111", Описание=description)
                    self.assertEqual(apply_markup(product, self.mattresses)["Цена"], 22230)
        self.assertEqual(apply_markup(self.product(Размер="160"), self.mattresses)["Цена"], 22230)

    def test_unknown_or_conflicting_sleeping_sizes_require_clarification(self):
        for fields in ({"Размер": "140*200"}, {"Описание": "Спальное место: 90*200 или 120*200"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                apply_markup(self.product(**fields), self.mattresses)

    def test_missing_duplicate_wrong_mattress_and_bad_wholesale_stop_calculation(self):
        mattress = self.mattresses[0]
        catalogs = [[], [mattress, mattress], [dict(mattress, Категория="Кровать")],
                    [dict(mattress, Подкатегория="Ортопедический")], [dict(mattress, Размер="120*200")]]
        catalogs.extend([[dict(mattress, **{"Опт цена": value})] for value in (None, "", "-1", "от 4400")])
        for catalog in catalogs:
            with self.subTest(catalog=catalog), self.assertRaises(ValueError):
                apply_markup(self.product(Размер="90*200"), catalog)

    def test_decimal_sum_is_rounded_only_after_markup(self):
        mattress = dict(self.mattresses[0], **{"Опт цена": "4400,25"})
        result = apply_markup(self.product(Размер="90*200", Цена="10000,25"), [mattress])
        self.assertEqual(result["Цена"], 18721)
        self.assertEqual(result["Опт цена"], 10000.25)


class CreationJourneys(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "drafts.db"
        self.store = ProductDrafts(self.path)
        self.sheets = MemorySheets()
        self.storage = Mock()
        self.storage.upload.side_effect = lambda path, data: "https://dropbox.test" + path + "?raw=1"
        self.creator = ProductCreation(self.sheets, self.storage, self.store, parser=lambda *args: dict(PRODUCT))
        self.bot = SimpleNamespace(download=AsyncMock(side_effect=self.download))

    async def download(self, file_id, destination):
        destination.write(video() if file_id == "video" else picture())

    def message(self, identifier, text="", media=None):
        return SimpleNamespace(message_id=identifier, text=text, caption=None,
                               photo=[SimpleNamespace(file_id=media, file_size=100)] if media else [],
                               video=None, document=None)

    async def review(self):
        self.store.create(ADMIN_ID, ADMIN_ID)
        self.creator.collect(ADMIN_ID, self.message(1, "Мия, кухня 390 см", "photo"))
        draft = self.creator.collect(ADMIN_ID, self.message(2, media="video"))
        draft["received_at"] = 0
        self.store.put(ADMIN_ID, draft)
        return await self.creator.prepare(ADMIN_ID, draft)

    async def test_full_flow_with_photo_and_video(self):
        draft = await self.review()
        result = await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(result["identifier"], "READY-001")
        urls = self.sheets.values[1][HEADERS.index("Фото")].splitlines()
        self.assertEqual(len(urls), 2)
        self.assertIn("_01.png", urls[0])
        self.assertIn("_02.mp4", urls[1])

    async def test_markup_in_preview_numeric_write_and_retry(self):
        draft = await self.review()
        self.assertEqual(draft["product"]["Опт цена"], 120000)
        self.assertEqual(draft["product"]["Цена"], 156000)
        self.assertEqual((await self.creator.prepare(ADMIN_ID, draft))["product"]["Цена"], 156000)
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        result = await self.creator.save(self.bot, ADMIN_ID, self.creator.current(ADMIN_ID))
        self.assertEqual(result["product"]["Цена"], 156000)
        self.assertEqual(len(self.sheets.writes), 1)
        for field, expected in (("Цена", 156000), ("Опт цена", 120000)):
            cell = self.sheets.values[1][HEADERS.index(field)]
            self.assertEqual(cell, expected)
            self.assertIsInstance(cell, int)

    async def test_no_save_on_ai_preview(self):
        await self.review()
        self.assertEqual(self.sheets.writes, [])
        self.storage.upload.assert_not_called()

    async def test_bed_mattress_preview_manual_size_change_and_save_retry(self):
        self.sheets.values.append(row("MIC00514", Категория="Матрас", Подкатегория="Простой",
                                      Размер="90*200", **{"Опт цена": "р.4\u00a0400"}))
        self.sheets.values.append(row("MIC00516", Категория="Матрас", Подкатегория="Простой",
                                      Размер="160*200", **{"Опт цена": 7000}))
        self.creator.parser = lambda *args: {"Категория": "Кровать", "Название": "Анна",
                                             "Цена": 10000, "Размер": "90*200"}
        draft = await self.review()
        self.assertEqual(draft["product"]["Цена"], 18720)
        self.assertEqual((await self.creator.prepare(ADMIN_ID, draft))["product"]["Цена"], 18720)
        self.creator.edit(ADMIN_ID, draft)
        text = format_product_edit(dict(draft["product"], Размер="160*200"))
        self.creator.collect_edit(ADMIN_ID, draft, self.message(3, text))
        draft = await self.creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(draft["product"]["Цена"], 18720)
        self.assertEqual(draft["product"]["Опт цена"], 10000)
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        result = await self.creator.save(self.bot, ADMIN_ID, self.creator.current(ADMIN_ID))
        self.assertEqual(result["product"]["Цена"], 18720)
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.sheets.values[1][HEADERS.index("Цена")], 18720)

    async def test_manual_bedroom_price_and_other_edits_do_not_recalculate(self):
        self.sheets.values.append(row("MIC00516", Категория="Матрас", Подкатегория="Простой",
                                      Размер="160*200", **{"Опт цена": 6200}))
        self.creator.parser = lambda *args: {"Категория": "Спальня", "Название": "Amorella",
                                             "Цена": 79000, "Размер": "180*228*57",
                                             "Описание": "Кровать: 160х200см"}
        draft = await self.review()
        self.assertEqual(draft["product"]["Цена"], 110760)
        self.sheets.values.pop()  # Ручная цена не требует доступного матраса.
        for index, changes in enumerate(({"Цена": 132000},
                                         {"Размер": "90*200", "Описание": "Кровать: 90*200", "Цвет": "белый"}), 3):
            self.creator.edit(ADMIN_ID, draft)
            self.creator.collect_edit(ADMIN_ID, draft, self.message(
                index, format_product_edit(dict(draft["product"], **changes))))
            draft = await self.creator.apply_edit(ADMIN_ID, draft)
            self.assertEqual(draft["product"]["Цена"], 132000)
            self.assertEqual(draft["product"]["Опт цена"], 79000)

    async def test_new_bedroom_wholesale_change_recalculates_price(self):
        self.sheets.values.append(row("MIC00516", Категория="Матрас", Подкатегория="Простой",
                                      Размер="160*200", **{"Опт цена": 6200}))
        self.creator.parser = lambda *args: {"Категория": "Спальня", "Название": "Amorella",
                                             "Цена": 79000, "Описание": "Кровать: 160*200"}
        draft = await self.review()
        self.creator.edit(ADMIN_ID, draft)
        self.creator.collect_edit(ADMIN_ID, draft, self.message(3, format_product_edit(
            dict(draft["product"], Цена=132000, **{"Опт цена": 80000}))))
        draft = await self.creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(draft["product"]["Цена"], 112060)
        self.assertEqual(draft["product"]["Опт цена"], 80000)

    async def test_bed_invalid_mattress_keeps_draft_before_upload_or_write(self):
        self.creator.parser = lambda *args: {"Категория": "Кровать", "Название": "Анна", "Цена": 10000}
        with self.assertRaisesRegex(ValueError, "MIC00517"):
            await self.review()
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "collecting")
        self.storage.upload.assert_not_called()
        self.assertEqual(self.sheets.writes, [])

    async def test_bedroom_screenshot_description_reaches_review_with_mattress(self):
        self.sheets.values.append(row("MIC00517", Категория="Матрас", Подкатегория="Простой",
                                      Размер="180*200", **{"Опт цена": 7000}))
        description = ("Спальня Джулия стайл с ПМ 6дв\n"
                       "Комплектация:\nКровать (180*200): 2400*2200*1110мм\n"
                       "Тумба прикроватная: 670*502*444мм\nШкаф 6-дверный: 2716*600*2292мм")
        self.creator.parser = lambda *args: {"Категория": "Спальня", "Название": "Джулия",
                                             "Цена": 159600, "Размер": "271,6*229,2*60",
                                             "Описание": description}
        self.store.create(ADMIN_ID, ADMIN_ID)
        draft = self.creator.collect(ADMIN_ID, self.message(1, description, "photo"))
        draft["received_at"] = 0
        self.store.put(ADMIN_ID, draft)
        draft = await self.creator.prepare(ADMIN_ID, draft)
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(draft["product"]["Цена"], 216580)
        self.assertEqual(draft["product"]["Опт цена"], 159600)
        self.assertEqual(draft["product"]["Размер"], "271,6*229,2*60")
        self.creator.edit(ADMIN_ID, draft)
        self.creator.collect_edit(ADMIN_ID, draft, self.message(2, format_product_edit(draft["product"])))
        draft = await self.creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(draft["product"]["Цена"], 216580)
        self.assertEqual(self.sheets.writes, [])

    async def test_legacy_review_gets_new_prices_before_save(self):
        draft = await self.review()
        draft['product'] = dict(PRODUCT)
        self.store.put(ADMIN_ID, draft)
        result = await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result['stage'], 'review')
        self.assertEqual(result['product']['Опт цена'], 120000)
        self.assertEqual(result['product']['Цена'], 156000)
        self.storage.upload.assert_not_called()
        self.assertEqual(self.sheets.writes, [])

    async def test_legacy_saving_keeps_id_and_requests_confirmation(self):
        draft = await self.review()
        draft['product'] = dict(PRODUCT)
        self.store.reserve(ADMIN_ID, draft, self.sheets.base, 'READY-001')
        result = await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result['identifier'], 'READY-001')
        self.assertEqual(result['product']['Цена'], 156000)
        self.storage.upload.assert_not_called()

    async def test_legacy_uncertain_write_is_not_changed(self):
        draft = await self.review()
        draft['product'] = dict(PRODUCT)
        draft['write_attempted'] = True
        self.store.reserve(ADMIN_ID, draft, self.sheets.base, 'READY-001')
        with self.assertRaisesRegex(ValueError, 'Старый черновик'):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(draft['product']['Цена'], '120000')

    async def test_invalid_second_file_prevents_all_uploads_and_reservation(self):
        draft = await self.review()
        async def download(file_id, destination):
            destination.write(b"invalid" if file_id == "video" else picture())
        self.bot.download.side_effect = download
        with self.assertRaises(ValueError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        self.storage.upload.assert_not_called()
        self.assertEqual(self.store.reservations(self.sheets.base), [])
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "review")

    async def test_duplicate_reservation_from_second_store_rejected(self):
        draft = await self.review()
        self.store.reserve(ADMIN_ID, draft, self.sheets.base, "READY-001")
        other = ProductDrafts(self.path)
        other_draft = other.create(999, 999)
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            other.reserve(999, other_draft, self.sheets.base, "READY-001")

    async def test_cancel_after_unknown_write_does_not_claim_cancelled(self):
        draft = await self.review()
        self.sheets.write_product = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        with self.assertRaisesRegex(ValueError, "не подтверждён"):
            await self.creator.cancel(ADMIN_ID, self.creator.current(ADMIN_ID))
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "saving")

    async def test_double_message_and_ordered_album(self):
        self.store.create(ADMIN_ID, ADMIN_ID)
        for i in (3, 1, 2, 2):
            draft = self.creator.collect(ADMIN_ID, self.message(i, media="photo"))
        self.assertEqual([m["message"] for m in draft["media"]], [1, 2, 3])

    async def test_stale_button_rejected(self):
        initial = self.store.create(ADMIN_ID, ADMIN_ID)
        self.creator.collect(ADMIN_ID, self.message(1, "text"))
        with self.assertRaises(ValueError):
            self.creator.current(ADMIN_ID, initial["token"], initial["revision"])

    async def test_missing_description_media_and_album_in_progress(self):
        draft = self.store.create(ADMIN_ID, ADMIN_ID)
        with self.assertRaises(ValueError):
            await self.creator.prepare(ADMIN_ID, draft)
        draft = self.creator.collect(ADMIN_ID, self.message(1, "text"))
        draft["received_at"] = 0
        with self.assertRaises(ValueError):
            await self.creator.prepare(ADMIN_ID, draft)
        draft = self.creator.collect(ADMIN_ID, self.message(2, media="photo"))
        with self.assertRaisesRegex(ValueError, "альбома"):
            await self.creator.prepare(ADMIN_ID, draft)

    async def test_duplicate_requires_explicit_override(self):
        self.sheets.values.append(row("OLD", **PRODUCT))
        draft = await self.review()
        self.assertEqual(draft["duplicates"][0]["id"], "OLD")
        result = await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(result["stage"], "review")
        self.storage.upload.assert_not_called()
        result = await self.creator.save(self.bot, ADMIN_ID, result, allow_duplicate=True)
        self.assertEqual(result["stage"], "complete")

    async def test_new_duplicate_after_preview_requires_new_confirmation(self):
        draft = await self.review()
        self.sheets.values.append(row("LATE", **PRODUCT))
        result = await self.creator.save(self.bot, ADMIN_ID, draft, allow_duplicate=True)
        self.assertEqual(result["stage"], "review")
        self.assertEqual(result["duplicates"][0]["id"], "LATE")
        self.assertEqual(self.sheets.writes, [])

    async def test_restart_after_partial_upload_does_not_reupload_first(self):
        draft = await self.review()
        self.storage.upload.side_effect = ["https://test/one.png", TimeoutError("lost")]
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        creator = ProductCreation(self.sheets, self.storage, ProductDrafts(self.path))
        self.storage.upload.side_effect = ["https://test/two.mp4"]
        result = await creator.save(self.bot, ADMIN_ID, creator.current(ADMIN_ID))
        self.assertEqual(result["identifier"], "READY-001")
        self.assertEqual(self.storage.upload.call_count, 3)
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_lost_sheets_response_reconciles_without_second_write(self):
        draft = await self.review()
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        result = await self.creator.save(self.bot, ADMIN_ID, self.creator.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.storage.upload.call_count, 2)

    async def test_cancel_after_uncertain_write_reports_existing_product(self):
        draft = await self.review()
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        result = await self.creator.cancel(ADMIN_ID, self.creator.current(ADMIN_ID))
        self.assertIn("уже сохранён", result)

    async def test_missing_dropbox_config_leaves_review_and_no_reserved_id(self):
        draft = await self.review()
        self.creator.storage = DropboxStorage()
        with self.assertRaisesRegex(ValueError, "DROPBOX"):
            await self.creator.save(self.bot, ADMIN_ID, draft)
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "review")
        self.assertEqual(self.store.reservations(self.sheets.base), [])

    async def test_edit_preserves_media_reset_clears_them(self):
        draft = await self.review()
        self.creator.edit(ADMIN_ID, draft)
        self.assertEqual(len(self.creator.current(ADMIN_ID)["media"]), 2)
        self.creator.discard_edit(ADMIN_ID, draft)
        self.creator.edit(ADMIN_ID, draft, clear_media=True)
        self.assertEqual(self.creator.current(ADMIN_ID)["media"], [])

    async def test_manual_edit_restart_prices_duplicates_and_no_ai(self):
        draft = await self.review()
        before = copy.deepcopy(draft)
        self.creator.edit(ADMIN_ID, draft)
        text = format_product_edit(dict(draft["product"], Название="Исправленное", Цвет="Красный",
                                        Описание="✅ Название\n\n➖ Первая строка\nЦена: строка внутри описания"))
        first, second = text.split("Описание:", 1)
        def message(identifier, value):
            return SimpleNamespace(message_id=identifier, text=value, photo=[], video=None, document=None)
        self.creator.collect_edit(ADMIN_ID, draft, message(100, first + "Описание:"))
        restarted_store = ProductDrafts(self.store.path)
        creator = ProductCreation(self.sheets, self.creator.storage, restarted_store,
                                  parser=Mock(side_effect=AssertionError("AI must not be called")))
        draft = creator.current(ADMIN_ID)
        creator.collect_edit(ADMIN_ID, draft, message(101, second.lstrip()))
        # A real match for the corrected name must be discovered again.
        existing = dict(draft["product"], Название="Исправленное", Цвет="Красный", ID="MATCH")
        with patch.object(self.sheets, "products", return_value=[existing]):
            edited = await creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(edited["stage"], "review")
        self.assertEqual(edited["media"], before["media"])
        self.assertEqual(edited["product"]["Название"], "Исправленное")
        self.assertEqual(edited["product"]["Цена"], before["product"]["Цена"])
        self.assertEqual(edited["product"]["Опт цена"], before["product"]["Опт цена"])
        self.assertIn("\n\n➖ Первая строка\nЦена:", edited["product"]["Описание"])
        self.assertEqual(edited["duplicates"][0]["id"], "MATCH")
        creator.parser.assert_not_called()

    async def test_invalid_edit_preserves_product_and_can_be_replaced(self):
        draft = await self.review()
        before = copy.deepcopy(draft)
        self.creator.edit(ADMIN_ID, draft)
        def message(identifier, value):
            return SimpleNamespace(message_id=identifier, text=value, photo=[], video=None, document=None)
        bad = format_product_edit(dict(draft["product"], Цена="-1"))
        self.creator.collect_edit(ADMIN_ID, draft, message(100, bad))
        with self.assertRaises(ValueError):
            await self.creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(self.creator.current(ADMIN_ID)["product"], before["product"])
        self.assertEqual(draft["stage"], "editing")
        good = format_product_edit(dict(draft["product"], Цена=200, **{"Опт цена": ""}))
        self.creator.collect_edit(ADMIN_ID, draft, message(101, good))
        edited = await self.creator.apply_edit(ADMIN_ID, draft)
        self.assertEqual(edited["product"]["Цена"], 200)
        self.assertNotIn("Опт цена", edited["product"])
        saved = await self.creator.save(self.bot, ADMIN_ID, edited)
        self.assertEqual(saved["stage"], "complete")
        self.assertEqual(saved["product"]["Цена"], 200)

    async def test_discard_edit_restores_review_and_stale_buttons_rejected(self):
        draft = await self.review()
        before = copy.deepcopy(draft)
        self.creator.edit(ADMIN_ID, draft)
        self.creator.discard_edit(ADMIN_ID, draft)
        self.assertEqual(draft["product"], before["product"])
        self.assertEqual(draft["media"], before["media"])
        self.assertEqual(draft["stage"], "review")
        with self.assertRaises(ValueError):
            self.creator.current(ADMIN_ID, before["token"], before["revision"])

    async def test_cancelled_operation_history_preserved(self):
        draft = await self.review()
        await self.creator.cancel(ADMIN_ID, draft)
        self.store.create(ADMIN_ID, ADMIN_ID)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM product_draft_history").fetchone()[0], 1)

    async def test_single_and_mixed_video_publication(self):
        bot = SimpleNamespace(send_video=AsyncMock(return_value="video"), send_photo=AsyncMock(return_value="photo"),
                              send_media_group=AsyncMock(return_value=["photo", "video"]))
        op = {"kind": "photos", "start": 0, "end": 1, "caption": "Товар"}
        self.assertEqual(await ChannelPublisher._send(bot, 1, op, [video()]), ["video"])
        op["end"] = 2
        await ChannelPublisher._send(bot, 1, op, [picture(), video()])
        media = bot.send_media_group.call_args.kwargs["media"]
        self.assertEqual([item.type for item in media], ["photo", "video"])
        self.assertEqual(media[0].caption, "Товар")
        self.assertIsNone(media[1].caption)


class BuyerVideoTests(unittest.IsolatedAsyncioTestCase):
    async def test_details_still_show_description_when_all_media_fail(self):
        from handlers import dialog
        message = SimpleNamespace(answer=AsyncMock(), chat=SimpleNamespace(type="private"))
        callback = SimpleNamespace(from_user=SimpleNamespace(id=1), data="product:details:1",
                                   message=message, answer=AsyncMock())
        product = dict(PRODUCT, ID="1", Фото="https://test/bad")
        with (patch.object(dialog, "typing", new=AsyncMock()),
              patch.object(dialog, "check_product_message", new=AsyncMock(return_value=True)),
              patch.object(dialog, "get_search_results", return_value=[product]),
              patch.object(dialog, "find_current_product", return_value=product),
              patch.object(dialog, "format_product_details", return_value="Описание"),
              patch.object(dialog, "send_detail_media", new=AsyncMock(return_value=[1])),
              patch.object(dialog, "send_card_text", new=AsyncMock()) as text_sender,
              patch.object(dialog, "remember_product_message")):
            await dialog.product_details(callback)
        text_sender.assert_awaited_once_with(message, "Описание")
        self.assertIn("№ 1", message.answer.call_args_list[0].args[0])
        self.assertIn("Вернуться", message.answer.call_args_list[-1].args[0])

    async def test_first_media_can_be_video(self):
        from handlers import dialog
        target = SimpleNamespace(from_user=SimpleNamespace(id=1), chat=SimpleNamespace(type="private"),
                                 answer_video=AsyncMock(), answer_photo=AsyncMock())
        product = dict(PRODUCT, ID="1", Фото="https://test/one.mp4?raw=1")
        with (patch.object(dialog, "typing", new=AsyncMock()),
              patch.object(dialog, "format_product", return_value="Кухня Мия"),
              patch.object(dialog, "product_keyboard", return_value=None),
              patch.object(dialog, "remember_product_message")):
            await dialog.send_product(target, product)
        target.answer_video.assert_awaited_once()
        target.answer_photo.assert_not_awaited()
        self.assertEqual(target.answer_video.call_args.kwargs["caption"], "Кухня Мия")

    async def test_details_send_mixed_album_in_original_order(self):
        from handlers import dialog
        message = SimpleNamespace(answer_video=AsyncMock(), answer_photo=AsyncMock(),
                                  answer_media_group=AsyncMock(), answer=AsyncMock(), chat=SimpleNamespace(type="private"))
        callback = SimpleNamespace(from_user=SimpleNamespace(id=1), data="product:details:1",
                                   message=message, answer=AsyncMock())
        product = dict(PRODUCT, ID="1", Фото="https://test/a.png\nhttps://test/b.mp4")
        with (patch("services.product_detail_media.download_photos", new=AsyncMock(side_effect=[[picture()], [video()]])),
              patch.object(dialog, "typing", new=AsyncMock()),
              patch.object(dialog, "check_product_message", new=AsyncMock(return_value=True)),
              patch.object(dialog, "get_search_results", return_value=[product]),
              patch.object(dialog, "find_current_product", return_value=product),
              patch.object(dialog, "format_product_details", return_value="Описание"),
              patch.object(dialog, "send_card_text", new=AsyncMock()),
              patch.object(dialog, "remember_product_message")):
            await dialog.product_details(callback)
        media = message.answer_media_group.call_args.kwargs["media"]
        self.assertEqual([item.type for item in media], ["photo", "video"])


class DropboxTests(unittest.TestCase):
    def test_shared_link_missing_scope_has_actionable_message(self):
        storage = DropboxStorage(access_token="offline-token")
        storage.session.post = Mock(return_value=SimpleNamespace(
            ok=False, status_code=400, text='This token does not have the required scope sharing.write'))
        with self.assertRaisesRegex(ValueError, "sharing.write"):
            storage.public_link("/a.png")

    def test_api_error_detail_redacts_credentials(self):
        storage = DropboxStorage("app-key", "app-secret", access_token="sl.offline-token")
        storage.session.post = Mock(return_value=SimpleNamespace(
            ok=False, status_code=400, text='Invalid argument app-secret sl.offline-token app-key'))
        with self.assertRaises(ValueError) as raised:
            storage.public_link("/a.png")
        self.assertIn("Invalid argument", str(raised.exception))
        for secret in ("app-secret", "sl.offline-token", "app-key"):
            self.assertNotIn(secret, str(raised.exception))

    def test_access_token_in_refresh_setting_rejected_without_request(self):
        storage = DropboxStorage("key", "secret", "sl.offline-example")
        storage.session.post = Mock()
        with self.assertRaisesRegex(ValueError, "DROPBOX_ACCESS_TOKEN"):
            storage._token()
        storage.session.post.assert_not_called()

    def test_refresh_auth_errors_have_safe_actionable_messages(self):
        for error, message in (("invalid_grant", "refresh token"), ("invalid_client", "APP_KEY")):
            storage = DropboxStorage("key", "secret", "refresh-example")
            storage.session.post = Mock(return_value=SimpleNamespace(
                ok=False, status_code=400, json=lambda: {"error": error, "error_description": "secret-do-not-display"}))
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, message) as raised:
                storage._token()
            self.assertNotIn("secret-do-not-display", str(raised.exception))

    def test_upload_conflict_recovers_same_content_and_public_link(self):
        storage = DropboxStorage(access_token="offline")
        calls = []
        def request(route, payload, **kwargs):
            calls.append(route)
            if route == "files/create_folder_v2":
                return {"metadata": {}}
            if route == "files/upload":
                return None
            if route == "files/get_metadata":
                return {"content_hash": content_hash(picture())}
            return {"url": "https://www.dropbox.com/s/x/a.png?dl=0", "link_permissions": {"resolved_visibility": {".tag": "public"}}}
        storage._request = request
        self.assertIn("raw=1", storage.upload("/Мебель/Общие/a.png", picture()))
        self.assertEqual(calls.count("files/upload"), 1)

    def test_conflict_with_other_content_never_overwrites(self):
        storage = DropboxStorage(access_token="offline")
        storage._request = Mock(side_effect=[{}, {}, None, {"content_hash": "different"}])
        with self.assertRaisesRegex(ValueError, "Перезапись запрещена"):
            storage.upload("/Мебель/Общие/a.png", picture())

    def test_non_public_link_rejected(self):
        storage = DropboxStorage(access_token="offline")
        storage._request = Mock(return_value={"url": "https://private", "link_permissions": {"resolved_visibility": {".tag": "team_only"}}})
        with self.assertRaisesRegex(ValueError, "публичную"):
            storage.public_link("/a")


class AddProductRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_highlights_missing_important_fields_without_blocking_save(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product={"Категория": "Кухня", "Название": "Анна"},
                     media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        before = copy.deepcopy(draft["product"])
        await self.send("/add_product")
        sent = [call.args[1] for call in self.bot.session.make_request.call_args_list if isinstance(call.args[1], SendMessage)]
        text = "\n".join(method.text for method in sent)
        for field in ("Цена", "Подкатегория", "Цвет", "Размер"):
            self.assertIn(f"⚠️ {field}: пусто", text)
        self.assertIn("можно", text.casefold())
        self.assertTrue(any(b.text == "Сохранить товар" for method in sent if method.reply_markup
                            for row in method.reply_markup.inline_keyboard for b in row))
        self.assertEqual(self.creator.current(ADMIN_ID)["product"], before)
        async def download(file_id, destination):
            destination.write(picture())
        with patch.object(Bot, "download", new=AsyncMock(side_effect=download)):
            self.creator.storage.upload.return_value = "https://test/photo.png"
            await self.press(f"add:{draft['token']}:{draft['revision']}:save")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.creator.sheets.writes), 1)

    async def test_warning_disappears_after_local_edit_fills_missing_field(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product=apply_markup(validate_product(PRODUCT)),
                     media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        self.creator.parser = Mock(side_effect=AssertionError("No AI"))
        await self.send("/add_product")
        texts = lambda: [call.args[1].text for call in self.bot.session.make_request.call_args_list if isinstance(call.args[1], SendMessage)]
        self.assertIn("⚠️ Подкатегория: пусто", "\n".join(texts()))
        await self.press(f"add:{draft['token']}:{draft['revision']}:edit")
        await self.send(format_product_edit({**draft["product"], "Подкатегория": "Прямой"}), identifier=2)
        current = self.creator.current(ADMIN_ID)
        await self.press(f"add:{current['token']}:{current['revision']}:apply_edit")
        self.assertNotIn("⚠️ Подкатегория: пусто", texts()[-1])
        self.creator.parser.assert_not_called()
    async def test_save_publish_button_publishes_only_after_completed_save(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product=apply_markup(validate_product(PRODUCT)),
                     media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        publisher = SimpleNamespace(publish_id=AsyncMock(return_value="Опубликовано"))
        self.dp["channel_publisher"] = publisher
        buttons = add_product.keyboard(draft).inline_keyboard
        self.assertEqual(buttons[1][0].text, "Сохранить и опубликовать")
        async def download(file_id, destination):
            destination.write(picture())
        self.creator.storage.upload.return_value = "https://test/photo.png"
        data = buttons[1][0].callback_data
        with patch.object(Bot, "download", new=AsyncMock(side_effect=download)):
            await self.press(data)
            await self.press(data)
        saved = self.creator.store.get(ADMIN_ID)
        self.assertEqual(saved["stage"], "complete")
        publisher.publish_id.assert_awaited_once_with(self.bot, saved["identifier"])
        self.assertEqual(len(self.creator.sheets.writes), 1)

    async def test_save_publish_failure_preserves_intent_without_publishing(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product=apply_markup(validate_product(PRODUCT)),
                     media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        publisher = SimpleNamespace(publish_id=AsyncMock())
        message = SimpleNamespace(answer=AsyncMock(), bot=self.bot)
        with patch.object(self.creator, "save", new=AsyncMock(side_effect=ValueError("Ошибка сохранения"))):
            with self.assertRaises(ValueError):
                await add_product.act(message, self.creator, draft, "save_publish", ADMIN_ID, publisher)
        self.assertTrue(self.creator.current(ADMIN_ID)["publish_requested"])
        publisher.publish_id.assert_not_called()

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.creator = ProductCreation(MemorySheets(), Mock(), ProductDrafts(Path(self.temp.name) / "db"))
        self.dp = Dispatcher(product_creator=self.creator)
        self.dp.include_router(add_product.router)
        self.bot = Bot("123456:offline_test_token")
        self.reply_id = 1000
        async def request(bot, method, **kwargs):
            if isinstance(method, SendMessage):
                self.reply_id += 1
                return Message.model_validate({"message_id": self.reply_id,
                    "date": datetime.now(timezone.utc),
                    "chat": {"id": method.chat_id, "type": "private"},
                    "text": method.text})
            return True
        self.bot.session.make_request = AsyncMock(side_effect=request)

    async def asyncTearDown(self):
        add_product.router._parent_router = None
        self.dp.sub_routers.clear()
        await self.bot.session.close()

    async def send(self, text, user=ADMIN_ID, chat_type="private", identifier=1):
        msg = Message.model_validate({"message_id": identifier, "date": datetime.now(timezone.utc),
                                      "chat": {"id": user, "type": chat_type},
                                      "from": {"id": user, "is_bot": False, "first_name": "User"}, "text": text})
        await self.dp.feed_update(self.bot, Update(update_id=identifier, message=msg))

    async def test_non_admin_and_group_cannot_start(self):
        await self.send("/add_product", user=123)
        await self.send("/add_product", chat_type="group")
        self.assertIsNone(self.creator.store.get(ADMIN_ID))
        self.assertIsNone(self.creator.store.get(123))

    async def test_admin_collect_resume_and_cancel(self):
        await self.send("/add_product")
        token = self.creator.current(ADMIN_ID)["token"]
        await self.send("Кухня Мия", identifier=2)
        await self.send("/add_product", identifier=3)
        self.assertEqual(self.creator.current(ADMIN_ID)["token"], token)
        self.assertEqual(len(self.creator.current(ADMIN_ID)["messages"]), 1)
        await self.send("/cancel", identifier=4)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "cancelled")

    async def test_only_previous_receipt_deleted_and_text_preserved(self):
        await self.send('/add_product')
        await self.send('First description', identifier=2)
        first = self.creator.current(ADMIN_ID)['receipt_message_id']
        await self.send('Second description', identifier=3)
        draft = self.creator.current(ADMIN_ID)
        self.assertNotEqual(first, draft['receipt_message_id'])
        deleted = [call.args[1].message_id for call in self.bot.session.make_request.call_args_list
                   if isinstance(call.args[1], DeleteMessage)]
        self.assertEqual(deleted, [first])
        self.assertEqual([m['text'] for m in draft['messages']], ['First description', 'Second description'])

    async def test_receipt_delete_failure_does_not_lose_collected_file(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft['receipt_message_id'] = 100
        draft['media'] = [{'message': 2, 'file_id': 'photo'}]
        message = SimpleNamespace(answer=AsyncMock(return_value=SimpleNamespace(message_id=101)),
            bot=SimpleNamespace(delete_message=AsyncMock(side_effect=TelegramBadRequest(
                method=DeleteMessage(chat_id=ADMIN_ID, message_id=100), message='message not found'))))
        await add_product.acknowledge_files(message, self.creator, draft, ADMIN_ID)
        saved = self.creator.current(ADMIN_ID)
        self.assertEqual(saved['receipt_message_id'], 101)
        self.assertEqual(saved['media'], draft['media'])

    async def press(self, data, user=ADMIN_ID):
        update = Update.model_validate({"update_id": 500, "callback_query": {
            "id": "callback", "from": {"id": user, "is_bot": False, "first_name": "User"},
            "chat_instance": "chat", "data": data,
            "message": {"message_id": 100, "date": datetime.now(timezone.utc),
                        "chat": {"id": ADMIN_ID, "type": "private"},
                        "from": {"id": 123456, "is_bot": True, "first_name": "Bot"}, "text": "preview"}}})
        await self.dp.feed_update(self.bot, update)

    async def test_forged_button_and_double_save(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product=apply_markup(validate_product(PRODUCT)), media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        data = f"add:{draft['token']}:{draft['revision']}:save"
        await self.press(data, user=123)
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "review")
        async def download(file_id, destination):
            destination.write(picture())
        with patch.object(Bot, "download", new=AsyncMock(side_effect=download)):
            self.creator.storage.upload.return_value = "https://test/photo.png"
            await self.press(data)
            await self.press(data)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.creator.sheets.writes), 1)

    async def test_edit_button_returns_all_fields_and_apply_without_ai(self):
        draft = self.creator.store.create(ADMIN_ID, ADMIN_ID)
        draft.update(stage="review", product=apply_markup(validate_product(PRODUCT)),
                     media=[{"message": 1, "file_id": "photo"}])
        self.creator.store.put(ADMIN_ID, draft)
        self.creator.parser = Mock(side_effect=AssertionError("Unexpected AI call"))
        await self.press(f"add:{draft['token']}:{draft['revision']}:edit")
        draft = self.creator.current(ADMIN_ID)
        self.assertEqual(draft["stage"], "editing")
        sent = [call.args[1].text for call in self.bot.session.make_request.call_args_list
                if isinstance(call.args[1], SendMessage)]
        returned = next(text for text in sent if text.startswith("Категория:"))
        for field in (*PRODUCT_FIELDS, "Опт цена"):
            self.assertIn(f"{field}:", returned)
        await self.send(returned.replace("Название: Мия", "Название: Новая"), identifier=2)
        draft = self.creator.current(ADMIN_ID)
        await self.press(f"add:{draft['token']}:{draft['revision']}:apply_edit")
        self.assertEqual(self.creator.current(ADMIN_ID)["stage"], "review")
        self.assertEqual(self.creator.current(ADMIN_ID)["product"]["Название"], "Новая")
        self.creator.parser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
