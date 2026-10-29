"""Новый UX клиента: локальная проверка ответа AI, fake parser и fake Google Sheets."""
import json
import unittest
from datetime import date
from unittest.mock import Mock, patch
from types import SimpleNamespace

from config import ADMIN_ID
from handlers import customers
from services.admin_workflows import AdminWorkflows
from services.crm.customer_fields import CustomerError
from services.crm.customer_parser import ParsedCustomer, SYSTEM_PROMPT, decode_response, parse_customer, validate_response
from services.crm.customer_workflow import CustomerWorkflow
from services.crm.customer_edit import format_customer_edit
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.schema import ConflictError
import test_crm_customers as customer_tests
from test_crm_customers import NOW, VALUES, create

TEXT = "Иванов Иван Иванович 12.03.1980 8 (928) 123-45-67"


class CustomerResponseTests(unittest.TestCase):
    def test_unlabelled_input_normalizes_three_independent_fields(self):
        response = {"fields": {"name": "Иванов Иван Иванович", "birth_date": "12.03.1980", "phone": "8 (928) 123-45-67"}}
        parsed = decode_response(json.dumps(response, ensure_ascii=False), TEXT, today=NOW.date())
        self.assertEqual(parsed.fields, VALUES)

    def test_extra_phones_and_passport_leading_zeros(self):
        text = "Доп телефоны: 89181111111 и +79881111111. Паспорт 0012 000345"
        parsed = validate_response({"fields": {"extra_phones": "89181111111\n+79881111111",
            "passport_series": "0012", "passport_number": "000345"}}, text)
        self.assertEqual(parsed.fields["extra_phones"], "+79181111111\n+79881111111")
        self.assertEqual(parsed.fields["passport_number"], "000345")

    def test_missing_optional_fields_are_not_invented(self):
        self.assertEqual(validate_response({"fields": {"name": "Иванов Иван"}}, "Иванов Иван").fields, {"name": "Иванов Иван"})

    def test_original_name_case_is_restored_from_source(self):
        result = validate_response({"fields": {"name": "Иванов Иван"}}, "иванов   иван 89281234567")
        self.assertEqual(result.fields["name"], "иванов иван")

    def test_hallucinated_or_rewritten_values_are_rejected(self):
        for fields in ({"phone": "89181111111"}, {"name": "Петров Пётр"}, {"registration_address": "Москва"},
                       {"passport_number": "123456"}, {"name": "Иванов Иван Иванович 12.03.1980 8 (928) 123-45-67"}):
            with self.subTest(fields=fields), self.assertRaises(CustomerError):
                validate_response({"fields": fields}, TEXT)

    def test_unknown_technical_fields_wrong_types_and_invalid_dates_rejected(self):
        for response in ({"fields": {"status": "Надёжный"}}, {"fields": {"customer_id": "CUST-1"}},
                         {"fields": {"guarantor_id": "CUST-1"}}, {"fields": {"name": None}},
                         {"fields": []}, {"fields": {"phone": 89281234567}}, {"warnings": "ошибка"},
                         {"fields": {"birth_date": "31.02.1980"}}):
            with self.subTest(response=response), self.assertRaises(CustomerError):
                validate_response(response, TEXT + " 31.02.1980")

    def test_clear_only_explicit_optional_fields(self):
        for text, key in (("Удали доп телефоны", "extra_phones"), ("без поручителя", "guarantor_id"),
                          ("Очисти дату рождения", "birth_date"), ("поручитель: нет", "guarantor_id")):
            self.assertIn(key, validate_response({"clear_fields": [key]}, text).fields)
        for text, key in (("Иванов Иван", "extra_phones"), ("Удали основной телефон", "phone"),
                          ("Удали ФИО", "name"), ("Удали друга из комментария", "birth_date"),
                          ("Не удали доп телефоны", "extra_phones")):
            with self.subTest(text=text), self.assertRaises(CustomerError):
                validate_response({"clear_fields": [key]}, text)

    def test_guarantor_query_is_separate_and_must_come_from_source(self):
        response = validate_response({"fields": {"name": "Иванов Иван"}, "guarantor_query": "Петров Пётр"},
                                     "Иванов Иван, поручитель Петров Пётр")
        self.assertEqual(response.guarantor_query, "Петров Пётр")
        with self.assertRaises(CustomerError):
            validate_response({"guarantor_query": "CUST-invented"}, TEXT)

    def test_incomplete_json_rejected_and_markdown_wrapper_accepted(self):
        with self.assertRaises(CustomerError):
            decode_response('{"fields":', TEXT)
        self.assertEqual(decode_response('```json\n{"fields":{"name":"Иванов Иван"}}\n```', TEXT).fields,
                         {"name": "Иванов Иван"})


