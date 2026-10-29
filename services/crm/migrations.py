"""План миграции строится без записей. Данные и порядок существующих колонок сохраняются."""
from dataclasses import dataclass

from .mapping import number_format
from .schema import SCHEMA_VERSION, VERSION_KEY, TABLES, SchemaError, header_map, schema_version


@dataclass(frozen=True)
class MigrationPlan:
    source_version: int
    target_version: int
    requests: tuple[dict, ...]
    changes: tuple[str, ...]


def cell_request(sheet_id, row, column, value, fmt=None):
    cell = {"userEnteredValue": value}
    fields = "userEnteredValue"
    if fmt is not None:
        cell["userEnteredFormat"] = {"numberFormat": fmt}
        fields += ",userEnteredFormat.numberFormat"
    return {"updateCells": {"start": {"sheetId": sheet_id, "rowIndex": row, "columnIndex": column},
                            "rows": [{"values": [cell]}], "fields": fields}}


def _ensure_v1(structure, values, writer_email):
    if not writer_email or "@" not in writer_email:
        raise SchemaError("Для защиты колонок нужен email сервисного аккаунта")
    requests, changes = [], []
    sheets = {s["properties"]["title"]: s for s in structure.get("sheets", [])}
    used = {s["properties"]["sheetId"] for s in structure.get("sheets", [])}
    candidate = 1
    for table in TABLES:
        existing = sheets.get(table.title)
        rows = values.get(table.title, [])
        if existing is None:
            while candidate in used:
                candidate += 1
            sheet_id = candidate
            used.add(sheet_id)
            requests.append({"addSheet": {"properties": {"sheetId": sheet_id, "title": table.title,
                "gridProperties": {"rowCount": 1000, "columnCount": max(26, len(table.columns))}}}})
            changes.append(f"Создать лист «{table.title}»")
            existing = {"properties": {"sheetId": sheet_id, "gridProperties": {
                "rowCount": 1000, "columnCount": max(26, len(table.columns))}}}
        properties = existing["properties"]
        if properties.get("sheetType", "GRID") != "GRID":
            raise SchemaError(f"Некорректный тип листа: {table.title}")
        sheet_id = properties["sheetId"]
        mapping = header_map(table, rows, complete=False)
        has_data = any(any(v is not None and v != "" for v in r) for r in rows[1:])
        if has_data and table.id_key not in mapping:
            raise SchemaError(f"Есть данные без колонки ID: {table.title}. Автоматическое восстановление запрещено.")
        # Не занимаем пустые ячейки заголовков над неизвестными рабочими данными.
        width = max((len(r) for r in rows), default=0)
        missing = [c for c in table.columns if c.key not in mapping]
        for column in missing:
            mapping[column.key] = width
            width += 1
        grid = properties.get("gridProperties", {})
        if width > grid.get("columnCount", 0):
            requests.append({"updateSheetProperties": {"properties": {
                "sheetId": sheet_id, "gridProperties": {"columnCount": width}},
                "fields": "gridProperties.columnCount"}})
        if grid.get("rowCount", 0) < 2:
            requests.append({"updateSheetProperties": {"properties": {
                "sheetId": sheet_id, "gridProperties": {"rowCount": 2}},
                "fields": "gridProperties.rowCount"}})
        for column in missing:
            requests.append(cell_request(sheet_id, 0, mapping[column.key], {"stringValue": column.title}))
            changes.append(f"Добавить колонку «{table.title} / {column.title}»")
        requests.append({"updateSheetProperties": {"properties": {
            "sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}})
        # Форматирование затрагивает только колонки CRM, не добавочные служебные колонки менеджера.
        protections = {p.get("description"): p for p in existing.get("protectedRanges", [])}

        def protect(description, target):
            protection = {"description": description, "range": target, "warningOnly": False,
                          "editors": {"users": [writer_email], "domainUsersCanEdit": False}}
            previous = protections.get(description)
            if previous:
                requests.append({"updateProtectedRange": {"protectedRange": {
                    **protection, "protectedRangeId": previous["protectedRangeId"]},
                    "fields": "description,range,warningOnly,editors"}})
            else:
                requests.append({"addProtectedRange": {"protectedRange": protection}})

        protect(f"CRM:v1:{table.key}:header", {"sheetId": sheet_id, "startRowIndex": 0,
                                                "endRowIndex": 1, "endColumnIndex": width})
        for column in table.columns:
            index = mapping[column.key]
            target = {"sheetId": sheet_id, "startRowIndex": 1,
                      "startColumnIndex": index, "endColumnIndex": index + 1}
            fmt = number_format(column)
            requests.append({"repeatCell": {"range": target, "cell": {"userEnteredFormat": {
                "wrapStrategy": "WRAP", "verticalAlignment": "TOP", "numberFormat": fmt}},
                "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment,userEnteredFormat.numberFormat"}})
            requests.append({"updateDimensionProperties": {"range": {"sheetId": sheet_id,
                "dimension": "COLUMNS", "startIndex": index, "endIndex": index + 1},
                "properties": {"pixelSize": 220 if column.kind == "text" else 160}, "fields": "pixelSize"}})
            if column.choices:
                requests.append({"setDataValidation": {"range": target, "rule": {
                    "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": c} for c in column.choices]},
                    "strict": True, "showCustomUi": True}}})
            if column.automatic:
                protect(f"CRM:v1:{table.key}:{column.key}", target)
        requests.append({"repeatCell": {"range": {"sheetId": sheet_id, "startRowIndex": 0,
            "endRowIndex": 1, "endColumnIndex": width}, "cell": {"userEnteredFormat": {
                "textFormat": {"bold": True}, "wrapStrategy": "WRAP"}},
                "fields": "userEnteredFormat.textFormat.bold,userEnteredFormat.wrapStrategy"}})
    return requests, changes


# Следующая версия добавляется отдельной функцией, предыдущие миграции сохраняются.
MIGRATIONS = {0: _ensure_v1}


def plan_initialization(structure, values, writer_email):
    version = schema_version(structure)
    if version > SCHEMA_VERSION:
        raise SchemaError("CRM создана более новой версией приложения")
    if version != SCHEMA_VERSION and version not in MIGRATIONS:
        raise SchemaError("Нет миграции для версии CRM")
    migration = MIGRATIONS[version] if version < SCHEMA_VERSION else _ensure_v1
    requests, changes = migration(structure, values, writer_email)
    if version < SCHEMA_VERSION:
        marker = next((m for m in structure.get("developerMetadata", []) if m.get("metadataKey") == VERSION_KEY), None)
        if marker:
            requests.append({"updateDeveloperMetadata": {
                "dataFilters": [{"developerMetadataLookup": {"metadataId": marker["metadataId"]}}],
                "developerMetadata": {"metadataValue": str(SCHEMA_VERSION)}, "fields": "metadataValue"}})
        else:
            requests.append({"createDeveloperMetadata": {"developerMetadata": {
                "metadataKey": VERSION_KEY, "metadataValue": str(SCHEMA_VERSION),
                "location": {"spreadsheet": True}, "visibility": "DOCUMENT"}}})
        changes.append(f"Записать версию CRM {SCHEMA_VERSION}")
    changes.append("Применить форматы, списки значений и защиту автоматических колонок")
    return MigrationPlan(version, SCHEMA_VERSION, tuple(requests), tuple(changes))
