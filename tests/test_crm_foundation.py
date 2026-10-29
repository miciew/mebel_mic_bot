"""CRM v1: схема, отображение типов, атомарные записи и восстановление без сети."""
import copy
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.init_crm_sheets import initialize, main as init_main
from scripts.crm_storage_smoke import run_storage_smoke, main as smoke_main
from services.crm.fake import FakeCRMRepository, FakeSheetsTransport
from services.crm.journal import OperationJournal
from services.crm.mapping import EPOCH, decode, encode
from services.crm.migrations import plan_initialization
from services.crm.repository import AuditEntry, Mutation, Operation, check_integrity
from services.crm.schema import (BY_KEY, TABLES, VERSION_KEY, ConflictError, CRMError,
                                 IntegrityError, SchemaError, PendingOperationError, validate_structure)
from services.crm.sheets import GoogleSheetsTransport

TOKEN = "operation_0123456789"
NOW = datetime(2026, 10, 28, 10, 20, 30, tzinfo=timezone.utc)


def audit(object_id="CUST-1", action="Создание клиента", **kwargs):
    return AuditEntry(NOW, 100, "Менеджер", "Клиент", object_id, action, **kwargs)


def customer(identifier="CUST-1", token=TOKEN, **changes):
    return Operation(token, (Mutation("customers", identifier, {
        "name": "Иванов Иван", "phone": "+79281234567", "birth_date": date(1980, 3, 12),
        "passport_series": "0012", "passport_number": "000345", "status": "⚪ Новый", **changes}),),
        (audit(identifier),))


class FoundationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "operations.db"
        self.repo = FakeCRMRepository(self.path)
        self.transport = self.repo.transport

    def test_schema_contains_exact_six_sheets_and_expected_column_counts(self):
        self.assertEqual([t.title for t in TABLES], ["Клиенты", "Заказы", "Позиции заказа", "График платежей", "Платежи", "История"])
        self.assertEqual([len(t.columns) for t in TABLES], [16, 25, 13, 8, 10, 11])
        validate_structure(self.transport.structure(), self.transport.rows)
        self.assertTrue(self.repo.check())

    def test_init_dry_run_has_no_writes(self):
        fresh = FakeSheetsTransport()
        plan = initialize(fresh)
        self.assertTrue(plan.requests)
        self.assertEqual(fresh.writes, [])
        self.assertEqual(fresh.document["sheets"], [])

    def test_init_twice_preserves_all_rows_and_does_not_duplicate_structure(self):
        self.repo.commit(customer())
        rows = copy.deepcopy(self.transport.rows)
        before = self.transport.structure()
        initialize(self.transport, apply=True)
        self.assertEqual(rows, self.transport.rows)
        self.assertEqual(len(self.transport.document["sheets"]), 6)
        self.assertEqual(len(self.transport.document["developerMetadata"]), 1)
        self.assertEqual([len(s["protectedRanges"]) for s in before["sheets"]],
                         [len(s["protectedRanges"]) for s in self.transport.document["sheets"]])
        last = self.transport.writes[-1]
        self.assertFalse(any("updateCells" in r or "addSheet" in r or "createDeveloperMetadata" in r for r in last))

    def test_missing_column_appended_after_unknown_data_without_reordering(self):
        rows = self.transport.rows["Клиенты"]
        rows[0].remove("Комментарий")
        rows[0].append("Служебная заметка")
        rows.append(["CUST-old", "Существующий клиент"] + [""] * 13 + ["Не трогать"])
        original = copy.deepcopy(rows)
        initialize(self.transport, apply=True)
        self.assertEqual(rows[:1], original[:1])  # old reference is never mutated by fake batch
        actual = self.transport.rows["Клиенты"]
        self.assertEqual(actual[0][:-1], original[0])
        self.assertEqual(actual[0][-1], "Комментарий")
        self.assertEqual(actual[1], original[1])

    def test_duplicate_headers_or_missing_id_with_data_refuse_init(self):
        self.transport.rows["Клиенты"][0].append("ФИО")
        with self.assertRaises(SchemaError):
            initialize(self.transport, apply=True)
        self.transport.rows["Клиенты"][0].pop()
        self.transport.rows["Клиенты"][0][0] = ""
        self.transport.rows["Клиенты"].append(["unknown"])
        with self.assertRaises(SchemaError):
            initialize(self.transport, apply=True)

    def test_version_zero_marker_updated_and_newer_or_duplicate_marker_rejected(self):
        marker = self.transport.document["developerMetadata"][0]
        marker["metadataValue"] = "0"
        initialize(self.transport, apply=True)
        self.assertEqual(len(self.transport.document["developerMetadata"]), 1)
        self.assertEqual(self.transport.document["developerMetadata"][0]["metadataValue"], "1")
        self.transport.document["developerMetadata"][0]["metadataValue"] = "2"
        with self.assertRaises(SchemaError):
            initialize(self.transport, apply=True)
        self.transport.document["developerMetadata"].append(copy.deepcopy(marker))
        self.assertFalse(self.repo.check())

    def test_formats_dropdowns_protections_are_real_restrictions(self):
        requests = self.transport.writes[0]
        protections = [r["addProtectedRange"]["protectedRange"] for r in requests if "addProtectedRange" in r]
        self.assertTrue(protections)
        self.assertTrue(all(p["warningOnly"] is False for p in protections))
        self.assertTrue(all(p["editors"]["users"] == [self.transport.writer_email] for p in protections))
        formats = [r["repeatCell"]["cell"]["userEnteredFormat"] for r in requests if "repeatCell" in r]
        self.assertTrue(any(f.get("numberFormat", {}).get("type") == "DATE" for f in formats))
        self.assertTrue(any("setDataValidation" in r for r in requests))
        self.assertFalse(any("updateSpreadsheetProperties" in r for r in requests))

    def test_version_location_accepts_google_output_field_but_rejects_other_scopes(self):
        marker = self.transport.document["developerMetadata"][0]
        self.assertEqual(marker["location"], {"spreadsheet": True, "locationType": "SPREADSHEET"})
        self.assertTrue(self.repo.check())
        for location in ({"spreadsheet": True, "locationType": "SHEET"},
                         {"spreadsheet": True, "sheetId": 0},
                         {"spreadsheet": True, "dimensionRange": {}},
                         {"sheetId": 0, "locationType": "SHEET"}):
            with self.subTest(location=location):
                marker["location"] = location
                self.assertFalse(self.repo.check())

    def test_header_mapping_survives_reordered_and_extra_columns(self):
        rows = self.transport.rows["Клиенты"]
        rows[0] = list(reversed(rows[0])) + ["Не CRM"]
        self.repo.commit(customer())
        saved = self.repo.read().records["customers"]["CUST-1"]
        self.assertEqual(saved["phone"], "+79281234567")
        self.assertEqual(saved["birth_date"], date(1980, 3, 12))
        self.assertEqual(self.transport.rows["Клиенты"][1][rows[0].index("Серия паспорта")], "0012")

    def test_date_and_timestamp_are_numeric_and_text_is_never_formula(self):
        operation = customer(name="=НЕ ФОРМУЛА", created_at=NOW)
        self.repo.commit(operation)
        values = self.transport.rows["Клиенты"]
        self.assertEqual(values[1][values[0].index("Дата рождения")], (date(1980, 3, 12) - EPOCH).days)
        self.assertIsInstance(values[1][values[0].index("Дата создания")], float)
        self.assertEqual(self.repo.read().records["customers"]["CUST-1"]["created_at"], NOW)
        cells = [r["updateCells"]["rows"][0]["values"][0] for r in self.transport.writes[-1] if "updateCells" in r]
        self.assertTrue(any(c.get("userEnteredValue") == {"stringValue": "=НЕ ФОРМУЛА"} for c in cells))
        self.assertTrue(any(c.get("userEnteredFormat", {}).get("numberFormat", {}).get("type") == "DATE" for c in cells))
        self.assertFalse(any("formulaValue" in c.get("userEnteredValue", {}) for c in cells))

    def test_invalid_types_and_money_fractions_rejected(self):
        for column, value in ((BY_KEY["customers"].by_key["passport_number"], 123),
                              (BY_KEY["orders"].by_key["total"], 1.5),
                              (BY_KEY["orders"].by_key["total"], True),
                              (BY_KEY["customers"].by_key["birth_date"], "12.03.1980"),
                              (BY_KEY["customers"].by_key["created_at"], datetime(2026, 1, 1))):
            with self.subTest(value=value), self.assertRaises(IntegrityError):
                encode(column, value)
        with self.assertRaises(IntegrityError):
            decode(BY_KEY["schedule"].by_key["due_date"], 40000.5)

    def test_duplicate_and_empty_id_and_text_financial_date_block_reads(self):
        self.repo.commit(customer())
        values = self.transport.rows["Клиенты"]
        values.append(copy.deepcopy(values[1]))
        self.assertFalse(self.repo.check())
        values.pop()
        values[1][0] = ""
        self.assertFalse(self.repo.check())
        values[1][0] = "CUST-1"
        values[1][values[0].index("Дата рождения")] = "12 марта 1980г"
        self.assertFalse(self.repo.check())

    def test_double_confirmation_only_one_batch_and_one_customer(self):
        operation = customer()
        result = self.repo.commit(operation)
        writes = len(self.transport.writes)
        self.assertEqual(result, self.repo.commit(operation))
        self.assertEqual(writes, len(self.transport.writes))
        self.assertEqual(len(self.repo.read().records["customers"]), 1)

    def test_lost_response_restart_and_retry_do_not_duplicate_rows(self):
        self.transport.lose_response = True
        with self.assertRaises(TimeoutError):
            self.repo.commit(customer())
        writes = len(self.transport.writes)
        restarted = FakeCRMRepository(self.path, self.transport)
        self.assertEqual(restarted.retry(TOKEN), {"identifiers": ["CUST-1"]})
        self.assertEqual(len(self.transport.writes), writes)
        self.assertEqual(len(restarted.read().records["history"]), 1)

    def test_failure_before_write_keeps_durable_payload_for_retry(self):
        self.repo.clock = lambda: NOW
        self.transport.fail_before_write = True
        with self.assertRaises(CRMError):
            self.repo.commit(customer())
        self.transport.fail_before_write = False
        restarted = FakeCRMRepository(self.path, self.transport)
        restarted.clock = lambda: NOW + timedelta(seconds=241)
        restarted.retry(TOKEN)
        self.assertEqual(len(restarted.read().records["customers"]), 1)

    def test_uncertain_inflight_write_blocks_other_operations_and_early_resend(self):
        deferred = []
        def dispatch(requests):
            deferred.extend(copy.deepcopy(requests))
            raise TimeoutError("Запрос ещё выполняется")
        self.repo.clock = lambda: NOW
        with patch.object(self.transport, "batch_update", side_effect=dispatch), self.assertRaises(TimeoutError):
            self.repo.commit(customer())
        restarted = FakeCRMRepository(self.path, self.transport)
        restarted.clock = lambda: NOW + timedelta(seconds=239)
        before = len(self.transport.writes)
        with self.assertRaises(PendingOperationError):
            restarted.retry(TOKEN)
        with self.assertRaises(PendingOperationError):
            restarted.commit(customer("CUST-2", token="second_operation_0123", phone="+79281111111"))
        self.assertEqual(len(self.transport.writes), before)
        # Исходный запрос позже завершился в Google. Немедленно сверяем receipt,
        # не отправляя второй POST и не ожидая искусственно до 240 секунд.
        self.transport.batch_update(deferred)
        restarted.retry(TOKEN)
        self.assertEqual(len(self.transport.writes), before + 1)
        restarted.commit(customer("CUST-2", token="second_operation_0123", phone="+79281111111"))
        self.assertEqual(len(restarted.read().records["customers"]), 2)

    def test_retry_after_uncertainty_interval_uses_identical_frozen_requests(self):
        self.repo.clock = lambda: NOW
        self.transport.fail_before_write = True
        with self.assertRaises(CRMError):
            self.repo.commit(customer())
        frozen = self.repo.journal.state(TOKEN)["requests"]
        self.transport.fail_before_write = False
        self.repo.clock = lambda: NOW + timedelta(seconds=241)
        self.repo.retry(TOKEN)
        self.assertEqual(self.repo.journal.state(TOKEN)["requests"], frozen)

    def test_old_confirm_does_not_revert_later_edit(self):
        self.repo.commit(customer())
        original = self.repo.read().records["customers"]["CUST-1"]
        self.repo.commit(Operation("new_edit_token_01234", (Mutation("customers", "CUST-1", {"name": "Новое имя"}, original),),
                                   (audit(action="Изменение клиента"),)))
        self.repo.retry(TOKEN)
        self.assertEqual(self.repo.read().records["customers"]["CUST-1"]["name"], "Новое имя")

    def test_token_reuse_with_different_payload_rejected(self):
        self.repo.commit(customer())
        with self.assertRaises(ConflictError):
            self.repo.commit(customer(name="Другой клиент"))

    def test_primary_phone_unique_but_extra_phones_can_repeat(self):
        self.repo.commit(customer(extra_phones="+79282222222"))
        with self.assertRaises(IntegrityError):
            self.repo.commit(customer("CUST-2", token="another_customer_0123"))
        self.repo.commit(customer("CUST-2", token="another_customer_4567", phone="+79281111111", extra_phones="+79282222222"))
        self.assertEqual(len(self.repo.read().records["customers"]), 2)

    def test_concurrent_confirmations_use_one_writer(self):
        def save(_):
            repo = FakeCRMRepository(self.path, self.transport)
            return repo.commit(customer())
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(save, range(3)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.repo.read().records["history"]), 1)

    def test_id_reservation_stable_after_restart_and_parallel_unique(self):
        identifier = self.repo.identifier("customers", TOKEN)
        other = FakeCRMRepository(self.path, self.transport)
        self.assertEqual(other.identifier("customers", TOKEN), identifier)
        with ThreadPoolExecutor(max_workers=4) as pool:
            identifiers = list(pool.map(lambda n: other.identifier("items", TOKEN, str(n)), range(20)))
        self.assertEqual(len(set(identifiers)), 20)
        self.assertTrue(all(i.startswith("ITEM-") for i in identifiers))

    def test_mutation_requires_original_snapshot_and_preserves_extra_cells(self):
        self.repo.commit(customer())
        original = self.repo.read().records["customers"]["CUST-1"]
        self.transport.rows["Клиенты"][0].append("Заметка")
        self.transport.rows["Клиенты"][1].append("Оставить")
        operation = Operation("edit_operation_012345", (Mutation("customers", "CUST-1", {"name": "Новое имя"}, original),),
                              (audit(action="Изменение клиента"),))
        self.repo.commit(operation)
        self.assertEqual(self.transport.rows["Клиенты"][1][-1], "Оставить")
        with self.assertRaises(ConflictError):
            self.repo.commit(Operation("edit_operation_987654", operation.mutations, operation.audit))

    def test_snapshot_revision_guards_unchanged_target_with_changed_dependencies(self):
        self.repo.commit(customer())
        snapshot = self.repo.read()
        # Пока сотрудник оформлял заказ, другой сотрудник изменил клиента.
        self.repo.commit(Operation("blacklist_customer_01", (Mutation("customers", "CUST-1", {
            "status": "🔴 В чёрном списке"}, snapshot.records["customers"]["CUST-1"]),),
            (audit(action="Изменение статуса"),), base_revision=snapshot.revision))
        operation = Operation("create_order_token_01", (Mutation("orders", "ORD-1", {"customer_id": "CUST-1"}),),
                              (audit(action="Создание заказа"),), base_revision=snapshot.revision)
        before = len(self.transport.writes)
        with self.assertRaises(ConflictError):
            self.repo.commit(operation)
        self.assertEqual(len(self.transport.writes), before)

    def test_schema_corruption_blocks_write_even_after_successful_start(self):
        self.assertTrue(self.repo.check())
        self.transport.rows["Заказы"][0].remove("Итого")
        writes = len(self.transport.writes)
        with self.assertRaises(SchemaError):
            self.repo.commit(customer())
        self.assertEqual(len(self.transport.writes), writes)
        self.assertFalse(self.repo.health.available)
        self.assertEqual(self.repo.health.last_error, "SchemaError")

    def test_customer_guarantor_and_foreign_keys_validated_before_any_write(self):
        for operation in (customer(guarantor_id="CUST-1"), customer(guarantor_id="CUST-missing"),
                          Operation(TOKEN, (Mutation("orders", "ORD-1", {"customer_id": "missing"}),), (audit(),))):
            with self.subTest(operation=operation):
                repo = FakeCRMRepository(Path(self.directory.name) / (str(id(operation)) + ".db"), self.transport)
                writes = len(self.transport.writes)
                with self.assertRaises(IntegrityError):
                    repo.commit(operation)
                self.assertEqual(len(self.transport.writes), writes)

    def test_order_items_schedule_payment_audit_in_single_atomic_batch(self):
        operation = Operation(TOKEN, (
            *customer().mutations,
            Mutation("orders", "ORD-1", {"customer_id": "CUST-1", "total": 10000}),
            Mutation("items", "ITEM-1", {"order_id": "ORD-1", "item_type": "Ручная", "name": "Стол", "comment": "Под заказ"}),
            Mutation("schedule", "SCH-1", {"order_id": "ORD-1", "due_date": date(2026, 11, 1), "amount": 10000}),
            Mutation("payments", "PAY-1", {"order_id": "ORD-1", "operation_type": "Оплата", "amount": 1000,
                                         "actual_date": date(2026, 10, 28), "method": "Наличка", "status": "Активен"}),
        ), (audit(action="Создание заказа"),))
        self.repo.commit(operation)
        self.assertEqual(len(self.transport.writes), 2)  # initialization + one business operation
        self.assertTrue(all(len(rows) == 1 for rows in self.repo.read().records.values()))
        payment = self.repo.read().records["payments"]["PAY-1"]
        with self.assertRaises(IntegrityError):
            self.repo.commit(Operation("edit_payment_invalid", (Mutation("payments", "PAY-1", {"amount": 500}, payment),), (audit(),)))
        self.repo.commit(Operation("annul_payment_valid1", (Mutation("payments", "PAY-1", {"status": "Аннулирован"}, payment),), (audit(action="Аннулирование операции"),)))
        self.assertEqual(self.repo.read().records["payments"]["PAY-1"]["status"], "Аннулирован")

    def test_manual_product_and_catalog_reference_integrity(self):
        records = self.repo.read().records
        records["customers"]["c"] = {"customer_id": "c", "guarantor_id": ""}
        records["orders"]["o"] = {"customer_id": "c"}
        records["items"]["i"] = {"order_id": "o", "item_type": "Каталожная", "product_id": "MIC1"}
        with self.assertRaises(IntegrityError):
            check_integrity(records, product_ids=set())
        check_integrity(records, product_ids={"MIC1"})
        records["items"]["i"]["item_type"] = "Ручная"
        with self.assertRaises(IntegrityError):
            check_integrity(records)

    def test_audit_required_and_passport_values_redacted(self):
        with self.assertRaises(IntegrityError):
            self.repo.commit(Operation(TOKEN, customer().mutations, ()))
        operation = Operation(TOKEN, customer().mutations, (audit(field="Номер паспорта", old_value="000111", new_value="000222"),))
        self.repo.commit(operation)
        event = next(iter(self.repo.read().records["history"].values()))
        self.assertEqual(event["old_value"], "изменено")
        self.assertEqual(event["new_value"], "изменено")

    def test_tampered_or_missing_receipt_not_accepted_as_success(self):
        self.repo.commit(customer())
        history = self.transport.rows["История"]
        history[1][history[0].index("Действие")] = "Изменено вручную"
        with self.assertRaises(IntegrityError):
            self.repo.retry(TOKEN)
        self.transport.rows["История"] = history[:1]
        with self.assertRaises(IntegrityError):
            self.repo.retry(TOKEN)

    def test_deleted_entity_is_not_reported_as_success_on_retry(self):
        self.repo.commit(customer())
        self.transport.rows["Клиенты"] = self.transport.rows["Клиенты"][:1]
        with self.assertRaises(IntegrityError):
            self.repo.retry(TOKEN)

    def test_initialization_lost_response_safe_rerun(self):
        fresh = FakeSheetsTransport()
        fresh.lose_response = True
        with self.assertRaises(TimeoutError):
            initialize(fresh, apply=True)
        initialize(fresh, apply=True)
        self.assertEqual(len(fresh.document["sheets"]), 6)
        self.assertEqual(len(fresh.document["developerMetadata"]), 1)

    def test_cli_defaults_to_plan_and_does_not_print_exception_payload(self):
        with patch("scripts.init_crm_sheets.GoogleSheetsTransport", return_value=self.transport), patch("builtins.print"):
            before = len(self.transport.writes)
            self.assertEqual(init_main([]), 0)
            self.assertEqual(len(self.transport.writes), before)
        broken = Mock()
        broken.structure.side_effect = RuntimeError("secret passport and URL")
        with patch("scripts.init_crm_sheets.GoogleSheetsTransport", return_value=broken), patch("builtins.print") as output:
            self.assertEqual(init_main([]), 1)
            self.assertNotIn("secret", str(output.call_args_list))

    def test_transport_requests_serial_numbers_and_atomic_batch(self):
        transport = GoogleSheetsTransport("offline", "unused.json")
        transport._request = Mock(return_value={"valueRanges": [{"values": [["ID"]]}]})
        self.assertEqual(transport.values(["Клиенты"]), {"Клиенты": [["ID"]]})
        args = transport._request.call_args.kwargs["params"]
        self.assertEqual(args["dateTimeRenderOption"], "SERIAL_NUMBER")
        self.assertEqual(args["valueRenderOption"], "UNFORMATTED_VALUE")
        transport.batch_update([{"updateCells": {}}])
        self.assertEqual(transport._request.call_args.args, ("POST", ":batchUpdate"))

    def test_storage_smoke_creates_linked_data_and_safe_rerun(self):
        identifiers = run_storage_smoke(self.transport, self.path, TOKEN)
        writes = len(self.transport.writes)
        self.assertEqual(run_storage_smoke(self.transport, self.path, TOKEN), identifiers)
        self.assertEqual(len(self.transport.writes), writes + 1)  # schema formatting only
        records = self.repo.read().records
        self.assertEqual(len(records["customers"]), 1)
        self.assertEqual(len(records["payments"]), 2)
        self.assertEqual(len(records["history"]), 4)

    def test_storage_smoke_blocks_production_spreadsheet_and_defaults_to_preview(self):
        from config import CRM_SPREADSHEET_ID
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            smoke_main(["--test-spreadsheet-id", CRM_SPREADSHEET_ID, "--apply"])
        with patch("scripts.crm_storage_smoke.GoogleSheetsTransport") as constructor, patch("builtins.print"):
            self.assertEqual(smoke_main(["--test-spreadsheet-id", "offline-test"]), 0)
            constructor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
