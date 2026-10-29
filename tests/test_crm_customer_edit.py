"""После AI правки клиента используют сохранённые поля и локальный parser."""
import copy
import unittest
from datetime import date

from config import ADMIN_ID
from services.crm.customer_edit import format_customer_edit, parse_customer_edit
from services.crm.customer_fields import CustomerError, FIELDS
from services.crm.customer_workflow import CustomerWorkflow
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.schema import ConflictError
from services.admin_workflows import AdminWorkflows
import test_crm_customer_text as text_tests
from test_crm_customers import NOW, VALUES, create


class CustomerEditParserTests(unittest.TestCase):
    def test_complete_form_roundtrip_with_dates_passport_phones_and_multiline_fields(self):
        values = dict(VALUES, extra_phones="+79181111111\n+79881111111", passport_series="0012", passport_number="000345",
            registration_address="Москва\nДомофон: 12", actual_address="Волгоград\nПодъезд 2", guarantor_id="CUST-1",
            comment="Первый комментарий\nДата: 10.10.2026\nФИО: пример в комментарии")
        parsed = parse_customer_edit(format_customer_edit(values), today=NOW.date())
        self.assertEqual(parsed, values)

    def test_blank_optional_values_are_explicitly_cleared(self):
        parsed = parse_customer_edit(format_customer_edit(VALUES))
        self.assertEqual(parsed["passport_number"], "")
        self.assertEqual(parsed["guarantor_id"], "")
        self.assertEqual(parsed["comment"], "")

    def test_date_and_phone_normalized_locally(self):
        form = format_customer_edit(dict(VALUES, birth_date=None, phone="8 (928) 123-45-67"))
        parsed = parse_customer_edit(form)
        self.assertIsNone(parsed["birth_date"])
        self.assertEqual(parsed["phone"], VALUES["phone"])

    def test_missing_header_does_not_silently_delete_existing_value(self):
        form = format_customer_edit(dict(VALUES, actual_address="Москва"))
        form = "\n".join(line for line in form.splitlines() if not line.startswith("Фактический адрес:"))
        with self.assertRaisesRegex(CustomerError, "Фактический адрес"):
            parse_customer_edit(form)

    def test_unknown_and_duplicate_headers_rejected(self):
        form = format_customer_edit(VALUES)
        for invalid in ("Статус: Надёжный\n" + form, "customer_id: NEW\n" + form,
                        form.replace("Серия паспорта:", "Основной телефон: +79181111111\nСерия паспорта:")):
            with self.subTest(invalid=invalid), self.assertRaises(CustomerError):
                parse_customer_edit(invalid)

    def test_required_values_and_bad_dates_or_passport_rejected(self):
        for changes in ({"name": ""}, {"phone": ""}, {"passport_number": "123"}):
            with self.subTest(changes=changes), self.assertRaises(CustomerError):
                parse_customer_edit(format_customer_edit(dict(VALUES, **changes)))
        with self.assertRaises(CustomerError):
            parse_customer_edit(format_customer_edit(VALUES).replace("12 марта 1980г", "31.02.1980"))


class CustomerLocalEditWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await text_tests.CustomerTextWorkflowTests.asyncSetUp(self)

    reviewed = text_tests.CustomerTextWorkflowTests.reviewed

    async def edit(self, draft, **changes):
        if draft["stage"] != "editing":
            draft = self.workflow.edit_text(draft)
        values = dict(self.workflow.values(draft["payload"]), **changes)
        draft = self.workflow.collect_edit(draft, 100, format_customer_edit(values))
        return await self.workflow.apply_edit(draft)

    async def test_swap_addresses_and_save_after_single_ai_call(self):
        self.parser.return_value = text_tests.ParsedCustomer(dict(VALUES, registration_address="А", actual_address="Б"))
        draft = await self.reviewed()
        edited = await self.edit(draft, registration_address="Б", actual_address="А")
        self.assertEqual(edited["stage"], "review")
        self.assertEqual(self.repo.read().records["customers"], {})
        self.parser.assert_called_once()
        complete = await self.workflow.commit(edited)
        customer = self.repo.read().records["customers"][complete["payload"]["customer_id"]]
        self.assertEqual((customer["registration_address"], customer["actual_address"]), ("Б", "А"))

    async def test_repeated_edits_and_checks_never_call_ai_again(self):
        draft = await self.reviewed()
        draft = await self.edit(draft, comment="Первый")
        draft = await self.edit(draft, comment="Второй", passport_series="0012")
        draft = await self.workflow.check_text(draft, refresh=True)
        self.assertEqual(self.workflow.values(draft["payload"])["comment"], "Второй")
        self.parser.assert_called_once()
        with self.assertRaises(DraftError):
            await self.workflow.prepare_text(draft)

    async def test_invalid_manual_form_keeps_original_and_can_be_replaced(self):
        draft = await self.reviewed()
        before = copy.deepcopy(self.workflow.values(draft["payload"]))
        draft = self.workflow.edit_text(draft)
        draft = self.workflow.collect_edit(draft, 1, "Дата рождения: 13.03.1980")
        with self.assertRaises(CustomerError):
            await self.workflow.apply_edit(draft)
        actual = self.store.active(100, 100)
        self.assertEqual(self.workflow.values(actual["payload"]), before)
        self.assertEqual(actual["stage"], "editing")
        form = format_customer_edit(dict(before, birth_date=date(1980, 3, 13)))
        actual = self.workflow.collect_edit(actual, 2, form)
        self.assertEqual(len(actual["payload"]["edit_messages"]), 1)
        actual = await self.workflow.apply_edit(actual)
        self.assertEqual(self.workflow.values(actual["payload"])["birth_date"], date(1980, 3, 13))
        self.parser.assert_called_once()

    async def test_discard_returns_recognized_values_unchanged(self):
        draft = await self.reviewed()
        before = copy.deepcopy(self.workflow.values(draft["payload"]))
        draft = self.workflow.edit_text(draft)
        draft = self.workflow.collect_edit(draft, 2, format_customer_edit(dict(before, name="Новое имя")))
        result = self.workflow.discard_edit(draft)
        self.assertEqual(result["stage"], "review")
        self.assertEqual(self.workflow.values(result["payload"]), before)
        self.parser.assert_called_once()

    async def test_editing_existing_customer_does_not_call_ai(self):
        identifier = create(self.customers, passport_number="000345")
        draft = await self.workflow.start(100, 100, "Сотрудник", identifier=identifier)
        self.assertEqual(draft["stage"], "editing")
        edited = await self.edit(draft, comment="Новая заметка")
        await self.workflow.commit(edited)
        self.assertEqual(self.customers.card(identifier)["customer"]["passport_number"], "000345")
        self.parser.assert_not_called()

    async def test_discard_existing_profile_edit_returns_to_card_without_record_changes(self):
        identifier = create(self.customers)
        original = self.customers.card(identifier)["customer"]
        draft = await self.workflow.start(100, 100, "Сотрудник", identifier=identifier)
        draft = self.workflow.collect_edit(draft, 1, format_customer_edit(dict(original, name="Новое имя")))
        result = self.workflow.discard_edit(draft)
        self.assertEqual(result["stage"], "cancelled")
        self.assertEqual(self.customers.card(identifier)["customer"], original)
        self.parser.assert_not_called()

    async def test_discard_after_pending_field_change_returns_to_review_keeps_that_change(self):
        identifier = create(self.customers)
        draft = await self.workflow.start(100, 100, "Сотрудник", identifier=identifier)
        draft = await self.workflow.choose_field(draft, "comment")
        draft = await self.workflow.input(draft, "Уже проверенная заметка")
        draft = self.workflow.edit_text(draft)
        result = self.workflow.discard_edit(draft)
        self.assertEqual(result["stage"], "review")
        self.assertEqual(result["payload"]["changes"]["comment"], "Уже проверенная заметка")
        self.parser.assert_not_called()

    async def test_manual_guarantor_search_requires_choice_without_ai(self):
        identifier = create(self.customers, phone="+79881111111")
        draft = await self.reviewed()
        edited = await self.edit(draft, guarantor_id=identifier)
        self.assertEqual(edited["stage"], "guarantor_results")
        chosen = await self.workflow.guarantor(edited, 0)
        self.assertEqual(self.workflow.values(chosen["payload"])["guarantor_id"], identifier)
        self.parser.assert_called_once()

    async def test_restart_preserves_manual_text_and_stage(self):
        draft = await self.reviewed()
        draft = self.workflow.edit_text(draft)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), comment="После перезапуска"))
        draft = self.workflow.collect_edit(draft, 1, form)
        restarted = CustomerWorkflow(self.customers, AdminWorkflows(CRMDrafts(self.path / "drafts.db")), parser=self.parser)
        actual = restarted.current(100, 100, draft["token"], draft["revision"])
        actual = await restarted.apply_edit(actual)
        self.assertEqual(self.workflow.values(actual["payload"])["comment"], "После перезапуска")
        self.parser.assert_called_once()

    async def test_conflict_refresh_keeps_other_admin_changes_to_unedited_fields(self):
        identifier = create(self.customers)
        draft = await self.workflow.start(100, 100, "А", identifier=identifier)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), comment="Заметка А"))
        draft = self.workflow.collect_edit(draft, 1, form)
        snapshot = self.repo.read()
        original = snapshot.records["customers"][identifier]
        op, _ = self.customers.prepare(values=dict(original, name="Имя Б"), original=original, identifier=identifier,
            token="other_admin_edit_0123456", actor_id=200, actor_name="Б", revision=snapshot.revision)
        self.repo.commit(op)
        with self.assertRaises(ConflictError):
            await self.workflow.apply_edit(draft)
        actual = self.store.active(100, 100)
        self.assertEqual(actual["payload"]["changes"], {"comment": "Заметка А"})
        actual = await self.workflow.check_text(actual, refresh=True)
        await self.workflow.commit(actual)
        self.assertEqual(self.customers.card(identifier)["customer"]["name"], "Имя Б")
        self.parser.assert_not_called()

    async def test_old_ai_edit_prompt_migrates_to_local_form_without_second_parse(self):
        draft = await self.reviewed()
        payload = dict(draft["payload"], input_version=2, messages=[{"id": 2, "text": "Изменить дату рождения"}])
        payload.pop("ai_parsed", None)
        draft = self.store.save(100, 100, draft["token"], draft["revision"], payload, stage="collecting")
        actual = self.workflow.migrate(draft)
        self.assertEqual(actual["stage"], "editing")
        self.assertEqual(actual["payload"]["edit_messages"][0]["text"], "Изменить дату рождения")
        with self.assertRaises(DraftError):
            await self.workflow.prepare_text(actual)
        self.parser.assert_called_once()


class CustomerLocalEditRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = text_tests.CustomerTextRoutingTests.send
    press = text_tests.CustomerTextRoutingTests.press
    transport = text_tests.CustomerTextRoutingTests.transport
    buttons = text_tests.CustomerTextRoutingTests.buttons
    button = text_tests.CustomerTextRoutingTests.button
    click = text_tests.CustomerTextRoutingTests.click
    reviewed = text_tests.CustomerTextRoutingTests.reviewed
    asyncTearDown = text_tests.CustomerTextRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await text_tests.CustomerTextRoutingTests.asyncSetUp(self)

    async def test_edit_button_shows_filled_form_apply_is_local_and_confirm_is_separate(self):
        await self.reviewed()
        await self.click("✏️ Изменить данные")
        self.assertTrue(self.messages[-1].text.startswith("ФИО: Иванов Иван Иванович"))
        self.assertIn("Дата рождения: 12 марта 1980г", self.messages[-1].text)
        self.assertIn("Основной телефон: +79281234567", self.messages[-1].text)
        form = self.messages[-1].text.replace("Адрес прописки: ", "Адрес прописки: Москва")
        await self.send(form, user=ADMIN_ID)
        await self.click("Применить изменения")
        self.assertIn("Москва", self.messages[-1].text)
        self.assertEqual(self.repo.read().records["customers"], {})
        self.parser.assert_called_once()
        await self.click("✅ Создать клиента")
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_back_without_changes_restores_preview_without_ai(self):
        await self.reviewed()
        await self.click("✏️ Изменить данные")
        form = self.messages[-1].text.replace("Иванов Иван Иванович", "Новое имя")
        await self.send(form, user=ADMIN_ID)
        await self.click("Назад без изменений")
        self.assertIn(VALUES["name"], self.messages[-1].text)
        self.assertNotIn("Новое имя", self.messages[-1].text)
        self.parser.assert_called_once()

    async def test_invalid_form_and_stale_apply_do_not_change_state_or_use_ai(self):
        await self.reviewed()
        await self.click("✏️ Изменить данные")
        before = copy.deepcopy(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["values"])
        stale = self.button("Применить изменения")
        await self.send("Дата рождения: 13.03.1980", user=ADMIN_ID)
        await self.press(stale, user=ADMIN_ID)
        await self.click("Применить изменения")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "editing")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["values"], before)
        self.parser.assert_called_once()

    async def test_text_in_preview_does_not_trigger_another_ai_request(self):
        await self.reviewed()
        await self.send("Дата рождения: 13.03.1980", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "review")
        self.parser.assert_called_once()


if __name__ == "__main__":
    unittest.main()
