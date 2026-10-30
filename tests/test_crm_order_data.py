"""Несколько сообщений заказа: whitelist, persistent draft, проверка по «Готово»."""
import unittest
from unittest.mock import patch

from config import ADMIN_ID
from keyboards.admin_menu import NEW_ORDER, EXIT_ADMIN
from services.admin_workflows import AdminWorkflows
from services.crm.customer_fields import CustomerError
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.order_fields import extract_detail_fields
from services.crm.order_workflow import OrderWorkflow
import test_crm_orders as orders_tests
from test_crm_customers import VALUES, create


class OrderDataFieldTests(unittest.TestCase):
    def test_template_heading_and_unrelated_parameters_are_ignored(self):
        text = ("Текущие данные:\nКлиент: 89281234567\nЦена: 50000\nСтатус: Оплачен\n"
                "Комментарий: Кухня\norder_id: ORD-FAKE\nТетрадь: 10/50\nДоп номера: 89181111111")
        self.assertEqual(extract_detail_fields(text), {"customer_query": "89281234567", "comment": "Кухня",
                         "notebook": "10/50", "extra_phones": "89181111111"})

    def test_any_order_last_field_wins_and_optional_field_can_be_cleared(self):
        values = extract_detail_fields("Комментарий: Кухня\nТетрадь: 1\nКлиент: 89281234567\n"
                                       "Тетрадь: 2\nКомментарий: Стол\nДоп номера: 89181111111\nДоп номера:")
        self.assertEqual(values, {"customer_query": "89281234567", "comment": "Стол", "notebook": "2", "extra_phones": ""})

    def test_multiline_comment_and_extra_phones_stop_at_other_headers(self):
        text = ("Комментарий: Доставка\nпосле 18:00\nАдрес: Не поле заказа\nпосторонний текст\n"
                "Доп. номера: 89181111111\n+79881111111\nЦена: 50000\n89189999999\nТетрадь: 15-А")
        self.assertEqual(extract_detail_fields(text), {"comment": "Доставка\nпосле 18:00",
            "extra_phones": "89181111111\n+79881111111", "notebook": "15-А"})

    def test_unknown_text_is_not_guessed_as_customer_or_comment(self):
        self.assertEqual(extract_detail_fields("Произвольный текст\nЦена: 1000\nТовар: Стол"), {})
        self.assertEqual(extract_detail_fields("Паспорт:\n89281234567"), {})
        self.assertEqual(extract_detail_fields("8 (928) 123-45-67"), {"customer_query": "8 (928) 123-45-67"})


class OrderDataWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await orders_tests.OrderWorkflowTests.asyncSetUp(self)
        self.customer_id = create(self.customers)

    async def test_each_message_saved_and_no_search_or_writes_before_ready(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        count = len(self.repo.transport.writes)
        with patch.object(self.customers, "search_for_order", wraps=self.customers.search_for_order) as search:
            for index, text in enumerate(("Комментарий: Кухня", "Тетрадь: 154", "Клиент: +79281234567"), 1):
                draft = self.workflow.collect_details(draft, index, text)
                self.assertEqual(draft["stage"], "data")
                self.assertEqual(len(CRMDrafts(self.path / "drafts.db").active(100, 100)["payload"]["data_messages"]), index)
            search.assert_not_called()
            self.assertEqual(len(self.repo.transport.writes), count)
            draft = await self.workflow.ready(draft)
            search.assert_called_once()
        self.assertEqual(draft["stage"], "data_result")
        self.assertEqual(draft["payload"]["customer_id"], self.customer_id)
        self.item_parser.assert_not_called()
        self.customer_parser.assert_not_called()

    async def test_missing_required_field_keeps_source_and_can_be_completed_after_restart(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = self.workflow.collect_details(draft, 1, "Клиент: +79281234567")
        with self.assertRaises(CustomerError):
            await self.workflow.ready(draft)
        store = CRMDrafts(self.path / "drafts.db")
        restarted = OrderWorkflow(self.service, AdminWorkflows(store))
        draft = store.active(100, 100)
        self.assertEqual(draft["payload"]["data_messages"][0]["text"], "Клиент: +79281234567")
        self.assertIn("Комментарий", draft["payload"]["data_error"])
        draft = restarted.collect_details(draft, 2, "Комментарий: Кухня")
        self.assertNotIn("data_error", draft["payload"])
        self.assertEqual((await restarted.ready(draft))["stage"], "data_result")

    async def test_invalid_phone_delayed_until_ready_and_corrected_without_losing_other_fields(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = self.workflow.collect_details(draft, 1, "Клиент: +79281234567\nТетрадь: 154\nКомментарий: Заказ")
        draft = self.workflow.collect_details(draft, 2, "Доп номера: неверно")
        with self.assertRaises(CustomerError):
            await self.workflow.ready(draft)
        draft = self.store.active(100, 100)
        self.assertEqual(draft["payload"]["details"]["extra_phones"], "неверно")
        draft = self.workflow.collect_details(draft, 3, "Доп номера: 89181111111")
        draft = await self.workflow.ready(draft)
        self.assertEqual(draft["payload"]["details"]["extra_phones"], "+79181111111")
        self.assertEqual(draft["payload"]["details"]["notebook"], "154")

    async def test_message_deduplication_source_retention_and_stale_buttons(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        old = draft
        draft = self.workflow.collect_details(draft, 1, "Цена: 50000\nпосторонний текст")
        self.assertEqual(self.workflow.collect_details(draft, 1, "Цена: 50000\nпосторонний текст"), draft)
        self.assertEqual(draft["payload"]["details"], old["payload"]["details"])
        self.assertEqual(len(draft["payload"]["data_messages"]), 1)
        with self.assertRaises(DraftError):
            self.workflow.current(100, 100, old["token"], old["revision"])
        with self.assertRaises(DraftError):
            await self.workflow.cart(draft)

    async def test_correcting_customer_query_replaces_previous_customer_only_after_ready(self):
        second = create(self.customers, "second_order_data_customer", phone="+79881111111")
        draft = await self.workflow.start(100, 100, "Менеджер", customer_id=self.customer_id)
        draft = self.workflow.collect_details(draft, 1, "Комментарий: Кухня")
        draft = await self.workflow.ready(draft)
        draft = self.workflow.change_details(draft)
        draft = self.workflow.collect_details(draft, 2, "Клиент: +79881111111")
        self.assertEqual(draft["stage"], "data")
        with self.assertRaises(DraftError):
            self.workflow.back(draft)
        draft = await self.workflow.ready(draft)
        self.assertEqual(draft["payload"]["customer_id"], second)

    async def test_old_draft_keeps_selected_client_and_existing_items(self):
        draft = await self.workflow.start(100, 100, "Менеджер", customer_id=self.customer_id)
        payload = dict(draft["payload"], items=[orders_tests.normalize_item(orders_tests.MANUAL)])
        payload.pop("selected_customer_query")
        payload.pop("data_messages")
        draft = self.workflow.save(draft, payload, "data")
        draft = self.workflow.collect_details(draft, 1, "Текущие данные:\nКомментарий: Кухня\nЦена: 123")
        draft = await self.workflow.ready(draft)
        self.assertEqual(draft["payload"]["customer_id"], self.customer_id)
        self.assertEqual(draft["payload"]["items"], payload["items"])

    async def test_sheet_read_failure_does_not_drop_accumulated_input(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = self.workflow.collect_details(draft, 1, "Клиент: +79281234567\nКомментарий: Кухня")
        with patch.object(self.customers, "search_for_order", side_effect=RuntimeError("Offline")):
            with self.assertRaises(RuntimeError):
                await self.workflow.ready(draft)
        draft = self.store.active(100, 100)
        self.assertEqual(len(draft["payload"]["data_messages"]), 1)
        self.assertEqual((await self.workflow.ready(draft))["stage"], "data_result")


class OrderDataRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = orders_tests.OrderRoutingTests.send
    press = orders_tests.OrderRoutingTests.press
    buttons = orders_tests.OrderRoutingTests.buttons
    transport = orders_tests.OrderRoutingTests.transport
    button = orders_tests.OrderRoutingTests.button
    click = orders_tests.OrderRoutingTests.click

    async def asyncSetUp(self):
        await orders_tests.OrderRoutingTests.asyncSetUp(self)

    async def asyncTearDown(self):
        await orders_tests.OrderRoutingTests.asyncTearDown(self)

    async def test_messages_in_any_order_accumulate_until_ready_and_template_is_accepted(self):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send("Комментарий: Кухня", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "data")
        await self.send("Тетрадь: 154", user=ADMIN_ID)
        await self.send("Текущие данные:\nКлиент: +79281234567\nЦена: 50000", user=ADMIN_ID)
        self.assertIn("Кухня", self.messages[-1].text)
        self.assertIn("Тетрадь: 154", self.messages[-1].text)
        self.assertIn("Сообщений сохранено: 3", self.messages[-1].text)
        await self.click("Готово")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "data_result")
        self.assertTrue(self.button("📦 Добавить товары"))

    async def test_ready_missing_fields_then_done_command_retains_input(self):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send("Клиент: +79281234567", user=ADMIN_ID)
        await self.click("Готово")
        self.assertIn("Клиент: +79281234567", self.messages[-1].text)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "data")
        await self.send("Комментарий: Кухня", user=ADMIN_ID)
        await self.send("/done", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "data_result")

    async def test_exit_resume_and_cancel_preserve_or_explicitly_discard_collected_messages(self):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send("Клиент: +79281234567", user=ADMIN_ID)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.click("Продолжить")
        self.assertIn("Клиент: +79281234567", self.messages[-1].text)
        await self.click("❌ Отменить заказ")
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        self.assertEqual(self.repo.read().records["orders"], {})