class CustomerAIAdapterTests(unittest.TestCase):
    def test_new_role_and_prompt_are_sent_to_existing_ai_service(self):
        response = {"success": True, "content": json.dumps({"fields": {
            "name": "Иванов Иван Иванович", "birth_date": "12.03.1980", "phone": "8 (928) 123-45-67"}})}
        with patch("services.llm.ask_llm", return_value=response) as ask:
            result = parse_customer(TEXT, today=NOW.date())
        self.assertEqual(result.fields, VALUES)
        self.assertEqual(ask.call_args.args[0], SYSTEM_PROMPT)
        self.assertEqual(ask.call_args.args[1], "Текст сотрудника для разбора:\n" + TEXT)
        self.assertEqual(ask.call_args.kwargs, {"temperature": 0, "redact_errors": True, "request_timeout": 60})

    def test_ai_failure_has_safe_message_without_provider_details(self):
        with patch("services.llm.ask_llm", return_value={"success": False, "error": "private-value"}):
            with self.assertRaises(CustomerError) as error:
                parse_customer(TEXT)
        self.assertNotIn("private-value", str(error.exception))
        self.assertIn("Текст сохранён", str(error.exception))

    def test_empty_text_is_not_sent(self):
        with patch("services.llm.ask_llm") as ask:
            with self.assertRaises(CustomerError):
                parse_customer("")
        ask.assert_not_called()

    def test_provider_fallback_keeps_role_and_does_not_log_client_data(self):
        from services import llm
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"fields": {}}'),
                                                         finish_reason="stop")], model="offline-model", usage=None)
        with (patch.object(llm, "MODELS", ["offline-1", "offline-2"]), patch.object(llm, "_llm_log") as log,
              patch.object(llm.client.chat.completions, "create", side_effect=[RuntimeError("private-value"), result]) as send):
            response = llm.ask_llm(SYSTEM_PROMPT, "private-value", redact_errors=True, request_timeout=60)
        self.assertTrue(response["success"])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.kwargs["messages"][0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertEqual(send.call_args.kwargs["timeout"], 60)
        self.assertNotIn("private-value", str(log.call_args_list))

    def test_workflow_defaults_to_ai_parser(self):
        coordinator = Mock()
        workflow = CustomerWorkflow(Mock(), coordinator)
        self.assertIs(workflow.parser, parse_customer)


class CustomerTextWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await customer_tests.CustomerWorkflowTests.asyncSetUp(self)
        self.parser = Mock(return_value=ParsedCustomer(dict(VALUES)))
        self.workflow = CustomerWorkflow(self.customers, self.admin, parser=self.parser)

    async def reviewed(self):
        draft = await self.workflow.start(100, 100, "Сотрудник")
        draft = self.workflow.collect_text(draft, 1, TEXT)
        return await self.workflow.prepare_text(draft)

    async def test_multiple_messages_no_ai_or_sheet_writes_until_ready_then_confirm(self):
        draft = await self.workflow.start(100, 100, "Сотрудник")
        self.assertEqual(draft["stage"], "collecting")
        draft = self.workflow.collect_text(draft, 1, "Иванов Иван Иванович")
        draft = self.workflow.collect_text(draft, 2, "12.03.1980 89281234567")
        replay = self.workflow.collect_text(draft, 2, "12.03.1980 89281234567")
        self.assertEqual(replay, draft)
        self.parser.assert_not_called()
        self.assertEqual(self.repo.read().records["customers"], {})
        draft = await self.workflow.prepare_text(draft)
        self.parser.assert_called_once_with("Иванов Иван Иванович\n12.03.1980 89281234567", today=NOW.date())
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(self.repo.read().records["customers"], {})
        await self.workflow.commit(draft)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_missing_main_phone_retains_other_fields_and_requests_only_missing(self):
        self.parser.return_value = ParsedCustomer({"name": VALUES["name"], "birth_date": VALUES["birth_date"]})
        draft = await self.reviewed()
        self.assertEqual(draft["stage"], "text_review")
        self.assertIn("Основной телефон", draft["payload"]["validation_error"])
        with self.assertRaises(DraftError):
            await self.workflow.commit(draft)
        draft = self.workflow.edit_text(draft)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), phone=VALUES["phone"]))
        draft = self.workflow.collect_edit(draft, 2, form)
        draft = await self.workflow.apply_edit(draft)
        self.assertEqual(self.workflow.values(draft["payload"])["birth_date"], date(1980, 3, 12))
        self.assertEqual(draft["stage"], "review")
        self.parser.assert_called_once()

    async def test_ai_failure_preserves_original_messages_and_can_retry_after_restart(self):
        draft = await self.workflow.start(100, 100, "Сотрудник")
        draft = self.workflow.collect_text(draft, 1, TEXT)
        self.parser.side_effect = CustomerError("AI недоступен")
        with self.assertRaises(CustomerError):
            await self.workflow.prepare_text(draft)
        restarted = CRMDrafts(self.path / "drafts.db")
        self.assertEqual(restarted.active(100, 100)["payload"]["messages"][0]["text"], TEXT)
        self.parser.side_effect = None
        draft = await self.workflow.prepare_text(restarted.active(100, 100))
        self.assertEqual(draft["stage"], "review")

    async def test_text_edit_changes_only_recognized_field_and_keeps_original(self):
        identifier = create(self.customers, passport_number="000345")
        draft = await self.workflow.start(100, 100, "Сотрудник", identifier=identifier)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), birth_date=date(1980, 3, 13)))
        draft = self.workflow.collect_edit(draft, 1, form)
        draft = await self.workflow.apply_edit(draft)
        self.assertEqual(draft["payload"]["changes"], {"birth_date": date(1980, 3, 13)})
        await self.workflow.commit(draft)
        actual = self.customers.card(identifier)["customer"]
        self.assertEqual(actual["passport_number"], "000345")
        self.assertEqual(actual["name"], VALUES["name"])
        self.assertEqual(actual["birth_date"], date(1980, 3, 13))
        self.parser.assert_not_called()

    async def test_duplicate_main_phone_blocks_save_and_accepts_text_correction(self):
        create(self.customers)
        draft = await self.reviewed()
        self.assertEqual(draft["stage"], "text_review")
        self.assertIn("существует", draft["payload"]["validation_error"])
        draft = self.workflow.edit_text(draft)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), phone="+79881111111"))
        draft = self.workflow.collect_edit(draft, 2, form)
        draft = await self.workflow.apply_edit(draft)
        await self.workflow.commit(draft)
        self.assertEqual(len(self.repo.read().records["customers"]), 2)

    async def test_guarantor_candidates_require_choice_and_not_written_automatically(self):
        a = create(self.customers, phone="+79181111111", extra_phones="+79881111111")
        b = create(self.customers, "customer_operation_02", phone="+79182222222", extra_phones="+79881111111")
        self.parser.return_value = ParsedCustomer(dict(VALUES), "+79881111111")
        draft = await self.reviewed()
        self.assertEqual(draft["stage"], "guarantor_results")
        self.assertEqual(set(draft["payload"]["candidates"]), {a, b})
        with self.assertRaises(DraftError):
            await self.workflow.commit(draft)
        index = draft["payload"]["candidates"].index(b)
        draft = await self.workflow.guarantor(draft, index)
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(self.workflow.values(draft["payload"])["guarantor_id"], b)

    async def test_old_wrong_name_draft_migrates_without_losing_text(self):
        old = CustomerWorkflow(self.customers, self.admin)
        draft = await old.start(100, 100, "Сотрудник")
        payload = dict(draft["payload"], values={"name": TEXT}, field="birth_date")
        payload.pop("input_version")
        draft = self.store.save(100, 100, draft["token"], draft["revision"], payload, stage="field")
        draft = self.workflow.migrate(draft)
        self.assertEqual(draft["stage"], "collecting")
        self.assertIn(TEXT, draft["payload"]["messages"][0]["text"])
        draft = await self.workflow.prepare_text(draft)
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(self.workflow.values(draft["payload"])["name"], VALUES["name"])

    async def test_save_with_new_unparsed_input_is_blocked(self):
        draft = await self.reviewed()
        draft = self.workflow.edit_text(draft)
        draft = self.workflow.collect_edit(draft, 2, format_customer_edit(dict(VALUES, phone="+79181111111")))
        with self.assertRaises(DraftError):
            await self.workflow.review(draft)
        with self.assertRaises(DraftError):
            await self.workflow.commit(draft)


