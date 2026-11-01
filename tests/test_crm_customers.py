"""Клиенты CRM: бизнес-правила, дисковые сценарии и настоящий Telegram Dispatcher."""
import copy
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from config import ADMIN_ID
from handlers import customers, admin_mode, catalog_check, diagnostics
from handlers.admin_middleware import AdminWorkflowMiddleware
from keyboards.admin_menu import CUSTOMERS, EXIT_ADMIN
from services.admin_workflows import AdminWorkflows
from services.crm.customer_fields import (CustomerError, FIELDS, birth_date, normalize_field,
    normalize_phone, normalize_phones, search_customers)
from services.crm.customer_status import (BLACKLIST, HEAVY, NEW, OVERDUE, RELIABLE, automatic_status,
                                          status_after_unblacklist)
from services.crm.customer_workflow import CustomerWorkflow
from services.crm.customer_parser import ParsedCustomer
from services.crm.customer_edit import format_customer_edit
from services.crm.customers import CustomerService
from services.crm.drafts import CRMDrafts, DraftError
from services.crm.fake import FakeCRMRepository
from services.crm.repository import AuditEntry, Mutation, Operation, Snapshot
from services.crm.schema import ConflictError, SchemaError
import test_product_features as product_features

NOW = datetime(2026, 10, 28, 10, 20, 30, tzinfo=timezone.utc)
VALUES = {"name": "Иванов Иван Иванович", "phone": "+79281234567", "birth_date": date(1980, 3, 12)}


def create(service, token="customer_operation_01", **values):
    operation, identifier = service.prepare(values=dict(VALUES, **values), original=None, identifier=None,
        token=token, actor_id=100, actor_name="Менеджер", revision=service.snapshot().revision)
    service.repository.commit(operation)
    return identifier


class CustomerFieldsTests(unittest.TestCase):
    def test_phone_variants_are_canonical_and_invalid_phones_rejected(self):
        for value in ("8 928 123-45-67", "+7 (928) 123 45 67", "79281234567", "9281234567"):
            self.assertEqual(normalize_phone(value), "+79281234567")
        for value in ("", "+19281234567", "++79281234567", "792812345", "слово", "79281234567 доб 12"):
            with self.subTest(value=value), self.assertRaises(CustomerError):
                normalize_phone(value)

    def test_extra_phones_deduplicate_preserve_order_and_use_newlines(self):
        self.assertEqual(normalize_phones("8 928 123-45-67; +79181111111\n79281234567"), "+79281234567\n+79181111111")
        self.assertEqual(normalize_phones(""), "")

    def test_dates_are_dates_and_name_case_is_not_guessed(self):
        for value in ("12.03.1980", "1980-03-12", "12 марта 1980г", "12/3/1980"):
            self.assertEqual(birth_date(value), date(1980, 3, 12))
        for value in ("31.02.1980", "01.01.2999", "12.03.80"):
            with self.assertRaises(CustomerError):
                birth_date(value)
        self.assertEqual(normalize_field("name", "  де  ла Круз\nИван "), "де ла Круз Иван")
        self.assertEqual(normalize_field("passport_series", "00 12"), "0012")
        self.assertEqual(normalize_field("passport_number", "000345"), "000345")

    def test_search_id_name_birth_and_main_phone_preferred_over_extra(self):
        a = dict(VALUES, customer_id="CUST-A", extra_phones="+79181111111")
        b = dict(VALUES, customer_id="CUST-B", phone="+79181111111", name="Иванов Иван", extra_phones="+79281234567")
        c = dict(b, customer_id="CUST-C", phone="+79881111111", birth_date=date(1990, 3, 12))
        records = [c, a, b]
        self.assertEqual(search_customers(records, "cust-a"), [a])
        self.assertEqual(search_customers(records, "89281234567"), [a, b, c])
        self.assertEqual(search_customers(records, "Иванов 12.03.1980"), [b, a])
        self.assertEqual(len(search_customers(records, "Иванов")), 3)
        self.assertEqual(search_customers(records, "Несуществующий"), [])

    def test_calendar_status_boundaries_and_cure(self):
        due = date(2026, 1, 10)
        for today, expected in ((date(2026, 3, 9), RELIABLE), (date(2026, 3, 10), OVERDUE),
                                (date(2026, 7, 10), OVERDUE), (date(2026, 7, 11), HEAVY)):
            self.assertEqual(automatic_status([due], reliable_history=True, today=today), expected)
        self.assertEqual(automatic_status([], reliable_history=True, today=date(2026, 10, 28)), RELIABLE)
        self.assertEqual(automatic_status([], reliable_history=False, today=date(2026, 10, 28)), NEW)
        self.assertEqual(automatic_status([date(2026, 8, 31)], reliable_history=False, today=date(2026, 10, 31)), OVERDUE)
        self.assertEqual(automatic_status([], True, today=date(2026, 10, 28), current_status=BLACKLIST), BLACKLIST)


class CustomerServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = FakeCRMRepository(Path(self.directory.name) / "journal.db")
        self.service = CustomerService(self.repo, clock=lambda: NOW)

    def test_create_preserves_dates_zeros_audit_identity_and_is_idempotent(self):
        identifier = create(self.service, passport_series="0012", passport_number="000345")
        snapshot = self.repo.read()
        customer = snapshot.records["customers"][identifier]
        self.assertEqual(customer["birth_date"], VALUES["birth_date"])
        self.assertEqual(customer["passport_number"], "000345")
        self.assertEqual(customer["status"], NEW)
        history = list(snapshot.records["history"].values())
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["actor_id"], 100)
        self.assertEqual(history[0]["at"], NOW)
        self.assertNotIn("000345", str(history))
        self.repo.retry("customer_operation_01")
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    def test_unique_main_phone_but_shared_extra_phones_allowed(self):
        a = create(self.service, extra_phones="+79181111111")
        with self.assertRaises(CustomerError):
            create(self.service, "customer_operation_02", phone="8 (928) 1234567")
        b = create(self.service, "customer_operation_03", phone="+79881111111", extra_phones="+79181111111")
        self.assertEqual({c["customer_id"] for c in self.service.search("89181111111")}, {a, b})

    def test_guarantor_must_exist_and_cannot_be_self(self):
        a = create(self.service)
        b = create(self.service, "customer_operation_02", phone="+79881111111", guarantor_id=a)
        snapshot = self.repo.read()
        original = snapshot.records["customers"][b]
        for guarantor in (b, "CUST-missing"):
            with self.assertRaises(CustomerError):
                self.service.prepare(values=dict(original, guarantor_id=guarantor), original=original, identifier=b,
                    token="edit_customer_0123456", actor_id=100, actor_name="Имя", revision=snapshot.revision)
        self.assertEqual(self.service.card(b)["guarantor"]["customer_id"], a)

    def test_edit_passport_redacts_audit_and_preserves_blacklist(self):
        identifier = create(self.service)
        for target, changes in (("blacklist", {}), (None, {"passport_number": "001234"})):
            snapshot = self.repo.read()
            original = snapshot.records["customers"][identifier]
            operation, _ = self.service.prepare(values=dict(original, **changes), original=original, identifier=identifier,
                token="edit_" + (target or "passport") + "_0123456789", actor_id=100, actor_name="Менеджер",
                revision=snapshot.revision, status_target=target)
            if changes:
                self.assertNotIn("001234", str(operation.payload()["audit"]))
            self.repo.commit(operation)
        card = self.service.card(identifier)
        self.assertEqual(card["customer"]["status"], BLACKLIST)
        event = next(e for e in card["history"] if e["field"] == "Номер паспорта")
        self.assertEqual(event["new_value"], "изменено")

    def test_manual_unblacklist_recalculates_from_all_obligations_and_ignores_cancelled(self):
        snapshot = Snapshot({"orders": {"A": {"customer_id": "C", "status": "Выполнен", "total": 100, "net_paid": 100},
                                       "B": {"customer_id": "C", "status": "Новый", "total": 100, "net_paid": 0},
                                       "X": {"customer_id": "C", "status": "Отменён", "total": 100, "net_paid": 0}},
                             "schedule": {"S": {"order_id": "B", "balance": 100, "due_date": date(2026, 3, 1), "status": "Просрочен"},
                                          "X": {"order_id": "X", "balance": 100, "due_date": date(2020, 1, 1), "status": "Просрочен"}},
                             "history": {}})
        self.assertEqual(status_after_unblacklist(snapshot, "C", today=date(2026, 10, 28)), HEAVY)
        snapshot.records["schedule"]["S"]["balance"] = 0
        self.assertEqual(status_after_unblacklist(snapshot, "C", today=date(2026, 10, 28)), RELIABLE)

    def test_concurrent_profile_change_rejected(self):
        identifier = create(self.service)
        snapshot = self.repo.read()
        original = snapshot.records["customers"][identifier]
        op, _ = self.service.prepare(values=dict(original, comment="Первый"), original=original, identifier=identifier,
            token="edit_customer_first_01", actor_id=100, actor_name="А", revision=snapshot.revision)
        self.repo.commit(op)
        with self.assertRaises(ConflictError):
            self.service.prepare(values=dict(original, name="Второй"), original=original, identifier=identifier,
                token="edit_customer_second_01", actor_id=200, actor_name="Б", revision=snapshot.revision)


class CustomerWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.repo = FakeCRMRepository(self.path / "journal.db")
        self.customers = CustomerService(self.repo, clock=lambda: NOW)
        self.store = CRMDrafts(self.path / "drafts.db")
        self.admin = AdminWorkflows(self.store)
        self.parser = Mock(return_value=ParsedCustomer(dict(VALUES)))
        self.workflow = CustomerWorkflow(self.customers, self.admin, parser=self.parser)
        self.store.set_mode(100, 100, "admin")

    async def reviewed(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = self.workflow.collect_text(draft, 1, "Иванов Иван Иванович 12.03.1980 89281234567")
        return await self.workflow.prepare_text(draft)

    async def test_full_text_has_no_writes_before_confirmation_and_replay_is_safe(self):
        draft = await self.reviewed()
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(self.repo.read().records["customers"], {})
        complete = await self.workflow.commit(draft)
        self.assertEqual(complete["stage"], "complete")
        replay = self.workflow.current(100, 100, draft["token"], draft["revision"], replay=True)
        await self.workflow.commit(replay)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)
        self.assertEqual(len(self.repo.read().records["history"]), 1)

    async def test_draft_restart_keeps_stage_typed_date_and_owner(self):
        draft = await self.reviewed()
        restarted = CustomerWorkflow(self.customers, AdminWorkflows(CRMDrafts(self.path / "drafts.db")), parser=self.parser)
        actual = restarted.current(100, 100, draft["token"], draft["revision"])
        self.assertEqual(actual, draft)
        self.assertEqual(actual["payload"]["values"]["birth_date"], date(1980, 3, 12))
        with self.assertRaises(DraftError):
            restarted.current(200, 200, draft["token"], draft["revision"])

    async def test_mandatory_skip_and_stale_revision_rejected(self):
        draft = await self.workflow.start(100, 100, "Менеджер")
        draft = await self.workflow.choose_field(draft, "name")
        with self.assertRaises(CustomerError):
            await self.workflow.input(draft, "", skip=True)
        changed = await self.workflow.input(draft, "Иванов Иван")
        with self.assertRaises(DraftError):
            self.workflow.current(100, 100, draft["token"], draft["revision"])
        self.assertEqual(changed["stage"], "text_review")
        self.assertIn("Основной телефон", changed["payload"]["validation_error"])

    async def test_guarantor_ambiguous_results_require_manual_selection(self):
        a = create(self.customers, extra_phones="+79181111111")
        b = create(self.customers, "customer_operation_02", phone="+79881111111", extra_phones="+79181111111")
        draft = await self.workflow.start(100, 100, "Менеджер", identifier=a)
        draft = await self.workflow.choose_field(draft, "guarantor_id")
        with self.assertRaises(CustomerError):
            await self.workflow.input(draft, a)
        draft = await self.workflow.input(draft, "89181111111")
        self.assertEqual(draft["stage"], "guarantor_results")
        self.assertEqual(draft["payload"]["candidates"], [b])
        draft = await self.workflow.guarantor(draft, 0)
        self.assertEqual(draft["stage"], "review")
        self.assertEqual(draft["payload"]["changes"]["guarantor_id"], b)

    async def test_lost_response_can_resume_after_restart_without_duplicate(self):
        draft = await self.reviewed()
        self.repo.transport.lose_response = True
        with self.assertRaises(TimeoutError):
            await self.workflow.commit(draft)
        saving = self.store.active(100, 100)
        self.assertEqual(saving["stage"], "saving")
        with self.assertRaises(DraftError):
            self.store.cancel(100, 100, saving["token"], saving["revision"])
        repo = FakeCRMRepository(self.path / "journal.db", self.repo.transport)
        restarted = CustomerWorkflow(CustomerService(repo, clock=lambda: NOW), AdminWorkflows(CRMDrafts(self.path / "drafts.db")))
        await restarted.commit(restarted.current(100, 100, saving["token"], saving["revision"]))
        self.assertEqual(len(repo.read().records["customers"]), 1)
        self.assertEqual(len(repo.read().records["history"]), 1)

    async def test_other_admin_change_refresh_rebases_only_explicit_changes(self):
        identifier = create(self.customers)
        a = await self.workflow.start(100, 100, "А", identifier=identifier)
        a = await self.workflow.choose_field(a, "comment")
        a = await self.workflow.input(a, "Заметка А")
        self.store.set_mode(200, 200, "admin")
        b = await self.workflow.start(200, 200, "Б", identifier=identifier)
        b = await self.workflow.choose_field(b, "name")
        b = await self.workflow.input(b, "Новое ФИО")
        await self.workflow.commit(b)
        with self.assertRaises(ConflictError):
            await self.workflow.commit(a)
        a = await self.workflow.review(a, refresh=True)
        self.assertEqual(self.workflow.values(a["payload"])["name"], "Новое ФИО")
        await self.workflow.commit(a)
        actual = self.customers.card(identifier)["customer"]
        self.assertEqual((actual["name"], actual["comment"]), ("Новое ФИО", "Заметка А"))

    async def test_failure_before_dispatch_allows_review_and_safe_new_confirmation(self):
        draft = await self.reviewed()
        with patch.object(self.repo, "commit", side_effect=SchemaError("Недоступно")):
            with self.assertRaises(SchemaError):
                await self.workflow.commit(draft)
        current = self.store.active(100, 100)
        self.assertEqual(current["stage"], "review")
        await self.workflow.commit(current)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_duplicate_phone_keeps_field_and_existing_customer_unchanged(self):
        identifier = create(self.customers)
        self.parser.return_value = ParsedCustomer(dict(VALUES, name="Другой клиент"))
        draft = await self.reviewed()
        self.assertEqual(draft["stage"], "text_review")
        self.assertIn("существует", draft["payload"]["validation_error"])
        self.assertEqual(self.customers.card(identifier)["customer"]["name"], VALUES["name"])
        draft = self.workflow.edit_text(draft)
        form = format_customer_edit(dict(self.workflow.values(draft["payload"]), phone="+79881111111"))
        draft = self.workflow.collect_edit(draft, 2, form)
        draft = await self.workflow.apply_edit(draft)
        await self.workflow.commit(draft)
        self.assertEqual(len(self.repo.read().records["customers"]), 2)

    async def test_sheet_failure_before_response_retains_frozen_operation_until_reconciled(self):
        draft = await self.reviewed()
        self.repo.transport.fail_before_write = True
        with self.assertRaises(Exception):
            await self.workflow.commit(draft)
        saving = self.store.active(100, 100)
        token = saving["payload"]["operation"]["token"]
        self.assertEqual(saving["stage"], "saving")
        self.assertEqual(self.repo.read().records["customers"], {})
        with self.assertRaises(DraftError):
            await self.workflow.fields(saving)
        self.repo.transport.fail_before_write = False
        from datetime import timedelta
        sent_at = datetime.fromisoformat(self.repo.operation_state(token)["dispatched_at"])
        self.repo.clock = lambda: sent_at + timedelta(seconds=241)
        await self.workflow.commit(saving)
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    async def test_racing_create_requires_refresh_and_reuses_reserved_identifier(self):
        draft = await self.reviewed()
        create(self.customers, phone="+79881111111")
        with self.assertRaises(ConflictError):
            await self.workflow.commit(draft)
        review = self.store.active(100, 100)
        self.assertEqual(review["stage"], "review")
        identifier = review["payload"]["customer_id"]
        refreshed = await self.workflow.review(review, refresh=True)
        complete = await self.workflow.commit(refreshed)
        self.assertEqual(complete["payload"]["customer_id"], identifier)
        self.assertEqual(len(self.repo.read().records["customers"]), 2)

    async def test_view_tokens_bind_owner_session_and_expire(self):
        self.store.clock = lambda: 100
        token = self.store.view(100, 100, "card", {"customer_id": "C"}, input_mode=True, lifetime=10)
        self.assertEqual(self.store.input(100, 100)["payload"]["customer_id"], "C")
        with self.assertRaises(DraftError):
            self.store.get_view(200, 200, token)
        self.store.clock = lambda: 111
        self.assertIsNone(self.store.input(100, 100))
        token = self.store.view(100, 100, "card")
        self.store.set_mode(100, 100, "client")
        self.store.set_mode(100, 100, "admin")
        with self.assertRaises(DraftError):
            self.store.get_view(100, 100, token)


