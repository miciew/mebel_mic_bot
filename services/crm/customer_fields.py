"""Проверка клиентских полей без Telegram, Google Sheets и внешнего распознавания."""
import re
from datetime import date

FIELDS = ("name", "birth_date", "phone", "extra_phones", "passport_series", "passport_number",
          "registration_address", "actual_address", "guarantor_id", "comment")
LABELS = dict(zip(FIELDS, ("ФИО", "Дата рождения", "Основной телефон", "Доп телефоны", "Серия паспорта",
    "Номер паспорта", "Адрес прописки", "Фактический адрес", "Поручитель", "Комментарий")))
REQUIRED = frozenset(("name", "phone"))
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря")
MONTH_ALIASES = (
    ("января", "январь", "янв"), ("февраля", "февраль", "фев"),
    ("марта", "март", "мар"), ("апреля", "апрель", "апр"), ("мая", "май"),
    ("июня", "июнь", "июн"), ("июля", "июль", "июл"),
    ("августа", "август", "авг"), ("сентября", "сентябрь", "сент", "сен"),
    ("октября", "октябрь", "окт"), ("ноября", "ноябрь", "ноя"),
    ("декабря", "декабрь", "дек"),
)
MONTH_NUMBERS = {alias: number for number, aliases in enumerate(MONTH_ALIASES, 1) for alias in aliases}
MONTH_PATTERN = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
YEAR_SUFFIX = r"(?:\s*г(?:ода|од)?\.?)?"
DATE_PATTERN = (r"(?<![\w./-])(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{4}"
                r"|\d{1,2}\s+(?:" + MONTH_PATTERN + r")\.?\s+\d{4})" + YEAR_SUFFIX + r"(?![\w/-]|\.\d)")


class CustomerError(ValueError):
    pass


def normalize_phone(value):
    text = str(value).strip()
    if not re.fullmatch(r"\+?[0-9\s()\-]+", text):
        raise CustomerError("Введите российский телефон, например +79281234567.")
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 10 and not text.startswith("+"):
        digits = "7" + digits
    if len(digits) != 11 or digits[0] not in "78":
        raise CustomerError("Телефон должен содержать 11 цифр с 7 или 8 в начале.")
    return "+7" + digits[1:]


def normalize_phones(value):
    if not str(value).strip():
        return ""
    result = []
    for part in re.split(r"[,;\n]+", str(value)):
        if part.strip():
            phone = normalize_phone(part)
            if phone not in result:
                result.append(phone)
    return "\n".join(result)


def birth_date(value, *, today=None):
    if value is None or value == "":
        return None
    today = today or date.today()
    if type(value) is date:
        result = value
    else:
        text = " ".join(str(value).lower().split())
        # AI может сохранить «г.», назвать месяц словами или вернуть ISO-дату.
        # Всегда получаем date с полным годом, независимо от отображения в Sheets.
        text = re.sub(r"\s*г(?:ода|од)?\.?$", "", text).rstrip()
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                result = date.fromisoformat(text)
            elif match := re.fullmatch(r"(\d{1,2})\s*([./-])\s*(\d{1,2})\s*\2\s*(\d{4})", text):
                result = date(int(match[4]), int(match[3]), int(match[1]))
            else:
                match = re.fullmatch(r"(\d{1,2})\s+(" + MONTH_PATTERN + r")\.?\s+(\d{4})", text)
                if not match:
                    raise ValueError
                result = date(int(match[3]), MONTH_NUMBERS[match[2]], int(match[1]))
        except (ValueError, TypeError):
            raise CustomerError("Введите дату рождения в формате ДД.ММ.ГГГГ, например 12.03.1980.") from None
    if result > today:
        raise CustomerError("Дата рождения не может быть в будущем.")
    return result


def format_date(value):
    return f"{value.day} {MONTHS[value.month - 1]} {value.year}г" if value else "—"


def normalize_field(key, value, *, today=None):
    if key not in FIELDS:
        raise CustomerError("Это поле клиента нельзя изменить.")
    if key == "birth_date":
        return birth_date(value, today=today)
    text = str(value or "").strip()
    if key == "name":
        text = " ".join(text.split())
        if not text:
            raise CustomerError("ФИО обязательно.")
        if any(ch.isdigit() for ch in text) or not any(ch.isalpha() for ch in text):
            raise CustomerError("В ФИО должны быть только данные имени; дату рождения и телефон укажите отдельно в тексте.")
    elif key == "phone":
        return normalize_phone(text)
    elif key == "extra_phones":
        return normalize_phones(text)
    elif key in ("passport_series", "passport_number"):
        text = re.sub(r"\s+", "", text)
        length = 4 if key == "passport_series" else 6
        if text and not re.fullmatch(r"[0-9]{" + str(length) + "}", text):
            raise CustomerError(f"{LABELS[key]}: нужно {length} цифр или пропуск поля.")
    return text


def normalize_customer(values, *, today=None):
    return {key: normalize_field(key, values.get(key), today=today) for key in FIELDS}


def search_customers(customers, query):
    query = str(query).strip()
    if not query:
        raise CustomerError("Введите ID, телефон или ФИО клиента.")
    normalize = lambda text: " ".join(str(text).casefold().replace("ё", "е").split())
    exact = [c for c in customers if c["customer_id"].casefold() == query.casefold()]
    if exact:
        return exact
    try:
        phone = normalize_phone(query)
    except CustomerError:
        phone = None
    if phone:
        main, extra = [], []
        for customer in customers:
            if customer.get("phone") and normalize_phone(customer["phone"]) == phone:
                main.append(customer)
            elif phone in normalize_phones(customer.get("extra_phones", "")).splitlines():
                extra.append(customer)
        order = lambda c: (normalize(c["name"]), c["customer_id"])
        return sorted(main, key=order) + sorted(extra, key=order)
    found_date = re.search(DATE_PATTERN, query, re.I)
    requested_birth = birth_date(found_date[0]) if found_date else None
    name = query[:found_date.start()] + query[found_date.end():] if found_date else query
    words = normalize(name.strip(" ,;")).split()
    if not words or not any(any(ch.isalpha() for ch in word) for word in words):
        raise CustomerError("Введите телефон целиком либо ФИО; дату рождения можно добавить после ФИО.")
    result = [c for c in customers if all(word in normalize(c["name"]) for word in words)
              and (requested_birth is None or c.get("birth_date") == requested_birth)]
    return sorted(result, key=lambda c: (normalize(c["name"]), c["customer_id"]))
