"""Поля заказа, позиции и рублёвые итоги. Без расчётов оплаты и без Telegram."""
import re
from decimal import Decimal, InvalidOperation

from .customer_fields import CustomerError, normalize_phone, normalize_phones

MAX_ITEMS = 100
MAX_NUMBER = 2**53 - 1
ITEM_LABELS = {"name": "Название", "color": "Цвет", "size": "Размер", "quantity": "Количество",
               "unit_price": "Цена за единицу", "discount": "Скидка ₽", "comment": "Комментарий"}
DETAIL_LABELS = {"customer_query": "Клиент", "notebook": "Тетрадь", "extra_phones": "Доп номера", "comment": "Комментарий"}


def money(value):
    if type(value) is int:
        result = value
    elif isinstance(value, str):
        text = re.sub(r"\s+", "", value.casefold()).replace(",", ".")
        match = re.fullmatch(r"(\d+(?:\.\d+)?)(тыс\.?|тысяч[аи]?|к|₽|руб\.?|рублей|р\.?)?", text)
        if not match:
            raise CustomerError("Укажите сумму в рублях, например 20000 или 20 тыс. Копейки не используются.")
        try:
            number = Decimal(match[1]) * (1000 if match[2] and match[2].startswith(("тыс", "к")) else 1)
            if number != number.to_integral_value():
                raise InvalidOperation
            result = int(number)
        except (InvalidOperation, ValueError):
            raise CustomerError("Суммы должны быть целыми рублями.") from None
    else:
        raise CustomerError("Укажите сумму в целых рублях.")
    if not 0 <= result <= MAX_NUMBER:
        raise CustomerError("Сумма должна быть неотрицательной и находиться в допустимом диапазоне.")
    return result


def normalize_item(values, *, complete=True):
    if not isinstance(values, dict) or set(values) - (set(ITEM_LABELS) | {"product_id", "item_type"}):
        raise CustomerError("Неизвестные поля позиции заказа.")
    result = {key: str(values.get(key) or "").strip() for key in ("name", "color", "size", "comment", "product_id")}
    if any(len(value) > 12000 for value in result.values()):
        raise CustomerError("Слишком длинное поле товара.")
    result["item_type"] = values.get("item_type", "Ручная")
    if result["item_type"] not in ("Ручная", "Каталожная") or bool(result["product_id"]) != (result["item_type"] == "Каталожная"):
        raise CustomerError("Некорректная связь позиции с каталогом.")
    quantity = values.get("quantity", 1)
    if isinstance(quantity, str) and re.fullmatch(r"\d+", quantity.strip()):
        quantity = int(quantity.strip())
    if type(quantity) is not int or not 1 <= quantity <= 100000:
        raise CustomerError("Количество должно быть целым числом от 1 до 100000.")
    result["quantity"] = quantity
    result["unit_price"] = None if values.get("unit_price") in (None, "") else money(values["unit_price"])
    result["discount"] = money(values.get("discount", 0))
    if complete and (not result["name"] or result["unit_price"] is None):
        raise CustomerError("Укажите название и цену каждой позиции.")
    if complete and result["item_type"] == "Ручная" and not result["comment"]:
        raise CustomerError("Комментарий ручной позиции обязателен.")
    if result["unit_price"] is not None:
        gross = quantity * result["unit_price"]
        if gross > MAX_NUMBER or result["discount"] > gross:
            raise CustomerError("Скидка не может превышать стоимость позиции; проверьте количество и цену.")
    return result


def totals(items):
    if not 1 <= len(items) <= MAX_ITEMS:
        raise CustomerError(f"Добавьте от 1 до {MAX_ITEMS} позиций заказа.")
    normalized = [normalize_item(item) for item in items]
    subtotal = sum(item["quantity"] * item["unit_price"] for item in normalized)
    discount = sum(item["discount"] for item in normalized)
    if subtotal > MAX_NUMBER:
        raise CustomerError("Итог заказа превышает допустимый диапазон.")
    return {"subtotal": subtotal, "discount": discount, "total": subtotal - discount}


def form(values, labels):
    return "\n".join(f"{label}: {values.get(key) if values.get(key) is not None else ''}" for key, label in labels.items())