class CustomerRoutingTests(unittest.IsolatedAsyncioTestCase):
    # Используем сетевой fake и helpers проекта, не наследуя чужие тесты.
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    transport = product_features.ProductFeaturesRoutingTests.transport

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.drafts = CRMDrafts(Path(self.temp) / "crm_drafts.db")
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator, product_editor=self.editor, media_addition=self.media)
        self.repo = FakeCRMRepository(Path(self.temp) / "crm_journal.db")
        self.service = CustomerService(self.repo, clock=lambda: NOW)
        self.parser = Mock(return_value=ParsedCustomer(dict(VALUES)))
        self.workflow = CustomerWorkflow(self.service, self.admin, parser=self.parser)
        self.dp["admin_workflows"] = self.admin
        self.dp["customer_workflow"] = self.workflow
        self.dp.message.outer_middleware(AdminWorkflowMiddleware(self.admin))
        self.dp.callback_query.outer_middleware(AdminWorkflowMiddleware(self.admin))
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        self.routers = (customers.router, admin_mode.router, *self.routers)
        self.dp.include_routers(*self.routers)
        await self.send("/admin", user=ADMIN_ID)

    async def asyncTearDown(self):
        await product_features.ProductFeaturesRoutingTests.asyncTearDown(self)

    def button(self, label):
        for message in reversed(self.messages):
            if message.reply_markup:
                for row in message.reply_markup.inline_keyboard:
                    for button in row:
                        if button.text == label:
                            return button.callback_data
        self.fail("Missing button: " + label)

    async def click(self, label):
        await self.press(self.button(label), user=ADMIN_ID)

    async def prepare_customer(self):
        await self.send(CUSTOMERS, user=ADMIN_ID)
        await self.click("➕ Новый клиент")
        await self.send("Иванов Иван Иванович 12.03.1980 89281234567", user=ADMIN_ID)
        await self.click("Готово")

    async def test_create_review_edit_confirm_duplicate_and_search(self):
        await self.prepare_customer()
        self.assertEqual(self.repo.read().records["customers"], {})
        await self.click("✏️ Изменить данные")
        values = self.workflow.values(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"])
        await self.send(format_customer_edit(dict(values, registration_address="г. Москва, ул. Примерная, 1")), user=ADMIN_ID)
        await self.click("Применить изменения")
        save = self.button("✅ Создать клиента")
        await self.press(save, user=ADMIN_ID)
        await self.press(save, user=ADMIN_ID)
        records = self.repo.read().records["customers"]
        self.assertEqual(len(records), 1)
        self.assertEqual(next(iter(records.values()))["registration_address"], "г. Москва, ул. Примерная, 1")
        await self.press("cu:find", user=ADMIN_ID)
        await self.send("Иванов 12.03.1980", user=ADMIN_ID)
        self.assertIn("Найдено клиентов: 1", self.messages[-1].text)
        self.assertIn("1] Иванов Иван Иванович 12.03.1980\n+79281234567\n"
                      "Прописка: г. Москва, ул. Примерная, 1\nФактический адрес: пусто", self.messages[-1].text)
        self.assertNotIn(next(iter(records)), self.messages[-1].text)
        await self.press(self.messages[-1].reply_markup.inline_keyboard[0][0].callback_data, user=ADMIN_ID)
        self.assertIn("Иванов Иван Иванович", self.messages[-1].text)

    async def test_draft_guard_resume_exit_and_photo_not_consumed(self):
        await self.press("cu:new", user=ADMIN_ID)
        await self.send(photo=[{"file_id": "passport", "file_unique_id": "passport", "width": 100, "height": 100}], user=ADMIN_ID)
        self.assertIn("Введите данные текстом", self.messages[-1].text)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.click("Продолжить")
        self.assertIn("ФИО", self.messages[-1].text)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"]["values"], {})
        await self.send("/add_product", user=ADMIN_ID)
        self.assertIn("незавершённая операция", self.messages[-1].text)
        self.assertIsNone(self.creator.store.get(ADMIN_ID))

    async def test_non_admin_group_foreign_owner_and_stale_callback(self):
        await self.press("cu:new", user=1)
        self.assertIsNone(self.drafts.active(1, 1))
        await self.press("cu:new", user=ADMIN_ID, chat_type="group")
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        await self.press("cu:new", user=ADMIN_ID)
        stale = self.button("❌ Отмена")
        await self.send("Иванов Иван", user=ADMIN_ID)
        before = copy.deepcopy(self.drafts.active(ADMIN_ID, ADMIN_ID))
        await self.press(stale, user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), before)
        await self.press(self.button("Готово"), user=ADMIN_ID, chat_id=ADMIN_ID + 1)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), before)

    async def test_blacklist_confirm_remove_and_history_masks_passport(self):
        identifier = create(self.service, passport_number="000345")
        await customers.show_card(self.messages[-1], ADMIN_ID, self.workflow, identifier)
        await self.click("🔄 Статус")
        await self.click("🔴 В чёрный список")
        self.assertEqual(self.service.card(identifier)["customer"]["status"], NEW)
        await self.click("✅ Сохранить изменения")
        self.assertEqual(self.service.card(identifier)["customer"]["status"], BLACKLIST)
        await self.click("🔄 Статус")
        await self.click("Снять чёрный список")
        await self.click("✅ Сохранить изменения")
        self.assertEqual(self.service.card(identifier)["customer"]["status"], NEW)
        await self.click("✏️ Изменить")
        values = self.workflow.values(self.drafts.active(ADMIN_ID, ADMIN_ID)["payload"])
        await self.send(format_customer_edit(dict(values, passport_number="001234")), user=ADMIN_ID)
        await self.click("Применить изменения")
        await self.click("✅ Сохранить изменения")
        await self.click("🕓 История")
        self.assertNotIn("001234", self.messages[-1].text)
        self.assertNotIn("000345", self.messages[-1].text)
        self.assertIn("Номер паспорта: изменено", self.messages[-1].text)

    async def test_search_does_not_intercept_return_to_admin_menu(self):
        await self.press("cu:find", user=ADMIN_ID)
        await self.press("am:home", user=ADMIN_ID)
        self.assertIsNone(self.drafts.input(ADMIN_ID, ADMIN_ID))
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))

    async def test_shared_extra_phone_shows_all_candidates_without_merging(self):
        a = create(self.service, extra_phones="+79181111111")
        b = create(self.service, "customer_operation_02", name="Петров Пётр", phone="+79881111111",
                   extra_phones="+79181111111", birth_date=None)
        await self.press("cu:find", user=ADMIN_ID)
        await self.send("89181111111", user=ADMIN_ID)
        self.assertIn("Найдено клиентов: 2", self.messages[-1].text)
        self.assertNotIn(a, self.messages[-1].text)
        self.assertNotIn(b, self.messages[-1].text)
        self.assertIn("1] Иванов Иван Иванович 12.03.1980\n+79281234567", self.messages[-1].text)
        self.assertIn("2] Петров Пётр пусто\n+79881111111\nПрописка: пусто\nФактический адрес: пусто", self.messages[-1].text)
        self.assertEqual(len(self.repo.read().records["customers"]), 2)
        await self.press(self.messages[-1].reply_markup.inline_keyboard[1][0].callback_data, user=ADMIN_ID)
        self.assertIn(b, self.messages[-1].text)

    async def test_readonly_card_is_owner_and_session_bound_and_rights_rechecked(self):
        identifier = create(self.service)
        await customers.show_card(self.messages[-1], ADMIN_ID, self.workflow, identifier)
        edit = self.button("✏️ Изменить")
        with patch("handlers.admin_middleware.is_admin", return_value=False):
            await self.press(edit, user=ADMIN_ID)
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.send("/admin", user=ADMIN_ID)
        await self.press(edit, user=ADMIN_ID)
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        self.assertIn("устарела", self.messages[-1].text)

    async def test_router_restart_resumes_saved_customer_draft(self):
        await self.press("cu:new", user=ADMIN_ID)
        await self.send("Иванов Иван", user=ADMIN_ID)
        self.drafts = CRMDrafts(self.drafts.path)
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator, product_editor=self.editor, media_addition=self.media)
        self.workflow = CustomerWorkflow(self.service, self.admin, parser=self.parser)
        self.dp["admin_workflows"] = self.admin
        self.dp["customer_workflow"] = self.workflow
        for observer in (self.dp.message, self.dp.callback_query):
            observer.outer_middleware._middlewares[-1] = AdminWorkflowMiddleware(self.admin)
        await self.send("/admin", user=ADMIN_ID)
        await self.click("Продолжить")
        self.assertIn("Сообщений принято: 1", self.messages[-1].text)
        await self.send("12.03.1980 89281234567", user=ADMIN_ID)
        await self.click("Готово")
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID)["stage"], "review")


if __name__ == "__main__":
    unittest.main()
