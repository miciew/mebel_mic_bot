"""Проверка хранилища на отдельной тестовой таблице; данные не удаляются.

Это проверка транспорта/schema/repository. Проверка PaymentEngine и Telegram UX
добавляется вместе с соответствующими этапами CRM.
"""
import argparse
import hashlib
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from scripts.init_crm_sheets import initialize
from services.crm.journal import OperationJournal, validate_token
from services.crm.repository import AuditEntry, GoogleSheetsCRMRepository, Mutation, Operation
from services.crm.schema import ConflictError
from services.crm.sheets import GoogleSheetsTransport


def run_storage_smoke(transport, journal_path, run_token):
    validate_token(run_token)
    initialize(transport, apply=True)
    repo = GoogleSheetsCRMRepository(transport, OperationJournal(journal_path, transport.spreadsheet_id))
    tokens = {stage: hashlib.sha256(f"{run_token}:{stage}".encode()).hexdigest()
              for stage in ("customer", "order", "payment", "refund")}
    identifiers = {table: repo.identifier(table, run_token) for table in ("customers", "orders", "items", "schedule")}
    payment_id = repo.identifier("payments", tokens["payment"])
    refund_id = repo.identifier("payments", tokens["refund"])
    today, now = date.today(), datetime.now(timezone.utc)

    def save(stage, mutations, object_type, object_id, action):
        token = tokens[stage]
        try:
            repo.journal.payload(token)
        except ConflictError:
            entry = AuditEntry(now, 1, "CRM storage smoke-test", object_type, object_id, action)
            return repo.commit(Operation(token, tuple(mutations), (entry,)))
        return repo.retry(token)

    customer_id, order_id = identifiers["customers"], identifiers["orders"]
    save("customer", [Mutation("customers", customer_id, {
        "name": "Тестовый клиент CRM", "phone": f"+79{int(hashlib.sha256(run_token.encode()).hexdigest(), 16) % 10**9:09d}",
        "birth_date": date(1980, 3, 12),
        "status": "⚪ Новый", "comment": "Синтетические данные проверки хранилища"})],
        "Клиент", customer_id, "Создание клиента")
    save("order", [
        Mutation("orders", order_id, {"customer_id": customer_id, "status": "Новый", "comment": "Тест хранилища",
                                      "payment_type": "Единовременно", "total": 1000}),
        Mutation("items", identifiers["items"], {"order_id": order_id, "item_type": "Ручная", "name": "Тестовый стол",
            "quantity": 1, "unit_price": 1000, "discount": 0, "total": 1000,
            "comment": "Синтетическая позиция", "delivery_status": "Не доставлено 🟧"}),
        Mutation("schedule", identifiers["schedule"], {"order_id": order_id, "number": 1, "due_date": today,
            "amount": 1000, "covered": 0, "balance": 1000, "status": "Ожидается"}),
    ], "Заказ", order_id, "Создание заказа и графика")
    for stage, identifier, operation_type, amount in (("payment", payment_id, "Оплата", 500), ("refund", refund_id, "Возврат", 100)):
        save(stage, [Mutation("payments", identifier, {"order_id": order_id, "operation_type": operation_type,
            "actual_date": today, "amount": amount, "method": "Наличка", "comment": "Тест хранилища",
            "created_by": "CRM storage smoke-test", "created_at": now, "status": "Активен"})],
            "Заказ", order_id, operation_type)
    snapshot = repo.read().records
    saved_order = repo.journal.payload(tokens["order"])
    expected_date = next(m["changes"]["due_date"] for m in saved_order["mutations"] if m["table"] == "schedule")
    if (snapshot["schedule"][identifiers["schedule"]]["due_date"] != expected_date
            or snapshot["payments"][payment_id]["amount"] != 500
            or snapshot["payments"][refund_id]["operation_type"] != "Возврат"
            or len([e for e in snapshot["history"].values() if e["object_id"] in (customer_id, order_id)]) != 4):
        raise AssertionError("Не совпал результат проверки хранилища CRM")
    return identifiers


def main(argv=None):
    from config import DOC_SHEETS_ID, CRM_SPREADSHEET_ID, PROJECT_DIR, GOOGLE_SERVICE_ACCOUNT_FILE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-spreadsheet-id", required=True)
    parser.add_argument("--credentials", default=GOOGLE_SERVICE_ACCOUNT_FILE)
    parser.add_argument("--journal", type=Path, default=PROJECT_DIR / "data/crm_smoke_operations.db")
    parser.add_argument("--run-token", default=None, help="Тот же token для безопасного повтора")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.test_spreadsheet_id in (DOC_SHEETS_ID, CRM_SPREADSHEET_ID):
        parser.error("Smoke-test запрещён на рабочей таблице каталога или CRM")
    if not args.apply:
        print("Будут созданы схема CRM и синтетические клиент, заказ, график, оплата, возврат и история.")
        print("Для запуска на указанной тестовой таблице добавьте --apply. Данные не удаляются.")
        return 0
    token = args.run_token or uuid4().hex
    print(f"Token запуска: {token}. При ошибке повторите с --run-token {token}")
    transport = GoogleSheetsTransport(args.test_spreadsheet_id, args.credentials)
    try:
        run_storage_smoke(transport, args.journal, token)
        print("Проверка хранилища CRM пройдена. Финансовые расчёты и Telegram UX проверяются отдельно.")
        return 0
    except Exception as error:
        print(f"Проверка не завершена: {type(error).__name__}. Сохраните token и журнал для повтора.")
        return 1
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