def parse_form(text, labels, *, complete=True):
    """Заполненная форма, неизвестные/повторные заголовки не очищают данные молча."""
    if not isinstance(text, str) or not text.strip() or len(text) > 60000:
        raise CustomerError("Пришлите данные текстом, не более 60 000 символов.")
    aliases = {label.casefold(): key for key, label in labels.items()}
    if labels == DETAIL_LABELS:
        aliases.update({"телефон": "customer_query", "комментарий менеджера": "comment",
                        "доп номер": "extra_phones", "доп номера заказа": "extra_phones"})
    values, current = {}, None
    for line in text.splitlines():
        label, separator, value = line.partition(":")
        key = aliases.get(label.strip().casefold()) if separator else None
        if current == "comment":
            values[current] += "\n" + line
        elif key:
            if key in values:
                raise CustomerError("Заголовок указан дважды: " + labels[key])
            values[key], current = value.strip(), key
        elif current == "extra_phones" and line.strip():
            values[current] += "\n" + line
        elif line.strip() and not separator and labels == DETAIL_LABELS and not values:
            values["customer_query"], current = line.strip(), "customer_query"
        elif line.strip():
            raise CustomerError("Используйте строки «Поле: значение»; комментарий укажите последним.")
    if complete and set(labels) - set(values):
        raise CustomerError("Сохраните все заголовки формы, включая пустые поля.")
    return values


def extract_detail_fields(text):
    """Только разрешённые поля заказа; служебный текст и неизвестные поля пропускаются."""
    if not isinstance(text, str) or not text.strip() or len(text) > 60000:
        raise CustomerError("Пришлите данные текстом, не более 60 000 символов.")
    aliases = {label.casefold(): key for key, label in DETAIL_LABELS.items()}
    aliases.update({"телефон": "customer_query", "телефон клиента": "customer_query", "фио": "customer_query",
        "основной телефон": "customer_query", "комментарий менеджера": "comment", "коммент": "comment",
        "доп номер": "extra_phones", "доп номера заказа": "extra_phones", "доп телефон": "extra_phones",
        "доп телефоны": "extra_phones", "дополнительные номера": "extra_phones", "дополнительные телефоны": "extra_phones"})
    values, current = {}, None
    for line in text.splitlines():
        candidate = line.strip().lstrip("•*- ").strip()
        label, separator, value = candidate.partition(":")
        normalized = " ".join(label.casefold().replace("доп.", "доп ").split())
        key = aliases.get(normalized) if separator else None
        if key:
            # Последнее явно указанное значение заменяет предыдущее, в том числе пустое.
            values[key], current = value.strip(), key
        elif (separator and re.fullmatch(r"[\w\s./()—-]{1,80}", label)
              and not any(character.isdigit() for character in label)):
            # Не подмешиваем «Цена», «Статус» и прочие поля в комментарий/номера.
            current = "ignored"
        elif current == "comment" and line.strip():
            values[current] += "\n" + line.strip()
        elif current == "extra_phones" and line.strip():
            # Продолжение списка допускает только строки, похожие на телефоны.
            if re.fullmatch(r"[+\d\s(),;\-]+", line.strip()):
                values[current] += "\n" + line.strip()
            else:
                current = None
        elif current is None and not separator and "customer_query" not in values:
            try:
                normalize_phone(candidate)
            except CustomerError:
                continue
            # Телефон без подписи допустим первым значимым значением.
            values["customer_query"] = candidate
    return values


def validate_details(values):
    result = {key: str(values.get(key, "")).strip() for key in DETAIL_LABELS}
    if not result["customer_query"]:
        raise CustomerError("Укажите клиента: телефон, ID либо ФИО и дату рождения.")
    if not result["comment"]:
        raise CustomerError("Комментарий менеджера обязателен. Добавьте сообщение «Комментарий: …» и нажмите «Готово».")
    result["extra_phones"] = normalize_phones(result["extra_phones"])
    return result


def parse_details(text, *, complete=False, original=None):
    values = extract_detail_fields(text)
    if complete and set(DETAIL_LABELS) - set(values):
        raise CustomerError("Сохраните все заголовки формы, включая пустые поля.")
    return validate_details(dict(original or {}, **values))