class CustomerTextRoutingTests(unittest.IsolatedAsyncioTestCase):
    send = customer_tests.CustomerRoutingTests.send
    press = customer_tests.CustomerRoutingTests.press
    buttons = customer_tests.CustomerRoutingTests.buttons
    transport = customer_tests.CustomerRoutingTests.transport
    button = customer_tests.CustomerRoutingTests.button
    click = customer_tests.CustomerRoutingTests.click
    asyncTearDown = customer_tests.CustomerRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await customer_tests.CustomerRoutingTests.asyncSetUp(self)
        self.parser = Mock(return_value=ParsedCustomer(dict(VALUES)))
        self.workflow = CustomerWorkflow(self.service, self.admin, parser=self.parser)
        self.dp["customer_workflow"] = self.workflow

    async def reviewed(self):
        await self.press("cu:new", user=ADMIN_ID)
        await self.send(TEXT, user=ADMIN_ID)
        await self.click("Готово")

    async def test_free_text_preview_and_confirmation_then_replay_do_not_duplicate(self):
        await self.reviewed()
        self.assertIn("Проверьте клиента", self.messages[-1].text)
        self.assertIn("12 марта 1980г", self.messages[-1].text)
        self.assertEqual(self.repo.read().records["customers"], {})
        data = self.button("✅ Создать клиента")
        await self.press(data, user=ADMIN_ID)
        await self.press(data, user=ADMIN_ID)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)
        self.parser.assert_called_once()

    async def test_missing_required_data_has_no_save_button_then_text_completes_it(self):
        self.parser.return_value = ParsedCustomer({"name": VALUES["name"]})
        await self.reviewed()
        self.assertIn("Основной телефон", self.messages[-1].text)
        self.assertNotIn("✅ Создать клиента", [button.text for button in self.buttons()])
        await self.click("✏️ Изменить данные")
        values = self.workflow.values(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"])
        await self.send(format_customer_edit(dict(values, phone=VALUES["phone"])), user=ADMIN_ID)
        await self.click("Применить изменения")
        self.assertIn("✅ Создать клиента", [button.text for button in self.buttons()])

    async def test_review_correction_text_keeps_phone_and_name(self):
        await self.reviewed()
        await self.click("✏️ Изменить данные")
        values = self.workflow.values(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"])
        await self.send(format_customer_edit(dict(values, birth_date=date(1980, 3, 13))), user=ADMIN_ID)
        await self.send("/done", user=ADMIN_ID)
        self.assertIn("13 марта 1980г", self.messages[-1].text)
        self.assertIn(VALUES["name"], self.messages[-1].text)
        self.assertIn(VALUES["phone"], self.messages[-1].text)
        self.parser.assert_called_once()

    async def test_stale_ready_does_not_repeat_ai_and_text_is_owner_bound(self):
        await self.press("cu:new", user=ADMIN_ID)
        await self.send(TEXT, user=ADMIN_ID)
        ready = self.button("Готово")
        await self.press(ready, user=1)
        self.parser.assert_not_called()
        await self.press(ready, user=ADMIN_ID)
        await self.press(ready, user=ADMIN_ID)
        self.parser.assert_called_once()

    async def test_restart_retains_input_and_continue_uses_same_text(self):
        await self.press("cu:new", user=ADMIN_ID)
        await self.send(TEXT, user=ADMIN_ID)
        self.drafts = CRMDrafts(self.drafts.path)
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator, product_editor=self.editor, media_addition=self.media)
        self.workflow = CustomerWorkflow(self.service, self.admin, parser=self.parser)
        self.dp["admin_workflows"], self.dp["customer_workflow"] = self.admin, self.workflow
        from handlers.admin_middleware import AdminWorkflowMiddleware
        for observer in (self.dp.message, self.dp.callback_query):
            observer.outer_middleware._middlewares[-1] = AdminWorkflowMiddleware(self.admin)
        await self.send("/admin", user=ADMIN_ID)
        await self.click("Продолжить")
        await self.click("Готово")
        self.parser.assert_called_once_with(TEXT, today=NOW.date())

    async def test_old_step_draft_can_be_parsed_with_done_without_reentering_text(self):
        draft = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_customer", {
            "actor_name": "Сотрудник", "customer_id": None, "original": None,
            "values": {"name": TEXT}, "changes": {}, "field": "birth_date", "wizard": True,
            "status_target": None, "review_revision": self.repo.read().revision}, stage="field")
        await self.send("/done", user=ADMIN_ID)
        actual = self.drafts.get(ADMIN_ID, ADMIN_ID, draft["token"])
        self.assertEqual(actual["stage"], "review")
        self.assertEqual(actual["payload"]["values"]["name"], VALUES["name"])
        self.assertIn("✅ Создать клиента", [button.text for button in self.buttons()])


if __name__ == "__main__":
    unittest.main()
