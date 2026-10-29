"""Правила проверки и реальные маршруты aiogram без сети и записи в боевую таблицу."""
from unittest.mock import AsyncMock, patch
import time
import unittest

from config import ADMIN_ID
from handlers import catalog_check, product_actions
from keyboards.main_menu import ADMIN, CHECK_CATALOG, main_menu_for
from keyboards.admin_menu import admin_menu
from services.catalog_check import CatalogCheck, REPORT_TTL, check_rows, has_size, positive_price
from test_add_media import HEADERS, row
import test_product_features as product_features
import test_add_product as product_creation


def record(number, *, free=False, **fields):
    product = {"ID": str(number), "Название": "Товар", "Фото": "https://test/photo.png",
               "Цена": "10 000 ₽", "Размер": "200x100", "Подкатегория": "Прямой"}
    product.update(fields)
    return {"row": number, "product": product, "free": free}


class CatalogCheckRulesTests(unittest.TestCase):
    def test_complete_hidden_product_and_prepared_rows_are_not_flagged(self):
        report = check_rows([record(2, Показывать="Нет"), record(3, free=True)])
        self.assertEqual(report.total, 1)
        self.assertEqual(report.items, ())

    def test_all_missing_fields_are_reported_for_hidden_and_nameless_products(self):
        report = check_rows([record(2, Фото=" \n", Цена="", Размер="", Подкатегория="", Название="", Показывать="Нет")])
        self.assertEqual(report.items[0].issues, ("photo", "price", "size", "subcategory"))
        self.assertEqual(report.items[0].row, 2)

    def test_duplicate_ids_ignore_case_and_include_prepared_rows(self):
        report = check_rows([record(2, ID=" MIC00001 "), record(3, ID="mic00001", free=True),
                             record(4, ID=""), record(5, ID="", free=True)])
        self.assertEqual(report.indices("duplicate"), [0, 1])
        self.assertEqual(report.items[0].duplicate_rows, (2, 3))
        self.assertEqual(report.items[1].issues, ("duplicate",))
        self.assertEqual(report.total, 2)

    def test_price_formats_and_invalid_values(self):
        for value in (12000, "12 000 ₽", "12\xa0000 руб.", "12.000", "12 000,50", "12 тыс"):
            with self.subTest(value=value):
                self.assertTrue(positive_price(value))
        for value in (0, "0", "-12", "по запросу", None, float("nan"), float("inf"), True):
            with self.subTest(value=value):
                self.assertFalse(positive_price(value))

    def test_dimensions_use_size_or_a_positive_axis(self):
        for product in ({"Размер": "200х100"}, {"Ширина": "200 см"}, {"Глубина": "0,5 м"}):
            self.assertTrue(has_size(product), product)
        for product in ({}, {"Размер": "—"}, {"Ширина": "0"}, {"Высота": "нет"}):
            self.assertFalse(has_size(product), product)

    def test_report_is_a_snapshot_and_invalid_filter_rejected(self):
        rows = [record(2, Фото="")]
        report = check_rows(rows)
        rows[0]["product"]["ID"] = "changed"
        self.assertEqual(report.items[0].product["ID"], "2")
        with self.assertRaises(ValueError):
            report.indices("unknown")

    def test_admin_menu_is_private_and_does_not_modify_shared_keyboard(self):
        def labels(user):
            return [button.text for line in main_menu_for(user).keyboard for button in line]
        self.assertIn(ADMIN, labels(ADMIN_ID))
        self.assertNotIn(CHECK_CATALOG, labels(ADMIN_ID))
        self.assertNotIn(CHECK_CATALOG, labels(1))
        self.assertEqual(labels(ADMIN_ID).count(ADMIN), 1)
        self.assertNotIn(ADMIN, labels(1))
        self.assertEqual([button.text for row in admin_menu.keyboard for button in row].count(CHECK_CATALOG), 1)
        self.assertNotIn(CHECK_CATALOG, [button.text for line in main_menu_for(ADMIN_ID, "group").keyboard
                                       for button in line])


