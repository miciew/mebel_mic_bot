"""python -m scripts.init_crm_sheets [--apply]; без --apply только план."""
import argparse

from services.crm.migrations import plan_initialization
from services.crm.schema import CRMError, validate_structure
from services.crm.sheets import GoogleSheetsTransport, read_workbook


def initialize(transport, *, apply=False):
    structure, values = read_workbook(transport)
    plan = plan_initialization(structure, values, transport.writer_email)
    if apply:
        transport.batch_update(list(plan.requests))
        # Потерянный ответ не повторяем вслепую: повторный запуск строит новый план
        # из актуальной структуры и не дублирует листы/колонки/защиты/метку версии.
        structure, values = read_workbook(transport)
        validate_structure(structure, values)
    return plan


def main(argv=None):
    from config import CRM_SPREADSHEET_ID, GOOGLE_SERVICE_ACCOUNT_FILE

    parser = argparse.ArgumentParser(description="Инициализация/миграция CRM Google Sheets; по умолчанию без записи")
    parser.add_argument("--spreadsheet-id", default=CRM_SPREADSHEET_ID)
    parser.add_argument("--credentials", default=GOOGLE_SERVICE_ACCOUNT_FILE)
    parser.add_argument("--apply", action="store_true", help="Применить показанный план к указанной таблице")
    args = parser.parse_args(argv)
    transport = GoogleSheetsTransport(args.spreadsheet_id, args.credentials)
    try:
        plan = initialize(transport, apply=args.apply)
        print(f"CRM schema {plan.source_version} → {plan.target_version}")
        for change in plan.changes:
            print(f"- {change}")
        print("Инициализация завершена." if args.apply else "Только план. Для записи повторите команду с --apply.")
        return 0
    except Exception as error:
        # Сетевые исключения могут включать URL/данные. Для неизвестных ошибок — только класс.
        print(str(error) if isinstance(error, CRMError) else f"Ошибка инициализации CRM: {type(error).__name__}")
        return 1
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
