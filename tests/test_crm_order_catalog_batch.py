"""Несколько запросов каталога: группировка, выбор, атомарное добавление в черновик."""
import unittest
from unittest.mock import patch

import pandas as pd
from aiogram.types import Message

from config import ADMIN_ID
from handlers.orders import catalog_button, show_draft
from keyboards.admin_menu import NEW_ORDER
from services.crm.customer_fields import CustomerError
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.order_catalog import split_queries
import test_crm_orders as order_tests
from test_crm_customers import create


def products():
    return pd.DataFrame([
        {"ID": "MIC00077", "Название": "Орлеан", "Категория": "Диван", "Цвет": "хаки, бежевый", "Размер": "340см", "Цена": 72000},
        {"ID": "MIC00078", "Название": "Орлеан", "Категория": "Диван", "Цвет": "серый", "Размер": "300см", "Цена": 76000},
        {"ID": "MIC00002", "Название": "Сканди", "Категория": "Стул", "Цвет": "зелёный, белый", "Размер": "50×50см", "Цена": 5000},
        {"ID": "MIC00003", "Название": "Сканди", "Категория": "Стул", "Цвет": "серый", "Размер": "", "Цена": 5500},
        {"ID": "MIC00004", "Название": "Манхэттен", "Категория": "Стул", "Цвет": "зелёный", "Размер": "55см", "Цена": 7000},
    ])


class CatalogBatchFieldTests(unittest.TestCase):
    def test_ids_lines_mixed_queries_and_deduplication(self):
        self.assertEqual(split_queries("MIC00077, MIC00002\nдиван орлеан хаки\nMIC00077; стул сканди зелёный"),
                         ["MIC00077", "MIC00002", "диван орлеан хаки", "стул сканди зелёный"])
        self.assertEqual(split_queries("125 126, MIC00077"), ["125", "126", "MIC00077"])
        self.assertEqual(split_queries("MIC00077, MIC00002,\nMIC00003,"), ["MIC00077", "MIC00002", "MIC00003"])

    def test_query_commas_and_decimal_comma_are_not_id_delimiters(self):
        self.assertEqual(split_queries("диван серый, белый\nстол до 20,5 тыс"), ["диван серый, белый", "стол до 20,5 тыс"])
        for text in ("", " ", "x" * 501, "\n".join(f"MIC{index}" for index in range(101))):
            with self.subTest(text=text[:20]), self.assertRaises(CustomerError):
                split_queries(text)

    def test_button_order_units_price_and_long_name(self):
        item = {"id": "MIC00077", "name": "Орлеан", "color": "хаки", "size": "340см", "price": 72000}
        self.assertEqual(catalog_button(item, True), "✅ MIC00077 · Орлеан · хаки · 340см · 72 000 ₽")
        self.assertIn("340см", catalog_button(dict(item, size="340"), False))
        long = catalog_button(dict(item, name="Очень длинное название " * 20), False)
        self.assertLessEqual(len(long), 100)
        self.assertTrue(long.endswith("· хаки · 340см · 72 000 ₽"))


class CatalogBatchWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await order_tests.OrderWorkflowTests.asyncSetUp(self)
        self.frame = products()
        self.identifier = create(self.customers)

    async def catalog_draft(self):
        draft = await self.workflow.start(100, 100, "Менеджер", customer_id=self.identifier)
        draft = await self.workflow.details(draft, "Комментарий: Кухня")
        draft = await self.workflow.cart(draft)
        return self.workflow.begin_add(draft, "catalog")

    async def test_each_line_matches_name_color_and_category_independently(self):
        groups = self.catalog.search_many("диван орлеан хаки\nстул сканди зеленый\nMIC99999")
        self.assertEqual([[item["ID"] for item in group["products"]] for group in groups], [["MIC00077"], ["MIC00002"], []])

    async def test_single_matches_preselected_ambiguous_not_selected_and_duplicates_merged(self):
        draft = await self.workflow.catalog_search(await self.catalog_draft(), "MIC00077\nдиван орлеан хаки\nстул\nMIC99999")
        payload = draft["payload"]
        self.assertEqual(len(payload["catalog_groups"]), 4)
        self.assertEqual(payload["catalog_groups"][0]["indexes"], payload["catalog_groups"][1]["indexes"])
        self.assertEqual(payload["selected_products"], [0])
        self.assertEqual(payload["products"][0]["color"], "хаки")
        self.assertEqual(payload["products"][0]["size"], "340см")
        self.assertEqual(payload["catalog_groups"][3]["indexes"], [])

    async def test_limit_applies_separately_to_each_request(self):
        with patch("services.card_settings.get_search_limit", return_value=1):
            groups = self.catalog.search_many("диван\nстул")
        self.assertEqual([len(group["products"]) for group in groups], [1, 1])

    async def test_add_selected_creates_one_item_per_id_quantity_one_and_preserves_snapshots(self):
        draft = await self.workflow.catalog_search(await self.catalog_draft(), "MIC00077, MIC00002\nдиван орлеан хаки")
        self.assertEqual(len(draft["payload"]["selected_products"]), 2)
        draft = await self.workflow.add_selected(draft)
        self.assertEqual(draft["stage"], "cart")
        self.assertEqual([item["product_id"] for item in draft["payload"]["items"]], ["MIC00077", "MIC00002"])
        self.assertEqual([item["quantity"] for item in draft["payload"]["items"]], [1, 1])
        self.frame.loc[0, "Цена"] = 99000
        self.assertEqual(draft["payload"]["items"][0]["unit_price"], 72000)
        self.assertEqual(draft["payload"]["items"][0]["color"], "хаки, бежевый")

    async def test_toggle_and_persisted_selection_survive_restart(self):
        draft = await self.workflow.catalog_search(await self.catalog_draft(), "диван")
        self.assertEqual(draft["payload"]["selected_products"], [])
        old = draft
        draft = self.workflow.toggle_product(draft, 1)
        restored = CRMDrafts(self.path / "drafts.db").active(100, 100)
        self.assertEqual(restored, draft)
        self.assertEqual(draft["payload"]["selected_products"], [1])
        with self.assertRaises(DraftError):
            self.workflow.current(100, 100, old["token"], old["revision"])
        draft = self.workflow.toggle_product(draft, 1)
        with self.assertRaises(CustomerError):
            await self.workflow.add_selected(draft)

    async def test_missing_or_duplicate_catalog_id_does_not_partially_append(self):
        draft = await self.workflow.catalog_search(await self.catalog_draft(), "MIC00077, MIC00002")
        self.frame.loc[2, "ID"] = "REMOVED"
        with self.assertRaises(CustomerError):
            await self.workflow.add_selected(draft)
        self.assertEqual(self.store.active(100, 100), draft)
        self.frame.loc[2, "ID"] = "MIC00002"
        self.frame.loc[3, "ID"] = "MIC00002"
        with self.assertRaises(CustomerError):
            await self.workflow.add_selected(draft)
        self.assertEqual(self.store.active(100, 100)["payload"]["items"], [])

    async def test_order_item_limit_checked_before_fetching_selected_items(self):
        draft = await self.workflow.catalog_search(await self.catalog_draft(), "MIC00077, MIC00002")
        payload = dict(draft["payload"], items=[order_tests.normalize_item(order_tests.MANUAL) for _ in range(99)])
        draft = self.workflow.save(draft, payload, "catalog_results")
        with patch.object(self.catalog, "items") as read:
            with self.assertRaises(CustomerError):
                await self.workflow.add_selected(draft)
        read.assert_not_called()


class CatalogBatchRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = order_tests.OrderRoutingTests.send
    press = order_tests.OrderRoutingTests.press
    buttons = order_tests.OrderRoutingTests.buttons
    button = order_tests.OrderRoutingTests.button
    click = order_tests.OrderRoutingTests.click

    async def transport(self, bot, method, **kwargs):
        if method.__api_method__ == "editMessageText":
            self.calls.append(method)
            message = Message(message_id=method.message_id, date=self.messages[-1].date,
                chat={"id": method.chat_id, "type": "private"}, from_user=self.bot._me,
                text=method.text, reply_markup=method.reply_markup).as_(bot)
            self.messages.append(message)
            return message
        return await order_tests.OrderRoutingTests.transport(self, bot, method, **kwargs)

    async def asyncSetUp(self):
        await order_tests.OrderRoutingTests.asyncSetUp(self)
        self.products = products()
        from services import catalog
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", self.products))

    async def asyncTearDown(self):
        await order_tests.OrderRoutingTests.asyncTearDown(self)

    async def catalog_draft(self, query):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send(order_tests.DETAILS, user=ADMIN_ID)
        await self.click("Готово")
        await self.click("📦 Добавить товары")
        await self.click("🔎 Из каталога")
        await self.send(query, user=ADMIN_ID)

    async def test_mixed_batch_shows_color_size_and_adds_selected_together(self):
        await self.catalog_draft("MIC00077\nстул сканди зелёный\nMIC99999")
        self.assertIn("Не найдено: MIC99999", self.messages[-1].text)
        self.assertTrue(self.button("✅ MIC00077 · Орлеан · хаки · 340см · 72 000 ₽"))
        await self.click("✅ Добавить выбранные — 2")
        draft = self.drafts.active(ADMIN_ID, ADMIN_ID)
        self.assertEqual(draft["stage"], "cart")
        self.assertEqual(len(draft["payload"]["items"]), 2)
        self.order_parser.assert_not_called()

    async def test_ambiguous_selection_updates_existing_message_and_rejects_stale_button(self):
        await self.catalog_draft("диван")
        first = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        sent = sum(call.__api_method__ == "sendMessage" for call in self.calls)
        await self.press(first, user=ADMIN_ID)
        self.assertEqual(sum(call.__api_method__ == "sendMessage" for call in self.calls), sent)
        self.assertEqual(self.calls[-1].__api_method__, "editMessageText")
        self.assertTrue(self.button("✅ Добавить выбранные — 1"))
        selected = self.drafts.active(ADMIN_ID, ADMIN_ID)
        await self.press(first, user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), selected)
        await self.click("✅ Добавить выбранные — 1")
        self.assertEqual(len(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["items"]), 1)

    async def test_pagination_keeps_selection_and_callback_data_below_limit(self):
        more = pd.DataFrame([dict(self.products.iloc[0], ID=f"MIC{100 + index}", Название=f"Диван {index}") for index in range(12)])
        self.products = more
        from services import catalog
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", more))
        with patch("services.card_settings.get_search_limit", return_value=12):
            await self.catalog_draft("диван")
        await self.click("➡️")
        self.assertEqual(self.calls[-1].__api_method__, "editMessageText")
        first = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.press(first, user=ADMIN_ID)
        self.assertEqual(len(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["selected_products"]), 1)
        for message in self.messages:
            if message.reply_markup:
                for row in message.reply_markup.inline_keyboard:
                    self.assertTrue(all(len(button.callback_data.encode()) <= 64 for button in row))

    async def test_legacy_search_is_upgraded_with_color_size_and_bulk_confirmation(self):
        await self.catalog_draft("MIC00077")
        draft = self.drafts.active(ADMIN_ID, ADMIN_ID)
        payload = dict(draft["payload"])
        payload.pop("catalog_groups")
        payload.pop("selected_products")
        draft = self.order_workflow.save(draft, payload, "catalog_results")
        await show_draft(self.messages[-1], draft, self.order_workflow)
        self.assertTrue(self.button("✅ MIC00077 · Орлеан · хаки · 340см · 72 000 ₽"))
        self.assertTrue(self.button("✅ Добавить выбранные — 1"))

    async def test_foreign_user_cannot_change_selection_or_add_items(self):
        await self.catalog_draft("диван")
        button = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        before = self.drafts.active(ADMIN_ID, ADMIN_ID)
        await self.press(button, user=999999)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), before)
        self.assertEqual(before["payload"]["items"], [])