class CatalogCheckRoutingTests(unittest.IsolatedAsyncioTestCase):
    # Переиспользуем только офлайн-транспорт, не наследуем чужие тесты.
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.service = CatalogCheck(self.sheets)
        self.dp["catalog_check"] = self.service
        self.dp.include_router(catalog_check.router)
        self.dp.sub_routers.remove(catalog_check.router)
        self.dp.sub_routers.insert(0, catalog_check.router)
        self.routers = (catalog_check.router, *self.routers)

    async def scan(self):
        await self.send("/check_catalog", user=ADMIN_ID)
        return self.service.reports[ADMIN_ID]

    async def test_access_checks_reject_commands_and_forged_callbacks_before_read(self):
        with patch.object(self.sheets, "snapshot", side_effect=AssertionError("Must not read")):
            await self.send("/check_catalog", user=1)
            await self.send(CHECK_CATALOG, user=ADMIN_ID, chat_type="group")
            for kwargs in ({"user": 1}, {"user": ADMIN_ID, "chat_type": "group"},
                           {"user": ADMIN_ID, "chat_id": 98765}):
                await self.press("chk:refresh", **kwargs)
        self.assertEqual(self.service.reports, {})

    async def test_command_scans_fresh_hidden_rows_and_does_not_write(self):
        with patch.object(self.sheets, "_request", wraps=self.sheets._request) as request:
            report = await self.scan()
        self.assertEqual(request.call_args.kwargs["params"]["valueRenderOption"], "UNFORMATTED_VALUE")
        self.assertEqual(report.total, 1)
        self.assertIn("Товаров: 1", self.messages[-1].text)
        self.assertIn("Без размеров: 1", self.messages[-1].text)
        self.assertEqual(self.sheets.writes, [])
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_hidden_item_opens_editor_from_sheet_even_if_absent_in_public_cache(self):
        report = await self.scan()
        await self.press(f"chk:{report.token}:list:size:0", user=ADMIN_ID)
        await self.press(f"chk:{report.token}:item:0:size:0", user=ADMIN_ID)
        self.assertIn("Показывать: Нет", self.messages[-1].text)
        self.assertTrue(any(button.url and "range=A2" in button.url for button in self.buttons()))
        with patch.object(product_actions, "get_catalog", side_effect=AssertionError("Use full sheet")):
            await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertEqual(self.editor.current(ADMIN_ID)["identifier"], "125")
        await self.send("Размер: 200x100", user=ADMIN_ID)
        self.assertEqual(self.editor.current(ADMIN_ID)["changes"], {"Размер": "200x100"})

    async def test_media_action_reuses_existing_upload_draft(self):
        self.sheets.values[1][HEADERS.index("Фото")] = ""
        report = await self.scan()
        await self.press(f"chk:{report.token}:media:0", user=ADMIN_ID)
        self.assertEqual(self.media.current(ADMIN_ID)["identifier"], "125")
        self.assertEqual(self.media.current(ADMIN_ID)["media"], [])
        self.assertEqual(self.sheets.writes, [])

    async def test_save_correction_and_rescan_removes_resolved_problem(self):
        fields = {"Категория": "Диван", "Название": "Милан", "Цена": "45000",
                  "Фото": "https://test/photo.png", "Подкатегория": "Прямой"}
        sheets = product_creation.MemorySheets([product_creation.row("125", **fields)])
        self.service.sheets = self.editor.sheets = sheets
        report = await self.scan()
        self.assertEqual(report.items[0].issues, ("size",))
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        await self.send("Размер: 200x100", user=ADMIN_ID)
        await self.send("Готово", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "complete")
        self.assertEqual(sheets.existing_target("125")[1]["product"]["Размер"], "200x100")
        await self.press("chk:refresh", user=ADMIN_ID)
        self.assertIn("Замечаний по этим проверкам нет", self.messages[-1].text)

    async def test_admin_menu_button_starts_scan_and_navigation_returns_to_summary(self):
        await self.send(CHECK_CATALOG, user=ADMIN_ID)
        report = self.service.reports[ADMIN_ID]
        await self.press(f"chk:{report.token}:list:all:0", user=ADMIN_ID)
        await self.press(f"chk:{report.token}:item:0:all:0", user=ADMIN_ID)
        await self.press(f"chk:{report.token}:summary", user=ADMIN_ID)
        self.assertIn("Строк с замечаниями: 1", self.messages[-1].text)

    async def test_duplicate_ids_have_table_link_and_reject_forged_edit(self):
        self.sheets.values.append(row(identifier="125"))
        report = await self.scan()
        await self.press(f"chk:{report.token}:item:0:duplicate:0", user=ADMIN_ID)
        self.assertIn("Строки с этим ID: 2, 3", self.messages[-1].text)
        self.assertFalse(any((button.callback_data or "").split(":")[2:3] == ["edit"] for button in self.buttons()))
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_duplicates_added_after_report_are_checked_before_editing(self):
        report = await self.scan()
        self.sheets.values.append(row(identifier="125"))
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertIn("ID изменён/повторяется", self.messages[-1].text)
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_row_move_preserves_target_and_removed_product_is_not_edited(self):
        report = await self.scan()
        self.sheets.values.insert(1, row(identifier="other"))
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertEqual(self.editor.current(ADMIN_ID)["identifier"], "125")
        await self.send("/cancel", user=ADMIN_ID)
        self.sheets.values.pop()
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "cancelled")

    async def test_pagination_includes_more_than_client_search_limit(self):
        self.sheets.values.extend(row(identifier=f"id-{index}") for index in range(45))
        report = await self.scan()
        with patch("services.card_settings._search_limit", 1):
            await self.press(f"chk:{report.token}:list:size:5", user=ADMIN_ID)
        self.assertIn("Страница 6/6", self.messages[-1].text)
        self.assertIn("id-44", self.messages[-1].text)
        for button in self.buttons():
            if button.callback_data:
                self.assertLessEqual(len(button.callback_data.encode()), 64)

    async def test_expired_replaced_forged_and_foreign_reports_are_rejected(self):
        old = await self.scan()
        report = await self.scan()
        for data in (f"chk:{old.token}:summary", f"chk:{report.token}:item:-1:all:0",
                     f"chk:{report.token}:item:999:all:0", f"chk:{report.token}:list:bad:0",
                     f"chk:{report.token}:list:all:nan", "chk:broken"):
            await self.press(data, user=ADMIN_ID)
            self.assertTrue(self.calls[-1].show_alert)
        with patch("services.catalog_check.time.time", return_value=time.time() + REPORT_TTL + 1):
            await self.press(f"chk:{report.token}:summary", user=ADMIN_ID)
        self.assertIn("устарел", self.calls[-1].text)
        with patch.object(catalog_check, "is_admin", return_value=True):
            await self.press(f"chk:{report.token}:summary", user=ADMIN_ID + 1)
        self.assertIn("устарел", self.calls[-1].text)

    async def test_existing_product_draft_is_preserved(self):
        await self.send("/add_product", user=ADMIN_ID)
        token = self.creator.store.get(ADMIN_ID)["token"]
        report = await self.scan()
        await self.press(f"chk:{report.token}:edit:0", user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["token"], token)
        self.assertIsNone(self.editor.store.get(ADMIN_ID))

    async def test_network_failure_keeps_old_report_and_writes_nothing(self):
        report = await self.scan()
        with (patch.object(self.service, "scan", new=AsyncMock(side_effect=TimeoutError)),
              self.assertLogs("handlers.catalog_check", level="WARNING")):
            await self.press("chk:refresh", user=ADMIN_ID)
        self.assertIn("Не удалось прочитать таблицу", self.messages[-1].text)
        self.assertIs(self.service.get(ADMIN_ID, report.token), report)
        self.assertEqual(self.sheets.writes, [])


if __name__ == "__main__":
    unittest.main()
