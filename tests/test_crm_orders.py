"""Этап 4: orders/services, постоянные черновики, fake Sheets и настоящий Router."""
import asyncio
import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

from config import ADMIN_ID
from handlers import orders as order_handlers
from keyboards.admin_menu import NEW_ORDER, ORDERS, EXIT_ADMIN
from services.admin_workflows import AdminWorkflows
from services.crm.customer_edit import format_customer_edit
from services.crm.customer_fields import CustomerError
from services.crm.customer_parser import ParsedCustomer
from services.crm.customer_status import BLACKLIST
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.order_catalog import OrderCatalog
from services.crm.order_fields import ITEM_LABELS, DETAIL_LABELS, form, money, normalize_item, parse_details, parse_form, totals
from services.crm.order_parser import decode_items, parse_items
from services.crm.orders import OrderService
from services.crm.order_workflow import OrderWorkflow
from services.crm.schema import ConflictError
import test_crm_customers as customers_tests
from test_crm_customers import NOW, VALUES, create


MANUAL = {"name": "Стол заказной", "color": "Белый", "size": "120×80", "quantity": 2,
          "unit_price": 18000, "discount": 1000, "comment": "Размеры клиента"}
DETAILS = "Клиент: +79281234567\nТетрадь: 154-А\nДоп номера: 89181111111\n+79881111111\nКомментарий: Доставить вместе"


class OrderFieldTests(unittest.TestCase):
    def test_integer_rubles_and_thousands_never_use_float_rounding(self):
        for value, expected in (("20 000 ₽", 20000), ("20 тыс.", 20000), ("1,5к", 1500), ("0", 0), ("20.00", 20)):
            self.assertEqual(money(value), expected)
        for value in (True, 1.1, "10.50", "-1", "nan", "1e5", 2**53):
            with self.subTest(value=value), self.assertRaises(CustomerError):
                money(value)

    def test_item_discount_totals_and_required_manual_comment(self):
        self.assertEqual(totals([MANUAL, dict(MANUAL, quantity=1, discount=0)]),
                         {"subtotal": 54000, "discount": 1000, "total": 53000})
        for change in ({"quantity": 0}, {"quantity": 1.5}, {"discount": 36001}, {"comment": ""},
                       {"unit_price": None}, {"product_id": "MIC1"}, {"item_type": "Каталожная"}):
            with self.subTest(change=change), self.assertRaises(CustomerError):
                normalize_item(dict(MANUAL, **change))

    def test_forms_and_one_message_details(self):
        values = parse_details(DETAILS)
        self.assertEqual(values["notebook"], "154-А")
        self.assertEqual(values["extra_phones"], "+79181111111\n+79881111111")
        self.assertEqual(parse_details(form(values, DETAIL_LABELS)), values)
        self.assertEqual(parse_details("89281234567\nКомментарий: Кухня")["customer_query"], "89281234567")
        self.assertEqual(normalize_item(parse_form(form(MANUAL, ITEM_LABELS), ITEM_LABELS))["unit_price"], 18000)
        with self.assertRaises(CustomerError):
            parse_details("Клиент: +79281234567")
        self.assertEqual(parse_details("Клиент: +79281234567\nОшибка: поле\nКомментарий: Кухня")["comment"], "Кухня")

    def test_ai_multiple_items_grounding_defaults_and_missing_fields_for_manual_correction(self):
        text = "Стол заказной, белый, цена 20 тыс., скидка 1000, комментарий: Размеры клиента. Стул"
        result = decode_items(json.dumps({"items": [{"name": "Стол заказной", "color": "белый", "unit_price": "20 тыс.",
            "discount": "1000", "comment": "Размеры клиента"}, {"name": "Стул"}]}), text)
        self.assertEqual(result[0]["unit_price"], 20000)
        self.assertEqual(result[0]["quantity"], 1)
        self.assertIsNone(result[1]["unit_price"])
        self.assertEqual(result[1]["comment"], "")
        for item in ({"name": "Диван"}, {"unit_price": "20000"}, {"status": "Оплачен"}, {"quantity": 2}, {"discount": "1"}):
            with self.subTest(item=item), self.assertRaises(CustomerError):
                decode_items(json.dumps({"items": [item]}), text)

    def test_ai_adapter_uses_separate_role_private_errors_and_timeout(self):
        with patch("services.llm.ask_llm", return_value={"success": True, "content": '{"items":[{"name":"Стул"}]}'} ) as ask:
            self.assertEqual(parse_items("Стул")[0]["name"], "Стул")
        self.assertTrue(ask.call_args.kwargs["redact_errors"])
        self.assertEqual(ask.call_args.kwargs["request_timeout"], 60)
        with patch("services.llm.ask_llm", return_value={"success": False}):
            with self.assertRaises(CustomerError):
                parse_items("Стул")


class OrderWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await customers_tests.CustomerWorkflowTests.asyncSetUp(self)
        self.frame = pd.DataFrame([{"ID": "MIC1", "Название": "Марсель", "Категория": "Диван", "Цвет": "Бежевый",
                                   "Размер": "240×100", "Цена": 82000}])
        catalog_patch = patch("services.query_parser.get_catalog", side_effect=lambda: self.frame)
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)
        self.catalog = OrderCatalog(lambda: self.frame)
        self.service = OrderService(self.customers, self.catalog)
        self.item_parser = Mock(return_value=[normalize_item(MANUAL)])
        self.customer_parser = Mock(return_value=ParsedCustomer(dict(VALUES)))
        self.workflow = OrderWorkflow(self.service, self.admin, item_parser=self.item_parser, customer_parser=self.customer_parser)

    async def cart(self, *, existing=True):
        if existing:
            self.customer_id = create(self.customers)
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = await self.workflow.details(draft, DETAILS)
        if not existing:
            draft = self.workflow.begin_customer(draft)
            draft = self.workflow.collect(draft, 1, "Иванов Иван Иванович 12.03.1980 89281234567")
            draft = await self.workflow.ready(draft)
            draft = await self.workflow.accept_customer(draft)
        return await self.workflow.cart(draft)

    async def with_manual(self, **kwargs):
        draft = self.workflow.begin_add(await self.cart(**kwargs), "manual")
        draft = self.workflow.collect(draft, 2, "Стол заказной 2 шт по 18000 скидка 1000 комментарий Размеры клиента")
        draft = await self.workflow.ready(draft)
        return self.workflow.accept_items(draft)

    async def reviewed(self, **kwargs):
        return await self.workflow.review(await self.with_manual(**kwargs))

    async def test_atomic_new_customer_order_items_history_and_no_payment_setup(self):
        draft = await self.reviewed(existing=False)
        before = self.repo.read().records
        self.assertEqual(before["customers"], {})
        self.assertEqual(before["orders"], {})
        before_writes = len(self.repo.transport.writes)
        complete = await self.workflow.commit(draft)
        self.assertEqual(len(self.repo.transport.writes), before_writes + 1)
        data = self.repo.read().records
        self.assertEqual([len(data[key]) for key in ("customers", "orders", "items", "history")], [1, 1, 1, 3])
        order = next(iter(data["orders"].values()))
        self.assertEqual(order["total"], 35000)
        self.assertEqual(order["payment_type"], "")
        self.assertEqual(order["payment_status"], "")
        self.assertIsNone(order["balance"])
        self.assertEqual(data["schedule"], {})
        self.assertEqual(data["payments"], {})
        customer = next(iter(data["customers"].values()))
        self.assertEqual(customer["extra_phones"], "")
        self.assertEqual(order["extra_phones"], "+79181111111\n+79881111111")
        replay = self.workflow.current(100, 100, draft["token"], draft["revision"], replay=True)
        self.assertEqual(await self.workflow.commit(replay), complete)
        self.assertEqual(self.repo.read().records, data)

    async def test_catalog_search_snapshot_and_local_edit_do_not_change_catalog(self):
        draft = self.workflow.begin_add(await self.cart(), "catalog")
        draft = await self.workflow.catalog_search(draft, "MIC1")
        draft = await self.workflow.add_catalog(draft, 0)
        draft = self.workflow.edit_item(draft, "items", 0)
        edited = dict(draft["payload"]["items"][0], quantity=3, unit_price=80000, discount=1000, color="Серый")
        draft = self.workflow.collect(draft, 2, form(edited, ITEM_LABELS))
        draft = await self.workflow.ready(draft)
        self.frame.loc[0, "Цена"] = 90000
        complete = await self.workflow.commit(await self.workflow.review(draft))
        card = self.service.card(complete["payload"]["order_id"])
        self.assertEqual(card["order"]["total"], 239000)
        self.assertEqual(card["items"][0]["unit_price"], 80000)
        self.assertEqual(card["items"][0]["color"], "Серый")
        self.assertEqual(self.frame.iloc[0]["Цвет"], "Бежевый")
        self.item_parser.assert_not_called()

    async def test_manual_missing_comment_edited_locally_without_second_ai(self):
        self.item_parser.return_value = [normalize_item(dict(MANUAL, comment=""), complete=False)]
        draft = self.workflow.begin_add(await self.cart(), "manual")
        draft = self.workflow.collect(draft, 2, "Стол")
        draft = await self.workflow.ready(draft)
        with self.assertRaises(CustomerError):
            self.workflow.accept_items(draft)
        draft = self.workflow.edit_item(draft, "pending_items", 0)
        draft = self.workflow.collect(draft, 3, form(MANUAL, ITEM_LABELS))
        draft = await self.workflow.ready(draft)
        self.assertEqual(len(self.workflow.accept_items(draft)["payload"]["items"]), 1)
        self.item_parser.assert_called_once()

    async def test_customer_inside_order_uses_local_form_after_ai_and_keeps_data_on_order_edit(self):
        draft = await self.cart(existing=False)
        draft = self.workflow.change_details(draft)
        draft = await self.workflow.details(draft, DETAILS.replace("Доставить вместе", "Доставить позже"))
        draft = self.workflow.edit_customer(draft)
        draft = self.workflow.collect(draft, 3, format_customer_edit(dict(VALUES, name="Иванов Пётр")))
        draft = await self.workflow.ready(draft)
        draft = await self.workflow.accept_customer(draft)
        self.assertEqual(draft["payload"]["new_customer"]["name"], "Иванов Пётр")
        self.assertEqual(draft["payload"]["details"]["comment"], "Доставить позже")
        self.customer_parser.assert_called_once()

    async def test_nested_customer_requires_unique_phone_and_existing_guarantor(self):
        create(self.customers)
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = await self.workflow.details(draft, DETAILS.replace("+79281234567", "+79289999999"))
        draft = self.workflow.begin_customer(draft)
        draft = self.workflow.collect(draft, 1, "Клиент")
        draft = await self.workflow.ready(draft)
        with self.assertRaises(CustomerError):
            await self.workflow.accept_customer(draft)

    async def test_blacklist_blocks_cart_and_commit_after_other_admin_changes_status(self):
        draft = await self.reviewed()
        original = self.customers.card(self.customer_id)["customer"]
        operation, _ = self.customers.prepare(values=original, original=original, identifier=self.customer_id,
            token="blacklist_order_customer", actor_id=200, actor_name="Другой", revision=self.repo.read().revision, status_target="blacklist")
        self.repo.commit(operation)
        with self.assertRaises(CustomerError):
            await self.workflow.review(draft)
        with self.assertRaises(ConflictError):
            await self.workflow.commit(draft)
        with self.assertRaises(CustomerError):
            await self.workflow.cart(draft)
        self.assertEqual(self.repo.read().records["orders"], {})

    async def test_phone_search_candidates_are_manual_and_main_phone_has_priority(self):
        first = create(self.customers, extra_phones="+79181111111")
        second = create(self.customers, "second_customer_for_order", phone="+79881111111", extra_phones="+79181111111")
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = await self.workflow.details(draft, "Клиент: +79181111111\nКомментарий: Заказ")
        self.assertEqual(draft["stage"], "customer_candidates")
        self.assertEqual(set(draft["payload"]["candidates"]), {first, second})
        draft = await self.workflow.choose_customer(draft, 1)
        self.assertEqual(draft["payload"]["customer_id"], draft["payload"]["candidates"][1])

    async def test_restart_ownership_stale_buttons_and_conflicting_workflow(self):
        draft = await self.with_manual()
        restarted = OrderWorkflow(self.service, AdminWorkflows(CRMDrafts(self.path / "drafts.db")))
        self.assertEqual(restarted.current(100, 100, draft["token"], draft["revision"]), draft)
        with self.assertRaises(DraftError):
            restarted.current(200, 200, draft["token"])
        with self.assertRaises(DraftError):
            restarted.current(100, 100, draft["token"], draft["revision"] - 1)
        with self.assertRaises(DraftError):
            self.admin.begin(100, 100, "create_customer")
        with self.assertRaises(DraftError):
            await self.workflow.commit(draft)

    async def test_lost_ack_recovery_after_restart_has_no_duplicates(self):
        draft = await self.reviewed(existing=False)
        self.repo.transport.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.workflow.commit(draft)
        saving = self.store.active(100, 100)
        self.assertEqual(saving["stage"], "saving")
        with self.assertRaises(DraftError):
            self.store.cancel(100, 100, saving["token"], saving["revision"])
        with self.assertRaises(DraftError):
            self.workflow.change_details(saving)
        restarted = OrderWorkflow(self.service, AdminWorkflows(CRMDrafts(self.path / "drafts.db")))
        await restarted.commit(saving)
        self.assertEqual(len(self.repo.read().records["orders"]), 1)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_fail_before_dispatch_and_safe_retry_require_immutable_operation(self):
        draft = await self.reviewed()
        self.repo.transport.fail_before_write = True
        with self.assertRaises(Exception):
            await self.workflow.commit(draft)
        saving = self.store.active(100, 100)
        self.assertEqual(saving["stage"], "saving")
        self.repo.transport.fail_before_write = False
        state = self.repo.operation_state(saving["payload"]["operation"]["token"])
        from datetime import datetime
        self.repo.clock = lambda: datetime.fromisoformat(state["dispatched_at"]) + timedelta(seconds=241)
        await self.workflow.commit(saving)
        self.assertEqual(len(self.repo.read().records["orders"]), 1)

    async def test_parallel_admins_and_revision_conflict_do_not_duplicate_or_overwrite(self):
        first = await self.reviewed()
        self.store.set_mode(200, 200, "admin")
        second = await self.workflow.start(200, 200, "Второй")
        second = await self.workflow.details(second, DETAILS)
        second = await self.workflow.cart(second)
        second = self.workflow.begin_add(second, "manual")
        second = self.workflow.collect(second, 1, "Стол")
        second = self.workflow.accept_items(await self.workflow.ready(second))
        second = await self.workflow.review(second)
        await self.workflow.commit(first)
        with self.assertRaises(ConflictError):
            await self.workflow.commit(second)
        await self.workflow.commit(await self.workflow.review(second))
        self.assertEqual(len(self.repo.read().records["orders"]), 2)

    async def test_cancel_new_customer_order_leaves_no_records(self):
        draft = await self.with_manual(existing=False)
        self.store.cancel(100, 100, draft["token"], draft["revision"])
        records = self.repo.read().records
        self.assertTrue(all(not records[key] for key in records))

    async def test_order_search_all_customer_phones_notebook_and_ids(self):
        complete = await self.workflow.commit(await self.reviewed())
        identifier = complete["payload"]["order_id"]
        for query in (identifier, "154-А", "Иванов Иван", "+79281234567", "+79181111111", "+79881111111"):
            with self.subTest(query=query):
                self.assertEqual(self.service.search(query)[0]["order_id"], identifier)
        self.assertEqual(self.service.search("несуществующий"), [])

    async def test_nested_guarantor_selection_is_manual_and_links_existing_customer(self):
        guarantor = create(self.customers, phone="+79189999999")
        self.customer_parser.return_value = ParsedCustomer(dict(VALUES), "+79189999999")
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = await self.workflow.details(draft, DETAILS)
        draft = self.workflow.begin_customer(draft)
        draft = self.workflow.collect(draft, 1, "Клиент, поручитель +79189999999")
        draft = await self.workflow.ready(draft)
        self.assertEqual(draft["stage"], "customer_guarantor")
        draft = await self.workflow.choose_guarantor(draft, 0)
        draft = await self.workflow.accept_customer(draft)
        self.assertEqual(draft["payload"]["new_customer"]["guarantor_id"], guarantor)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_deleted_catalog_product_blocks_review_but_price_change_keeps_snapshot(self):
        draft = self.workflow.begin_add(await self.cart(), "catalog")
        draft = await self.workflow.catalog_search(draft, "Марсель")
        draft = await self.workflow.add_catalog(draft, 0)
        self.frame.loc[0, "ID"] = "MIC-OTHER"
        with self.assertRaises(CustomerError):
            await self.workflow.review(draft)
        draft = self.workflow.remove_item(draft, "items", 0)
        with self.assertRaises(CustomerError):
            await self.workflow.review(draft)

    async def test_ai_error_and_invalid_manual_edit_preserve_inputs_across_restart(self):
        draft = self.workflow.begin_add(await self.cart(), "manual")
        draft = self.workflow.collect(draft, 2, "Стол 2 шт")
        self.item_parser.side_effect = CustomerError("AI недоступен")
        with self.assertRaises(CustomerError):
            await self.workflow.ready(draft)
        restarted = CRMDrafts(self.path / "drafts.db").active(100, 100)
        self.assertEqual(restarted["payload"]["manual_messages"][0]["text"], "Стол 2 шт")
        self.item_parser.side_effect = None
        draft = await self.workflow.ready(restarted)
        draft = self.workflow.edit_item(draft, "pending_items", 0)
        bad_form = form(dict(MANUAL, discount=999999), ITEM_LABELS)
        draft = self.workflow.collect(draft, 3, bad_form)
        with self.assertRaises(CustomerError):
            await self.workflow.ready(draft)
        self.assertEqual(self.store.active(100, 100)["payload"]["pending_items"][0]["discount"], 1000)
        self.assertEqual(self.store.active(100, 100)["payload"]["edit_messages"][0]["text"], bad_form)
        draft = self.workflow.back(draft)
        self.assertEqual(draft["stage"], "manual_preview")

    async def test_removed_item_does_not_change_other_items_or_allow_stale_action(self):
        self.item_parser.return_value = [normalize_item(MANUAL), normalize_item(dict(MANUAL, quantity=1, discount=0))]
        draft = await self.with_manual()
        old = draft
        draft = self.workflow.remove_item(draft, "items", 0)
        self.assertEqual(totals(draft["payload"]["items"])["total"], 18000)
        with self.assertRaises(DraftError):
            self.workflow.current(100, 100, old["token"], old["revision"])
        with self.assertRaises(DraftError):
            self.workflow.accept_items(draft)

    async def test_search_reuses_filters_sorting_and_limit_and_catalog_duplicates_block_add(self):
        self.frame = pd.DataFrame([{"ID": str(index), "Название": f"Диван {index}", "Категория": "Диван", "Цена": index * 1000}
                                   for index in range(1, 8)])
        with patch("services.card_settings.get_search_limit", return_value=3):
            self.assertEqual(len(self.catalog.search("диван")), 3)
        self.assertEqual(self.catalog.search("неизвестная модель"), [])
        self.frame.loc[1, "ID"] = "1"
        with self.assertRaises(CustomerError):
            self.catalog.item("1")

    async def test_concurrent_confirmation_keeps_one_order(self):
        draft = await self.reviewed()
        result = await asyncio.gather(self.workflow.commit(draft), self.workflow.commit(draft), return_exceptions=True)
        self.assertTrue(any(isinstance(value, dict) and value["stage"] == "complete" for value in result))
        self.assertEqual(len(self.repo.read().records["orders"]), 1)

    async def test_order_from_customer_card_only_needs_comment_and_partial_edit_keeps_optional_fields(self):
        identifier = create(self.customers)
        draft = await self.workflow.start(100, 100, "Менеджер", customer_id=identifier)
        draft = await self.workflow.details(draft, "Комментарий: Кухня")
        self.assertEqual(draft["payload"]["customer_id"], identifier)
        draft = self.workflow.change_details(draft)
        draft = await self.workflow.details(draft, "Тетрадь: 15-А\nКомментарий: Другая кухня")
        draft = self.workflow.change_details(draft)
        draft = await self.workflow.details(draft, "Комментарий: Кухня и стол")
        self.assertEqual(draft["payload"]["details"]["notebook"], "15-А")


class OrderRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = customers_tests.CustomerRoutingTests.send
    press = customers_tests.CustomerRoutingTests.press
    buttons = customers_tests.CustomerRoutingTests.buttons
    transport = customers_tests.CustomerRoutingTests.transport
    button = customers_tests.CustomerRoutingTests.button
    click = customers_tests.CustomerRoutingTests.click

    async def asyncSetUp(self):
        await customers_tests.CustomerRoutingTests.asyncSetUp(self)
        self.order_parser = Mock(return_value=[normalize_item(MANUAL)])
        self.order_service = OrderService(self.service, OrderCatalog(lambda: self.products))
        self.order_workflow = OrderWorkflow(self.order_service, self.admin, item_parser=self.order_parser, customer_parser=self.parser)
        self.dp["order_workflow"] = self.order_workflow
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        self.routers = (order_handlers.router, *self.routers)
        self.dp.include_routers(*self.routers)
        create(self.service)

    async def asyncTearDown(self):
        await customers_tests.CustomerRoutingTests.asyncTearDown(self)

    async def prepare_order(self):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send(DETAILS, user=ADMIN_ID)
        await self.click("Готово")
        await self.click("📦 Добавить товары")
        await self.click("✍️ Вручную")
        await self.send("Стол заказной", user=ADMIN_ID)
        await self.click("Готово")
        await self.click("✅ Добавить позиции")
        await self.click("➡️ Проверить заказ")

    async def test_minimum_workflow_separate_confirmation_replay_and_search(self):
        await self.prepare_order()
        self.assertEqual(self.repo.read().records["orders"], {})
        save = self.button("✅ ОФОРМИТЬ ЗАКАЗ")
        await self.press(save, user=ADMIN_ID)
        await self.press(save, user=ADMIN_ID)
        self.assertEqual(len(self.repo.read().records["orders"]), 1)
        self.assertIn("Оплата не настроена", self.messages[-1].text)
        await self.send(ORDERS, user=ADMIN_ID)
        await self.click("🔎 Найти заказ")
        await self.send("154-А", user=ADMIN_ID)
        self.assertIn("Заказов: 1", self.messages[-1].text)
        for message in self.messages:
            if message.reply_markup:
                for row in message.reply_markup.inline_keyboard:
                    self.assertTrue(all(len(button.callback_data.encode()) <= 64 for button in row))

    async def test_access_foreign_owner_group_mismatched_chat_and_stale_callbacks(self):
        await self.prepare_order()
        save = self.button("✅ ОФОРМИТЬ ЗАКАЗ")
        for kwargs in ({"user": 999999}, {"user": ADMIN_ID, "chat_type": "group"}, {"user": ADMIN_ID, "chat_id": ADMIN_ID + 1}):
            await self.press(save, **kwargs)
        self.assertEqual(self.repo.read().records["orders"], {})
        await self.click("📦 Товары")
        await self.press(save, user=ADMIN_ID)
        self.assertEqual(self.repo.read().records["orders"], {})

    async def test_exit_requires_confirmation_and_resume_keeps_order(self):
        await self.prepare_order()
        token = self.drafts.active(ADMIN_ID, ADMIN_ID)["token"]
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["token"], token)
        await self.click("Продолжить")
        self.assertIn("Проверьте заказ", self.messages[-1].text)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.click("Отменить операцию и выйти")
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        self.assertEqual(self.repo.read().records["orders"], {})

    async def test_catalog_add_and_workflow_guard_preserve_order(self):
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send(DETAILS, user=ADMIN_ID)
        await self.click("Готово")
        await self.click("📦 Добавить товары")
        await self.click("🔎 Из каталога")
        await self.send("125", user=ADMIN_ID)
        await self.click("✅ Добавить выбранные — 1")
        draft = self.drafts.active(ADMIN_ID, ADMIN_ID)
        self.assertEqual(draft["payload"]["items"][0]["product_id"], "125")
        await self.press("cu:new", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
        self.assertIn("незавершённая операция", self.messages[-1].text)

    async def test_manual_form_is_separate_and_changes_do_not_call_ai_again(self):
        await self.prepare_order()
        await self.click("📦 Товары")
        label = next(button.text for row in self.messages[-1].reply_markup.inline_keyboard for button in row if button.text.startswith("✏️ 1."))
        await self.click(label)
        self.assertTrue(self.messages[-1].text.startswith("Название:"))
        await self.send(form(dict(MANUAL, quantity=3), ITEM_LABELS), user=ADMIN_ID)
        await self.click("Применить изменения")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["items"][0]["quantity"], 3)
        self.order_parser.assert_called_once()

    async def test_nested_customer_guarantor_preview_and_final_order(self):
        phone = "+79289999999"
        self.parser.return_value = ParsedCustomer(dict(VALUES, phone=phone), VALUES["phone"])
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send(DETAILS.replace(VALUES["phone"], phone), user=ADMIN_ID)
        await self.click("Готово")
        await self.click("➕ Создать клиента")
        await self.send("Иванов Иван Иванович " + phone, user=ADMIN_ID)
        await self.click("Готово")
        pick = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.press(pick, user=ADMIN_ID)
        existing_id = next(iter(self.repo.read().records["customers"]))
        self.assertIn(existing_id, self.messages[-1].text)
        await self.click("✅ Использовать клиента")
        await self.click("📦 Добавить товары")
        await self.click("✍️ Вручную")
        await self.send("Стол заказной", user=ADMIN_ID)
        await self.click("Готово")
        await self.click("✅ Добавить позиции")
        await self.click("➡️ Проверить заказ")
        self.assertEqual(len(self.repo.read().records["customers"]), 1)
        await self.click("✅ ОФОРМИТЬ ЗАКАЗ")
        self.assertEqual(len(self.repo.read().records["customers"]), 2)

    async def test_order_links_to_customer_and_back_to_list(self):
        await self.prepare_order()
        await self.click("✅ ОФОРМИТЬ ЗАКАЗ")
        await self.click("👤 Клиент")
        await self.click("📦 Заказы")
        self.assertIn("Заказов: 1", self.messages[-1].text)
        pick = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.press(pick, user=ADMIN_ID)
        self.assertIn("Оплата не настроена", self.messages[-1].text)
