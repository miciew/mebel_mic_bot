"""Частичные ручные правки: отсутствующий ключ сохраняет поле, пустой очищает."""
from services.dictionaries import CATEGORY_ALIASES, SUBCATEGORY_ALIASES, COLOR_ALIASES, MATERIAL_ALIASES
from services.product_parser import EDIT_FIELDS, numeric_price
from services.mechanisms import product_mechanism
from services.colors import normalize_colors

FIELD_NAMES = {field.casefold(): field for field in EDIT_FIELDS}


def parse_product_patch(text):
    """Описание — последнее поле сообщения; последующие строки входят в его текст."""
    changes = {}
    for line in text.splitlines():
        if "Описание" in changes:
            changes["Описание"] += "\n" + line
            continue
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        field = FIELD_NAMES.get(key.strip().casefold())
        if not separator or field is None:
            raise ValueError(f"Неизвестное поле или неверный формат: {line[:100]}. Используйте «Поле: значение».")
        if field in changes:
            raise ValueError(f"Поле «{field}» указано дважды в сообщении")
        changes[field] = value.strip()
    if not changes:
        raise ValueError("Пришлите изменённые поля, например «Цена: 47000».")
    for field, value in changes.items():
        if not value.strip():
            changes[field] = ""
            continue
        if len(value) > 12000:
            raise ValueError(f"Слишком длинное поле «{field}»")
        # Пустая цена очищает ячейку, нулевая цена остаётся числом 0.
        if field in ("Цена", "Опт цена") and value:
            changes[field] = numeric_price(value)
    return changes


def alias_key(value):
    return " ".join(str(value).casefold().replace("ё", "е").split())


def resolve_alias(value, aliases):
    return aliases.get(alias_key(value), value)


def normalize_product_patch(changes, product):
    """Нормализуем только присланные значения, включая списки цветов и материалов."""
    result = dict(changes)
    if result.get("Категория"):
        result["Категория"] = resolve_alias(result["Категория"], CATEGORY_ALIASES)
    category = resolve_alias(result.get("Категория", product.get("Категория", "")), CATEGORY_ALIASES)
    if result.get("Механизм"):
        result["Механизм"] = product_mechanism(result["Механизм"], category)
    if result.get("Подкатегория"):
        result["Подкатегория"] = resolve_alias(result["Подкатегория"],
                                              SUBCATEGORY_ALIASES.get(alias_key(category), {}))
    for field, aliases in (("Цвет", COLOR_ALIASES), ("Материал", MATERIAL_ALIASES)):
        if result.get(field):
            result[field] = ", ".join(resolve_alias(item.strip(), aliases)
                                       for item in result[field].split(",") if item.strip())
    if "Цвет" in result:
        result["Цвет"] = normalize_colors(result["Цвет"])
    return result
