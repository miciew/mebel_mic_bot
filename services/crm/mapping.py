"""Типизированное отображение Sheets ↔ CRM; финансовые даты никогда не строки."""
import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .schema import IntegrityError, header_map

EPOCH = date(1899, 12, 30)


def number_format(column):
    if column.key == "birth_date" and column.kind == "date":
        return {"type": "DATE", "pattern": "dd.mm.yy"}
    return {"text": {"type": "TEXT"}, "integer": {"type": "NUMBER", "pattern": "0"},
            "date": {"type": "DATE", "pattern": 'dd mmmm yyyy"г"'},
            "datetime": {"type": "DATE_TIME", "pattern": "dd.mm.yyyy hh:mm:ss"}}[column.kind]


def encode(column, value, zone="Europe/Moscow"):
    if value is None or value == "":
        return {}
    if column.kind == "date":
        if type(value) is not date:
            raise IntegrityError(f"Ожидается дата: {column.title}")
        return {"numberValue": (value - EPOCH).days}
    if column.kind == "datetime":
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise IntegrityError(f"Ожидается дата со временем и часовым поясом: {column.title}")
        local = value.astimezone(ZoneInfo(zone)).replace(tzinfo=None, microsecond=0)
        return {"numberValue": (local - datetime.combine(EPOCH, time())).total_seconds() / 86400}
    if column.kind == "integer":
        if type(value) is not int or abs(value) > 2**53 - 1:
            raise IntegrityError(f"Ожидается целое число: {column.title}")
        return {"numberValue": value}
    if not isinstance(value, str) or (column.choices and value not in column.choices):
        raise IntegrityError(f"Некорректное значение: {column.title}")
    # В том числе строки, начинающиеся с '=': это текст, а не формулы.
    return {"stringValue": value}


def decode(column, value, zone="Europe/Moscow"):
    if value is None or value == "":
        return None if column.kind in ("date", "datetime", "integer") else ""
    if column.kind in ("integer", "date", "datetime"):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise IntegrityError(f"Некорректный тип ячейки: {column.title}")
        if column.kind != "datetime" and int(value) != value:
            raise IntegrityError(f"Дробное значение недопустимо: {column.title}")
        if column.kind == "integer":
            result = int(value)
            encode(column, result, zone)
            return result
        try:
            if column.kind == "date":
                return EPOCH + timedelta(days=int(value))
            local = datetime.combine(EPOCH, time()) + timedelta(seconds=round(value * 86400))
            return local.replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            raise IntegrityError(f"Некорректная дата: {column.title}") from None
    # Номера паспорта/телефоны обязаны оставаться текстом: утраченные нули не угадываем.
    encode(column, value, zone)
    return value


def read_rows(table, values, zone="Europe/Moscow"):
    mapping = header_map(table, values)
    records, positions = {}, {}
    for number, row in enumerate(values[1:], 1):
        if not any(v is not None and v != "" for v in row):
            continue
        record = {c.key: decode(c, row[mapping[c.key]] if mapping[c.key] < len(row) else "", zone)
                  for c in table.columns}
        identifier = record[table.id_key]
        if not identifier or identifier.strip() != identifier or identifier in records:
            raise IntegrityError(f"Пустой или повторяющийся ID: {table.title}")
        records[identifier], positions[identifier] = record, number
    return records, positions
