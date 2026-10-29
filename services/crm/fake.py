"""Офлайн backend для контрактных и интеграционных тестов CRM."""
import copy

from .journal import OperationJournal
from .migrations import plan_initialization
from .repository import GoogleSheetsCRMRepository
from .schema import CRMError


class FakeSheetsTransport:
    spreadsheet_id = "crm-offline"
    writer_email = "crm@example.test"

    def __init__(self):
        self.document = {"properties": {"timeZone": "Europe/Moscow"}, "sheets": [], "developerMetadata": []}
        self.rows = {}
        self.writes = []
        self.fail_before_write = False
        self.lose_response = False

    def structure(self):
        return copy.deepcopy(self.document)

    def values(self, titles):
        return {title: copy.deepcopy(self.rows.get(title, [])) for title in titles}

    def batch_update(self, requests):
        if self.fail_before_write:
            raise CRMError("Имитирована ошибка до записи")
        document, rows = copy.deepcopy(self.document), copy.deepcopy(self.rows)
        # Как batchUpdate: либо весь запрос, либо никаких изменений.
        for request in requests:
            self._apply(document, rows, request)
        self.document, self.rows = document, rows
        self.writes.append(copy.deepcopy(requests))
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("Имитирована потеря ответа после записи")

    @staticmethod
    def _apply(document, rows, request):
        kind, value = next(iter(request.items()))
        if kind == "addSheet":
            if any(s["properties"]["title"] == value["properties"]["title"] for s in document["sheets"]):
                raise CRMError("Лист уже существует")
            document["sheets"].append(copy.deepcopy(value))
            rows[value["properties"]["title"]] = []
        elif kind == "createDeveloperMetadata":
            metadata = copy.deepcopy(value["developerMetadata"])
            if metadata.get("location", {}).get("spreadsheet") is True:
                metadata["location"]["locationType"] = "SPREADSHEET"
            metadata["metadataId"] = len(document["developerMetadata"]) + 1
            document["developerMetadata"].append(metadata)
        elif kind == "updateDeveloperMetadata":
            identifier = value["dataFilters"][0]["developerMetadataLookup"]["metadataId"]
            metadata = next(m for m in document["developerMetadata"] if m["metadataId"] == identifier)
            metadata.update(value["developerMetadata"])
        elif kind == "updateSheetProperties":
            sheet = next(s for s in document["sheets"] if s["properties"]["sheetId"] == value["properties"]["sheetId"])
            sheet["properties"].setdefault("gridProperties", {}).update(value["properties"].get("gridProperties", {}))
        elif kind == "updateCells":
            start = value["start"]
            sheet = next(s for s in document["sheets"] if s["properties"]["sheetId"] == start["sheetId"])
            target = rows[sheet["properties"]["title"]]
            row, column = start.get("rowIndex", 0), start.get("columnIndex", 0)
            while len(target) <= row:
                target.append([])
            while len(target[row]) <= column:
                target[row].append("")
            cell = value["rows"][0]["values"][0].get("userEnteredValue", {})
            target[row][column] = next(iter(cell.values()), "")
        elif kind in ("addProtectedRange", "updateProtectedRange"):
            protection = copy.deepcopy(value["protectedRange"])
            sheet = next(s for s in document["sheets"] if s["properties"]["sheetId"] == protection["range"]["sheetId"])
            existing = sheet.setdefault("protectedRanges", [])
            if kind == "updateProtectedRange":
                index = next(i for i, p in enumerate(existing) if p["protectedRangeId"] == protection["protectedRangeId"])
                existing[index] = protection
            else:
                protection["protectedRangeId"] = max((p["protectedRangeId"] for p in existing), default=0) + 1
                existing.append(protection)
        elif kind not in ("repeatCell", "updateDimensionProperties", "setDataValidation"):
            raise AssertionError("Неизвестный запрос fake Sheets")

    def initialize(self):
        plan = plan_initialization(self.structure(), self.values(list(self.rows)), self.writer_email)
        self.batch_update(list(plan.requests))

    def close(self):
        pass


class FakeCRMRepository(GoogleSheetsCRMRepository):
    def __init__(self, journal_path, transport=None):
        transport = transport or FakeSheetsTransport()
        if not transport.document["sheets"]:
            transport.initialize()
        super().__init__(transport, OperationJournal(journal_path, transport.spreadsheet_id))
