"""Офлайн-проверки частичных правок, очистки полей, конфликтов и повторной записи."""
import asyncio
import copy
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import Message, Update

from config import ADMIN_ID
from handlers import edit_product, add_media, add_product
from services.media_addition import MediaAddition
from services.media_drafts import MediaDrafts
from services.product_creation import ProductCreation
from services.product_drafts import ProductDrafts
from services.product_edit import parse_product_patch, normalize_product_patch
from services.product_edit_drafts import ProductEditDrafts
from services.product_editing import ProductEditing
from services.product_parser import EDIT_FIELDS, numeric_price
from test_add_product import MemorySheets, HEADERS, row


def sheets():
    return MemorySheets([row("125", Категория="Диван", Подкатегория="Прямой", Название="Милан",
                             Цена="45000", Цвет="Серый", Материал="Велюр", Размер="220*90*85",
                             Описание="Описание", Фото="https://test/old.png", **{"Опт цена": "35000"})])


def message(identifier, text):
    return SimpleNamespace(message_id=identifier, text=text, photo=[], video=None, document=None)


class ProductPatchTests(unittest.TestCase):
    def test_quick_price_formats_and_ambiguous_input(self):
        for text, expected in (("30к", 30000), ("30 к", 30000), ("30К", 30000),
                               ("30 тыс.", 30000), ("30 тысяч", 30000), ("30,5к", 30500),
                               ("30.5к", 30500), ("30000", 30000), ("30 000", 30000),
                               ("30 000 руб", 30000), ("30 000 ₽", 30000), ("0", 0)):
            with self.subTest(text=text):
                self.assertEqual(numeric_price(text), expected)
                self.assertIsInstance(numeric_price(text), int)
        for text in ("30–35к", "30-35к", "от 30к", "-30к", "NaN", "", "Цена: 30к",
                     "30к\nОпт цена: 1", "30к 35к"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                numeric_price(text)

    def test_missing_keys_and_explicit_empty_values_are_distinct(self):
        changes = parse_product_patch("Цена: 47000\nЦвет:   \nПодкатегория:")
        self.assertEqual(changes, {"Цена": 47000, "Цвет": "", "Подкатегория": ""})
        self.assertNotIn("Категория", changes)
        self.assertNotIn("Название", changes)

    def test_every_editable_field_accepts_empty_and_zero_prices_survive(self):
        for field in EDIT_FIELDS:
            with self.subTest(field=field):
                self.assertEqual(parse_product_patch(field + ":"), {field: ""})
        self.assertEqual(parse_product_patch("цена: 0\nопт цена: 0"), {"Цена": 0, "Опт цена": 0})
        self.assertEqual(parse_product_patch("Описание: \n \n"), {"Описание": ""})

    def test_aliases_lists_unknown_values_and_final_category(self):
        raw = parse_product_patch("Подкатегория: угловая\nКатегория: КУХ ГАРНИТУР\n"
                                  "Цвет: бежевая, чёрная, оливковый\nМатериал: тканевая, букле")
        self.assertEqual(normalize_product_patch(raw, {"Категория": "Диван"}), {
            "Категория": "кухня", "Подкатегория": "угловой", "Цвет": "бежевый, черный, оливковый",
            "Материал": "ткань, букле"})
        self.assertEqual(normalize_product_patch({"Цвет": "", "Подкатегория": ""}, {"Категория": "Кухня"}),
                         {"Цвет": "", "Подкатегория": ""})

    def test_multiline_description_preserves_field_like_lines(self):
        raw = parse_product_patch("Цена: 47 тыс\nОписание: ✅ Милан\n\nЦвет: текст описания\nВторая строка")
        self.assertEqual(raw["Цена"], 47000)
        self.assertEqual(raw["Описание"], "✅ Милан\n\nЦвет: текст описания\nВторая строка")

    def test_invalid_format_protected_fields_duplicates_and_prices(self):
        for text in ("", "Цена 100", "ID: 1", "Фото:", "Показывать: Нет", "Приоритет: 1",
                     "Цена: -1", "Опт цена: NaN", "Цвет: белый\nЦвет: серый", "Стиль: " + "x" * 12001):
            with self.subTest(text=text[:50]), self.assertRaises(ValueError):
                parse_product_patch(text)


class ProductEditSheetsTests(unittest.TestCase):
    def setUp(self):
        self.sheets = sheets()
        self.original = self.sheets.existing_target("125")[1]["product"]

    def product(self):
        return self.sheets.existing_target("125")[1]["product"]

    def change_cell(self, field, value):
        self.sheets.values[1][HEADERS.index(field)] = value

    def test_only_given_cells_written_empty_cells_cleared_and_others_preserved(self):
        changes = {"Цена": 47000, "Цвет": "", "Подкатегория": ""}
        self.sheets.update_product_fields("125", changes, self.original)
        product = self.product()
        for field in HEADERS:
            self.assertEqual(product[field], str(changes[field]) if field in changes else self.original[field])
        self.assertEqual(len(self.sheets.writes[0]["data"]), 3)
        self.assertTrue(any(cell["values"] == [[""]] for cell in self.sheets.writes[0]["data"]))

    def test_nonempty_existing_category_is_enough_but_empty_category_blocks_save(self):
        self.sheets.update_product_fields("125", {"Подкатегория": ""}, self.original)
        for changes in ({"Категория": ""}, {"Категория": "   "}):
            with self.assertRaisesRegex(ValueError, "Без категории"):
                self.sheets.update_product_fields("125", changes, self.original)
        self.change_cell("Категория", "")
        with self.assertRaisesRegex(ValueError, "Без категории"):
            self.sheets.update_product_fields("125", {"Цена": 47000}, self.original)
        current = self.product()
        self.sheets.update_product_fields("125", {"Категория": "диван"}, current)
        self.assertEqual(self.product()["Категория"], "диван")

    def test_optional_prices_name_and_description_can_be_cleared(self):
        changes = {field: "" for field in EDIT_FIELDS if field != "Категория"}
        self.sheets.update_product_fields("125", changes, self.original)
        self.assertEqual(self.product()["Категория"], "Диван")
        self.assertTrue(all(self.product()[field] == "" for field in changes))
        self.assertEqual(self.product()["Фото"], self.original["Фото"])

    def test_unrelated_concurrent_changes_survive_and_target_conflict_is_rejected(self):
        self.change_cell("Материал", "Букле")
        self.sheets.update_product_fields("125", {"Цена": 47000}, self.original)
        self.assertEqual(self.product()["Материал"], "Букле")
        self.change_cell("Цвет", "Красный")
        before = len(self.sheets.writes)
        with self.assertRaisesRegex(ValueError, "изменено другим"):
            self.sheets.update_product_fields("125", {"Цвет": "бежевый", "Стиль": "Современный"}, self.original)
        self.assertEqual(len(self.sheets.writes), before)
        self.assertEqual(self.product()["Стиль"], "")

    def test_subcategory_context_conflict_but_clearing_still_allowed(self):
        self.change_cell("Категория", "Кухня")
        with self.assertRaisesRegex(ValueError, "Категория товара изменена"):
            self.sheets.update_product_fields("125", {"Подкатегория": "угловой"}, self.original)
        self.sheets.update_product_fields("125", {"Подкатегория": ""}, self.original)
        self.assertEqual(self.product()["Категория"], "Кухня")

    def test_lost_response_retry_numeric_equality_and_no_duplicate_write(self):
        self.change_cell("Цена", "45000.0")
        self.sheets.lose_response = True
        changes = {"Цена": 47000, "Цвет": ""}
        with self.assertRaises(TimeoutError):
            self.sheets.update_product_fields("125", changes, self.original)
        self.change_cell("Цена", "47000.0")
        self.sheets.update_product_fields("125", changes, self.original)
        self.assertEqual(len(self.sheets.writes), 1)

    def test_row_moves_and_protected_fields_are_not_written(self):
        self.sheets.values.insert(1, row("999", Название="Другое", Категория="Шкаф"))
        self.sheets.update_product_fields("125", {"Цвет": "бежевый"}, self.original)
        self.assertEqual(self.sheets.values[1], row("999", Название="Другое", Категория="Шкаф"))
        for field in ("ID", "Фото", "Показывать", "Приоритет"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.sheets.update_product_fields("125", {field: ""}, self.original)


class ProductEditingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "drafts.db"
        self.sheets = sheets()
        self.refresh = AsyncMock(return_value=True)
        self.service = ProductEditing(self.sheets, ProductEditDrafts(self.path), refresh=self.refresh)

    async def draft(self, text="Цена: 47000\nЦвет:\nПодкатегория:", owner=ADMIN_ID):
        await self.service.begin(owner, owner, "125")
        return self.service.collect(owner, message(1, text))

    def configure_bed(self, category="Спальня", *, mattress=True):
        self.sheets.values[1] = row("125", Категория=category, Название="Amorella",
                                    Цена=132000, Размер="180*200", **{"Опт цена": 79000})
        self.sheets.values[2:] = ([row("MIC00517", Категория="Матрас", Подкатегория="Простой",
                                      Размер="180*200", **{"Опт цена": 7000})] if mattress else [])

    async def test_manual_bed_retail_price_needs_no_mattress_and_is_written_as_given(self):
        for index, category in enumerate(("Спальня", "Кровать")):
            self.configure_bed(category, mattress=False)
            owner = ADMIN_ID + index
            await self.service.begin(owner, owner, "125", price_field="Цена")
            draft = self.service.collect(owner, message(1, "150000"))
            await self.service.save(owner, draft)
            product = self.sheets.existing_target("125")[1]["product"]
            self.assertEqual(product["Цена"], "150000")
            self.assertEqual(product["Опт цена"], "79000")
            self.assertEqual(len(self.sheets.writes[-1]["data"]), 1)

    async def test_changed_bed_wholesale_reprices_in_quick_and_full_edit(self):
        for index, (category, field) in enumerate((("Спальня", "Опт цена"), ("Кровать", None))):
            self.configure_bed(category)
            owner = ADMIN_ID + index
            await self.service.begin(owner, owner, "125", price_field=field)
            draft = self.service.collect(owner, message(1, "80000" if field else "Опт цена: 80000"))
            await self.service.save(owner, draft)
            product = self.sheets.existing_target("125")[1]["product"]
            self.assertEqual(product["Опт цена"], "80000")
            self.assertEqual(product["Цена"], "113100")
            self.assertEqual(len(self.sheets.writes[-1]["data"]), 2)

    async def test_same_wholesale_or_size_edit_preserves_manual_price(self):
        self.configure_bed(mattress=False)
        draft = await self.draft("Опт цена: 79000.0\nРазмер: 160*200\nОписание: Спальное место: 160*200")
        await self.service.save(ADMIN_ID, draft)
        self.assertEqual(self.sheets.existing_target("125")[1]["product"]["Цена"], "132000")

    async def test_missing_mattress_prevents_wholesale_write(self):
        self.configure_bed(mattress=False)
        draft = await self.draft("Опт цена: 80000")
        with self.assertRaisesRegex(ValueError, "MIC00517"):
            await self.service.save(ADMIN_ID, draft)
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "editing")
        self.assertEqual(self.sheets.writes, [])

    async def test_bed_wholesale_retry_keeps_calculated_price(self):
        self.configure_bed()
        draft = await self.draft("Опт цена: 80000")
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(ADMIN_ID, draft)
        self.sheets.values[2][HEADERS.index("Опт цена")] = 99999
        restarted = ProductEditing(self.sheets, ProductEditDrafts(self.path), refresh=self.refresh)
        await restarted.save(ADMIN_ID, restarted.current(ADMIN_ID))
        self.assertEqual(self.sheets.existing_target("125")[1]["product"]["Цена"], "113100")
        self.assertEqual(len(self.sheets.writes), 1)

    async def test_concurrent_sleeping_size_change_blocks_automatic_price(self):
        self.configure_bed()
        draft = await self.draft("Опт цена: 80000")
        self.sheets.values[1][HEADERS.index("Описание")] = "Спальное место: 160*200"
        with self.assertRaisesRegex(ValueError, "изменено другим"):
            await self.service.save(ADMIN_ID, draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_quick_price_mode_survives_restart_and_changes_only_selected_field(self):
        for index, field in enumerate(("Цена", "Опт цена")):
            before = self.sheets.existing_target("125")[1]["product"]
            await self.service.begin(ADMIN_ID, ADMIN_ID, "125", price_field=field)
            restarted = ProductEditing(self.sheets, ProductEditDrafts(self.path), refresh=self.refresh)
            self.assertEqual(restarted.current(ADMIN_ID)["price_field"], field)
            draft = restarted.collect(ADMIN_ID, message(index + 1, "30,5к"))
            await restarted.save(ADMIN_ID, draft)
            after = self.sheets.existing_target("125")[1]["product"]
            self.assertEqual(after, dict(before, **{field: "30500"}))
            self.assertEqual(len(self.sheets.writes[-1]["data"]), 1)

    async def test_quick_price_rejects_patch_and_mode_switch_without_losing_draft(self):
        draft = await self.service.begin(ADMIN_ID, ADMIN_ID, "125", price_field="Цена")
        for text in ("30–35к", "Цена: 30к\nОпт цена: 1", "Цвет: белый"):
            with self.assertRaises(ValueError):
                self.service.collect(ADMIN_ID, message(1, text))
            self.assertEqual(self.service.current(ADMIN_ID), draft)
        for field in (None, "Опт цена", "Цвет"):
            with self.assertRaises(ValueError):
                await self.service.begin(ADMIN_ID, ADMIN_ID, "125", price_field=field)
        self.assertEqual((await self.service.begin(ADMIN_ID, ADMIN_ID, ""))["token"], draft["token"])
        await self.service.cancel(ADMIN_ID, draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_quick_price_lost_response_retries_without_second_write(self):
        await self.service.begin(ADMIN_ID, ADMIN_ID, "125", price_field="Опт цена")
        draft = self.service.collect(ADMIN_ID, message(1, "30к"))
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(ADMIN_ID, draft)
        restarted = ProductEditing(self.sheets, ProductEditDrafts(self.path), refresh=self.refresh)
        with self.assertRaisesRegex(ValueError, "Повторить сохранение"):
            restarted.collect(ADMIN_ID, message(2, "1"))
        self.assertEqual(restarted.current(ADMIN_ID)["changes"], {"Опт цена": 30000})
        result = await restarted.save(ADMIN_ID, restarted.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(self.sheets.existing_target("125")[1]["product"]["Цена"], "45000")

    async def test_partial_patch_restart_and_multiple_messages(self):
        draft = await self.draft()
        self.service.collect(ADMIN_ID, message(2, "Материал: тканевая\nЦена: 48000"))
        restarted = ProductEditing(self.sheets, ProductEditDrafts(self.path), refresh=self.refresh)
        result = await restarted.save(ADMIN_ID, restarted.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        product = self.sheets.existing_target("125")[1]["product"]
        self.assertEqual(product["Цена"], "48000")
        self.assertEqual(product["Опт цена"], "35000")
        self.assertEqual(product["Цвет"], "")
        self.assertEqual(product["Подкатегория"], "")
        self.assertEqual(product["Категория"], "Диван")
        self.assertEqual(product["Материал"], "ткань")
        self.refresh.assert_awaited_once()
        self.assertEqual(draft["identifier"], result["identifier"])

    async def test_empty_category_rejected_then_corrected(self):
        draft = await self.draft("Категория:\nПодкатегория:")
        with self.assertRaisesRegex(ValueError, "Без категории"):
            await self.service.save(ADMIN_ID, draft)
        self.assertEqual(self.service.current(ADMIN_ID)["stage"], "editing")
        self.assertEqual(self.sheets.writes, [])
        draft = self.service.collect(ADMIN_ID, message(2, "Категория: деван"))
        await self.service.save(ADMIN_ID, draft)
        product = self.sheets.existing_target("125")[1]["product"]
        self.assertEqual(product["Категория"], "диван")
        self.assertEqual(product["Подкатегория"], "")

    async def test_lost_response_resume_and_cancel_reconcile_success(self):
        draft = await self.draft()
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(ADMIN_ID, draft)
        with self.assertRaises(ValueError):
            self.service.collect(ADMIN_ID, message(2, "Цена: 1"))
        result = await self.service.save(ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(result["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)
        draft = await self.service.begin(ADMIN_ID, ADMIN_ID, "125")
        draft = self.service.collect(ADMIN_ID, message(3, "Цена: 49000"))
        self.sheets.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.service.save(ADMIN_ID, draft)
        self.assertEqual((await self.service.cancel(ADMIN_ID, self.service.current(ADMIN_ID)))["stage"], "complete")

    async def test_conflict_and_cancel_preserve_other_admin_changes(self):
        draft = await self.draft("Цвет: бежевая")
        self.sheets.values[1][HEADERS.index("Цвет")] = "Красный"
        with self.assertRaises(ValueError):
            await self.service.save(ADMIN_ID, draft)
        cancelled = await self.service.cancel(ADMIN_ID, self.service.current(ADMIN_ID))
        self.assertEqual(cancelled["stage"], "cancelled")
        self.assertEqual(self.sheets.writes, [])
        self.assertEqual(self.sheets.existing_target("125")[1]["product"]["Цвет"], "Красный")

    async def test_invalid_message_atomic_repeated_delivery_and_no_changes(self):
        draft = await self.service.begin(ADMIN_ID, ADMIN_ID, "125")
        with self.assertRaises(ValueError):
            await self.service.save(ADMIN_ID, draft)
        with self.assertRaises(ValueError):
            self.service.collect(ADMIN_ID, message(1, "Цвет:\nЦена: -1"))
        self.assertEqual(self.service.current(ADMIN_ID)["changes"], {})
        self.service.collect(ADMIN_ID, message(2, "Цвет:"))
        draft = self.service.collect(ADMIN_ID, message(2, "Цвет: Красный"))
        self.assertEqual(draft["changes"], {"Цвет": ""})
        self.assertEqual(draft["revision"], 1)

    async def test_resume_catalog_switch_and_history(self):
        draft = await self.draft("Цена: 47000")
        self.assertEqual((await self.service.begin(ADMIN_ID, ADMIN_ID, ""))["token"], draft["token"])
        with self.assertRaises(ValueError):
            await self.service.begin(ADMIN_ID, ADMIN_ID, "999")
        self.sheets.gid = 1
        with self.assertRaises(ValueError):
            self.service.current(ADMIN_ID)
        self.sheets.gid = 0
        await self.service.cancel(ADMIN_ID, draft)
        await self.service.begin(ADMIN_ID, ADMIN_ID, "125")
        with self.service.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM product_edit_history").fetchone()[0], 1)

    async def test_two_admins_different_fields_merge_same_field_conflicts(self):
        first = await self.draft("Цена: 47000", owner=1)
        second = await self.draft("Цвет:", owner=2)
        third = await self.draft("Цена: 48000", owner=3)
        async def save(owner, draft):
            async with self.service.lock:
                with self.service.store.exclusive():
                    return await self.service.save(owner, draft)
        await asyncio.gather(save(1, first), save(2, second))
        with self.assertRaises(ValueError):
            await save(3, third)
        product = self.sheets.existing_target("125")[1]["product"]
        self.assertEqual(product["Цена"], "47000")
        self.assertEqual(product["Цвет"], "")

    async def test_cache_failure_does_not_undo_confirmed_save(self):
        draft = await self.draft()
        self.refresh.side_effect = TimeoutError()
        result = await self.service.save(ADMIN_ID, draft)
        self.assertEqual(result["stage"], "complete")
        self.assertFalse(result["cache_refreshed"])


class EditProductRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "drafts.db"
        self.sheets = sheets()
        self.creator = ProductCreation(self.sheets, Mock(), ProductDrafts(path))
        self.media = MediaAddition(self.sheets, self.creator.storage, MediaDrafts(path),
                                   lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.service = ProductEditing(self.sheets, ProductEditDrafts(path),
                                      lock=self.creator.lock, refresh=AsyncMock(return_value=True))
        self.dp = Dispatcher(product_editor=self.service, product_creator=self.creator, media_addition=self.media)
        for router in (edit_product.router, add_media.router, add_product.router):
            self.dp.include_router(router)
        self.bot = Bot("123456:offline_test_token")
        self.reply_id = 1000
        async def request(bot, method, **kwargs):
            if isinstance(method, SendMessage):
                self.reply_id += 1
                return Message.model_validate({"message_id": self.reply_id, "date": datetime.now(timezone.utc),
                                               "chat": {"id": method.chat_id, "type": "private"}, "text": method.text})
            return True
        self.bot.session.make_request = AsyncMock(side_effect=request)

    async def asyncTearDown(self):
        for router in (edit_product.router, add_media.router, add_product.router):
            router._parent_router = None
        self.dp.sub_routers.clear()
        await self.bot.session.close()

    async def send(self, text, user=ADMIN_ID, chat_type="private", identifier=1):
        msg = Message.model_validate({"message_id": identifier, "date": datetime.now(timezone.utc),
                                      "chat": {"id": user, "type": chat_type},
                                      "from": {"id": user, "is_bot": False, "first_name": "User"}, "text": text})
        await self.dp.feed_update(self.bot, Update(update_id=identifier, message=msg))

    async def press(self, data, user=ADMIN_ID):
        update = Update.model_validate({"update_id": 500, "callback_query": {
            "id": "callback", "from": {"id": user, "is_bot": False, "first_name": "User"},
            "chat_instance": "chat", "data": data,
            "message": {"message_id": 100, "date": datetime.now(timezone.utc),
                        "chat": {"id": ADMIN_ID, "type": "private"}, "text": "edit"}}})
        await self.dp.feed_update(self.bot, update)

    async def test_non_admin_group_missing_id_unknown_duplicate_id(self):
        for command, kwargs in (("/edit_product 125", {"user": 123}),
                                ("/edit_product 125", {"chat_type": "group"}),
                                ("/edit_product", {}), ("/edit_product 999", {})):
            await self.send(command, **kwargs)
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        self.assertIsNone(self.service.store.get(123))
        self.sheets.values.append(copy.deepcopy(self.sheets.values[1]))
        await self.send("/edit_product 125", identifier=2)
        self.assertIsNone(self.service.store.get(ADMIN_ID))

    async def test_complete_user_journey_stale_forged_and_double_buttons(self):
        await self.send("/edit_product 125")
        initial = self.service.current(ADMIN_ID)
        stale = edit_product.keyboard(initial).inline_keyboard[0][0].callback_data
        await self.send("Цена: 47000\nЦвет:\nПодкатегория:", identifier=2)
        draft = self.service.current(ADMIN_ID)
        data = edit_product.keyboard(draft).inline_keyboard[0][0].callback_data
        await self.press(stale)
        await self.press(data, user=123)
        self.assertEqual(self.sheets.writes, [])
        await self.press(data)
        await self.press(data)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(len(self.sheets.writes), 1)
        self.assertEqual(len(self.sheets.writes[0]["data"]), 3)

    async def test_empty_category_rejection_can_be_corrected_and_done_by_text(self):
        await self.send("/edit_product 125")
        await self.send("Категория:", identifier=2)
        await self.send("/done", identifier=3)
        self.assertEqual(self.sheets.writes, [])
        await self.send("Категория: деван\nПодкатегория:", identifier=4)
        await self.send("Готово", identifier=5)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "complete")

    async def test_resume_cancel_and_other_workflows_are_exclusive(self):
        await self.send("/add_product")
        await self.send("/edit_product 125", identifier=2)
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        await self.send("/cancel", identifier=3)
        await self.send("/add_media 125", identifier=4)
        await self.send("/edit_product 125", identifier=5)
        self.assertIsNone(self.service.store.get(ADMIN_ID))
        await self.send("/cancel", identifier=6)
        await self.send("/edit_product 125", identifier=7)
        token = self.service.current(ADMIN_ID)["token"]
        await self.send("Цвет:", identifier=8)
        await self.send("/edit_product", identifier=9)
        self.assertEqual(self.service.current(ADMIN_ID)["token"], token)
        await self.send("/add_media 125", identifier=10)
        await self.send("/add_product", identifier=11)
        self.assertEqual(self.media.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "cancelled")
        await self.send("/cancel", identifier=12)
        self.assertEqual(self.service.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.sheets.writes, [])


if __name__ == "__main__":
    unittest.main()
