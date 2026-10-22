"""Strict parsing for an answer to a budget question (without external services)."""
import math
import re


def parse_price_answer(text):
    value = re.sub(r"\s+", " ", text.strip().lower())
    match = re.fullmatch(
        r"(?:(?:до|от|не дороже|не дешевле|не более|не менее|максимум|минимум)\s*)?"
        r"(?P<number>\d[\d .,]*)(?P<unit>тыс\.?|тысяч(?:а|и)?|[кk]|млн\.?)?"
        r"\s*(?:₽|руб(?:лей|ля|ль)?\.?|р\.?)?", value,
    )
    if not match:
        raise ValueError("Введите неотрицательную конечную сумму")
    number = match["number"].strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", number):
        number = number.replace(".", "").replace(",", "")
    else:
        number = number.replace(",", ".")
    amount = float(number)
    unit = (match["unit"] or "").rstrip(".")
    if unit.startswith("тыс") or unit in ("к", "k"):
        amount *= 1000
    elif unit == "млн":
        amount *= 1_000_000
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("Некорректная сумма")
    return amount
