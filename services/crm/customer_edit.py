"""Полная форма ручной правки клиента. Разбор локальный, без вызовов AI."""
from .customer_fields import CustomerError, FIELDS, LABELS, format_date, normalize_field

MAX_EDIT_TEXT = 180000
BY_LABEL = {label.casefold(): key for key, label in LABELS.items()}
BY_LABEL.update({"доп. телефоны": "extra_phones", "дополнительные телефоны": "extra_phones"})
MULTILINE = frozenset(("extra_phones", "registration_address", "actual_address", "comment"))
PROTECTED = frozenset(("customer_id", "статус", "дата создания", "кто создал", "дата изменения", "кто изменил"))


def format_customer_edit(values, *, pending_guarantor=""):
    lines = []
    for key in FIELDS:
        value = values.get(key)
        if key == "birth_date":
            value = format_date(value) if value else ""
        elif key == "guarantor_id" and pending_guarantor:
            value = pending_guarantor
        lines.append(f"{LABELS[key]}: {value or ''}")
    return "\n".join(lines)


def parse_customer_edit(text, *, today=None):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_EDIT_TEXT:
        raise CustomerError("Пришлите заполненную форму полей клиента. Слишком длинный текст правок не принимается.")
    values, current = {}, None
    for line in text.splitlines():
        # Комментарий последний: его содержимое может иметь любые двоеточия.
        if current == "comment":
            values[current] += "\n" + line
            continue
        label, separator, value = line.partition(":")
        key = BY_LABEL.get(label.strip().casefold()) if separator else None
        if key:
            if key in values:
                raise CustomerError(f"Поле «{LABELS[key]}» указано дважды.")
            values[key], current = value.lstrip(), key
        elif not line.strip():
            if current in MULTILINE:
                values[current] += "\n"
        elif separator and (current not in MULTILINE or label.strip().casefold() in PROTECTED):
            raise CustomerError("Неизвестный заголовок поля. Используйте полную форму из сообщения бота.")
        elif current in MULTILINE:
            values[current] += "\n" + line
        else:
            raise CustomerError("Используйте строки «Поле: значение» из формы клиента.")
    missing = [LABELS[key] for key in FIELDS if key not in values]
    if missing:
        raise CustomerError("Сохраните все заголовки, включая пустые поля: " + ", ".join(missing) + ".")
    return {key: normalize_field(key, value, today=today) for key, value in values.items()}
