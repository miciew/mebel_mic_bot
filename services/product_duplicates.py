"""Консервативное сравнение вариантов: неизвестное значение не равно известному."""
import re
from decimal import Decimal
from services.dimensions import extract_dimension_values
from services.mechanisms import normalize_mechanism
from services.colors import normalize_colors


def normalized(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split()).strip('«»"')


def colors(value):
    return {normalized(item) for item in normalize_colors(value).split(",") if item}


def dimensions(value):
    text = normalized(value).replace(",", ".").replace("×", "x").replace("х", "x")
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return (float(text), 0, 0, 0)
    parsed = extract_dimension_values(text)
    if any(parsed):
        return parsed
    def convert(match):
        number = Decimal(match[1])
        unit = match[2]
        factor = Decimal("0.1") if unit == "мм" else Decimal(100) if unit == "м" else Decimal(1)
        return format((number * factor).normalize(), "f") + "см"
    text = re.sub(r"(\d+(?:\.\d+)?)\s*(мм|см|м)(?![а-я])", convert, text)
    return re.sub(r"\s+", "", text)


def variant_traits(product):
    text = normalized(product.get("Описание"))
    traits = {}
    doors = re.search(r"(?:количество\s+дверей|дверей|двери)\s*[:=]?\s*(\d+)", text)
    doors = doors or re.search(r"(\d+)\s*[- ]?\s*(?:двер[ьи]|дверн)", text)
    if doors:
        traits["doors"] = doors[1]
    mechanism = re.search(r"(?:механизм(?:\s+трансформации)?)\s*[:=]\s*([^;\n.]+)", str(product.get("Описание", "")).casefold())
    equipment = re.search(r"комплектация\s*[:=]\s*([^;\n.]+)", str(product.get("Описание", "")).casefold())
    if mechanism:
        traits["mechanism"] = normalized(mechanism[1])
    if equipment:
        traits["equipment"] = normalized(equipment[1])
    return traits


def find_duplicates(product, products):
    matches = []
    for existing in products:
        if not normalized(product.get("Название")) or normalized(product.get("Название")) != normalized(existing.get("Название")):
            continue
        conflict = False
        complete = True
        for field in ("Категория", "Подкатегория", "Фабрика", "Производитель", "Размер", "Цвет", "Механизм"):
            if field == "Механизм":
                normalize = lambda value: normalized(normalize_mechanism(value))
            else:
                normalize = dimensions if field == "Размер" else colors if field == "Цвет" else normalized
            left, right = normalize(product.get(field)), normalize(existing.get(field))
            if field == "Механизм" and not left and not right:
                continue
            differs = left != right
            if field == "Цвет" and left and right:
                differs = not (left.issubset(right) or right.issubset(left) or len(left & right) >= 2)
                if left != right:
                    complete = False
            if field == "Размер" and isinstance(left, tuple) and isinstance(right, tuple):
                differs = any(a and b and a != b for a, b in zip(left, right))
                if left != right:
                    complete = False
            if left and right and differs:
                conflict = True
                break
            if not left or not right:
                complete = False
        if conflict:
            continue
        # Описание и извлечённые из него признаки не участвуют в сравнении.
        exact = complete
        matches.append({"id": str(existing.get("ID", "")), "exact": exact,
                        "details": {k: existing.get(k, "") for k in
                                    ("Название", "Размер", "Цвет", "Фабрика", "Описание")}})
    return matches
