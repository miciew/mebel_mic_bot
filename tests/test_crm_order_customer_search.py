"""Приоритет основного телефона при оформлении, без изменения общего поиска клиентов."""
import unittest
from unittest.mock import patch

from config import ADMIN_ID
from handlers.orders import show_draft
from keyboards.admin_menu import NEW_ORDER
from services.crm.customer_fields import CustomerError
from services.crm.customer_status import BLACKLIST
import test_crm_orders as orders_tests
from test_crm_customers import VALUES, create


class OrderCustomerSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await orders_tests.OrderWorkflowTests.asyncSetUp(self)

    async def find(self, query):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = self.workflow.collect_details(draft, 1, "Клиент: " + query + "\nКомментарий: Кухня")
        return await self.workflow.ready(draft)

    async def test_primary_match_excludes_additional_and_normalizes_8_plus7_spaces(self):
        primary = create(self.customers)
        create(self.customers, "additional_customer_match", phone="+79881111111", extra_phones=VALUES["phone"])
        for query in ("89281234567", "+7 (928) 123-45-67", "79281234567"):
            matches, kind = self.customers.search_for_order(query)
            self.assertEqual([customer["customer_id"] for customer in matches], [primary])
            self.assertEqual(kind, "primary_phone")
        self.assertEqual(len(self.customers.search(VALUES["phone"])), 2)
        draft = await self.find("8 (928) 123-45-67")
        self.assertEqual(draft["stage"], "data_result")
        self.assertEqual(draft["payload"]["customer_id"], primary)
        self.assertEqual(draft["payload"]["customer_match"], "primary_phone")

    async def test_additional_numbers_not_inspected_if_primary_exists(self):
        create(self.customers)
        with patch("services.crm.customers.normalize_phones", side_effect=AssertionError("Additional search must not run")):
            matches, kind = self.customers.search_for_order(VALUES["phone"])
        self.assertEqual(len(matches), 1)
        self.assertEqual(kind, "primary_phone")

    async def test_single_additional_match_can_be_selected_automatically(self):
        identifier = create(self.customers, extra_phones="+79181111111")
        draft = await self.find("89181111111")
        self.assertEqual(draft["stage"], "data_result")
        self.assertEqual(draft["payload"]["customer_id"], identifier)
        self.assertEqual(draft["payload"]["customer_match"], "additional_phone")

    async def test_multiple_additional_matches_require_manual_choice(self):
        first = create(self.customers, extra_phones="+79181111111")
        second = create(self.customers, "other_additional_match", phone="+79881111111", extra_phones="+79181111111")
        draft = await self.find("+79181111111")
        self.assertEqual(draft["stage"], "customer_candidates")
        self.assertEqual(set(draft["payload"]["candidates"]), {first, second})
        self.assertEqual(draft["payload"]["customer_match"], "additional_phone")
        expected = draft["payload"]["candidates"][1]
        draft = await self.workflow.choose_customer(draft, 1)
        self.assertEqual(draft["payload"]["customer_id"], expected)
        self.assertEqual(draft["payload"]["customer_match"], "additional_phone")

    async def test_id_name_and_birth_date_queries_keep_standard_matching(self):
        identifier = create(self.customers)
        for query in (identifier, "Иванов Иван", "Иванов Иван 12.03.1980"):
            matches, kind = self.customers.search_for_order(query)
            self.assertEqual([customer["customer_id"] for customer in matches], [identifier])
            self.assertEqual(kind, "query")

    async def test_no_phone_match_returns_empty_candidates(self):
        create(self.customers)
        draft = await self.find("+79289999999")
        self.assertEqual(draft["stage"], "customer_candidates")
        self.assertEqual(draft["payload"]["candidates"], [])

    async def test_primary_blacklist_does_not_fall_back_to_another_customer(self):
        identifier = create(self.customers)
        original = self.customers.card(identifier)["customer"]
        operation, _ = self.customers.prepare(values=original, original=original, identifier=identifier,
            token="blacklist_primary_match", actor_id=100, actor_name="Менеджер", revision=self.repo.read().revision,
            status_target="blacklist")
        self.repo.commit(operation)
        create(self.customers, "other_customer_with_phone", phone="+79881111111", extra_phones=VALUES["phone"])
        draft = await self.find(VALUES["phone"])
        self.assertEqual(draft["payload"]["customer_id"], identifier)
        self.assertEqual(draft["payload"]["customer"]["status"], BLACKLIST)
        with self.assertRaises(CustomerError):
            await self.workflow.cart(draft)

    async def test_legacy_mixed_candidates_cannot_pick_additional_over_primary(self):
        primary = create(self.customers)
        other = create(self.customers, "legacy_additional_candidate", phone="+79881111111", extra_phones=VALUES["phone"])
        draft = await self.workflow.start(100, 100, "Менеджер")
        payload = dict(draft["payload"], candidates=[primary, other],
                       details={"customer_query": VALUES["phone"], "comment": "Кухня"})
        payload.pop("customer_match", None)
        draft = self.workflow.save(draft, payload, "customer_candidates")
        draft = await self.workflow.choose_customer(draft, 1)
        self.assertEqual(draft["stage"], "data_result")
        self.assertEqual(draft["payload"]["customer_id"], primary)

    async def test_new_primary_appearing_after_additional_results_is_selected_on_old_click(self):
        create(self.customers, extra_phones="+79181111111")
        create(self.customers, "extra_candidate_for_race", phone="+79881111111", extra_phones="+79181111111")
        draft = await self.find("+79181111111")
        primary = create(self.customers, "new_primary_for_race", phone="+79181111111")
        draft = await self.workflow.choose_customer(draft, 0)
        self.assertEqual(draft["stage"], "data_result")
        self.assertEqual(draft["payload"]["customer_id"], primary)

    async def test_duplicate_primary_in_corrupt_snapshot_is_rejected(self):
        first = create(self.customers)
        second = create(self.customers, "duplicate_phone_fixture", phone="+79881111111")
        snapshot = self.repo.read()
        snapshot.records["customers"][second]["phone"] = snapshot.records["customers"][first]["phone"]
        with self.assertRaises(CustomerError):
            self.customers.search_for_order(VALUES["phone"], snapshot=snapshot)


class OrderCustomerSearchRoutingTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_primary_match_shows_selected_customer_without_ambiguous_list(self):
        primary = next(iter(self.repo.read().records["customers"]))
        create(self.service, "routing_extra_customer", phone="+79881111111", extra_phones=VALUES["phone"])
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send("Клиент: 89281234567\nКомментарий: Кухня", user=ADMIN_ID)
        await self.click("Готово")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["customer_id"], primary)
        self.assertTrue(self.button("📦 Добавить товары"))
        self.assertNotIn("Выберите клиента", self.messages[-1].text)

    async def test_additional_candidate_list_and_selected_card_show_reason(self):
        for token, phone in (("first_routing_extra", "+79881111111"), ("second_routing_extra", "+79882222222")):
            create(self.service, token, phone=phone, extra_phones="+79181111111")
        await self.send(NEW_ORDER, user=ADMIN_ID)
        await self.send("Клиент: +79181111111\nКомментарий: Кухня", user=ADMIN_ID)
        await self.click("Готово")
        self.assertIn("Совпадение по дополнительному телефону", self.messages[-1].text)
        first = self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.press(first, user=ADMIN_ID)
        self.assertIn("Совпадение по дополнительному телефону", self.messages[-1].text)
        self.assertTrue(self.button("📦 Добавить товары"))

    async def test_old_candidates_are_refreshed_when_resuming(self):
        primary = next(iter(self.repo.read().records["customers"]))
        other = create(self.service, "old_routing_extra", phone="+79881111111", extra_phones=VALUES["phone"])
        await self.send(NEW_ORDER, user=ADMIN_ID)
        draft = self.drafts.active(ADMIN_ID, ADMIN_ID)
        payload = dict(draft["payload"], candidates=[primary, other],
                       details={"customer_query": VALUES["phone"], "comment": "Кухня"})
        payload.pop("customer_match", None)
        draft = self.order_workflow.save(draft, payload, "customer_candidates")
        await show_draft(self.messages[-1], draft, self.order_workflow)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "data_result")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["customer_id"], primary)
