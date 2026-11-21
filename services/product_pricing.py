"""Подбор простого матраса для цены новой кровати или спальни."""
import re

from services.dictionaries import CATEGORY_ALIASES
from services.dimensions import compound_dimensions


MATTRESS_IDS = {
    (90, 200): "MIC00514",
    (120, 200): "MIC00515",
    (160, 200): "MIC00516",
    (180, 200): "MIC00517",
}


def includes_mattress(product):
    category = " ".join(str(product.get("Категория", "")).casefold().split())
    return CATEGORY_ALIASES.get(category, category) in {"кровать", "спальня"}


def wholesale_changed(original, product):
    """Повторный расчёт нужен только при новой оптовой цене кровати/спальни."""
    from services.product_parser import numeric_price

    if not includes_mattress(product):
        return False
    before, after = original.get("Опт цена"), product.get("Опт цена")
    if before == after:
        return False
    try:
        return numeric_price(before) != numeric_price(after)
    except ValueError:
        return True


def _pairs(text, *, skip_overall=False):
    # В описаниях также встречается запись «180/200».
    text = re.sub(r"(?<=\d)\s*/\s*(?=\d)", "*", text)
    # Запятая после размера — разделитель текста, запятая внутри числа — десятичная.
    text = re.sub(r"[,.](?=\s|$)", " ", text)
    pairs = []
    for match, dimensions in compound_dimensions(text):
        if len(dimensions) != 2:
            if skip_overall:
                continue
            raise ValueError("Укажите размер спального места двумя числами, например 160*200 см.")
        values = sorted(dimensions.values())
        # В исходных описаниях единицы иногда опускают: 1800х2000.
        if all(value >= 900 for value in values) and not re.search(r"\b(?:см|м|cm)\b", match.group(), re.I):
            values = [value / 10 for value in values]
        pairs.append(tuple(values))
    return pairs


def mattress_size(product, description=""):
    sources = (description, str(product.get("Описание", "") or ""),
               str(product.get("Размер", "") or ""))
    explicit = []
    label = r"(?:спальн\w*\s+мест\w*|сп\.?\s*мест\w*|с\s*/\s*м|размер\w*\s+матрас\w*)"
    for source in sources:
        for match in re.finditer(label + r"\s*[:=–—-]?\s*([^\n;]*)", source, re.I):
            explicit.extend(_pairs(match[1], skip_overall=True))
    if explicit:
        pairs = explicit
    else:
        # У спальни «Размер» относится к шкафу. Берём только размеры явно названной кровати.
        pairs = []
        for source in sources[:2]:
            for match in re.finditer(r"\bкроват\w*[ \t:*=_–—-]*(?:\r?\n[ \t]*)?([^\n;]*)", source, re.I):
                # Размер в скобках относится к спальному месту, тройка после него — к габаритам.
                context = re.split(r"\b(?:габарит\w*|высот\w*|глубин\w*|шкаф\w*|тумб\w*|комод\w*|зеркал\w*|пуф\w*|трюмо)\b",
                                   match[1], maxsplit=1, flags=re.I)[0]
                pairs.extend(_pairs(context, skip_overall=True))
        category = " ".join(str(product.get("Категория", "")).casefold().split())
        if not pairs and CATEGORY_ALIASES.get(category, category) == "кровать":
            size = sources[2].strip()
            if size and size.casefold() not in {"nan", "none", "null", "—", "пусто"}:
                pairs = _pairs(size, skip_overall=True)
    unique = set(pairs)
    if len(unique) > 1:
        raise ValueError("Указаны разные размеры спального места. Оставьте один размер для подбора матраса.")
    size = next(iter(unique), (180, 200))
    if size not in MATTRESS_IDS:
        raise ValueError(f"Для спального места {size[0]:g}*{size[1]:g} нет настроенного простого матраса. "
                         "Уточните размер: 90*200, 120*200, 160*200 или 180*200 см.")
    return size


def mattress_wholesale(product, products, description=""):
    from services.product_parser import numeric_price

    size = mattress_size(product, description)
    identifier = MATTRESS_IDS[size]
    matches = [item for item in products if str(item.get("ID", "")).strip() == identifier]
    if len(matches) != 1:
        raise ValueError(f"Матрас {identifier}: товар отсутствует или ID повторяется. Проверьте каталог.")
    mattress = matches[0]
    category = str(mattress.get("Категория", "")).strip().casefold()
    subcategory = str(mattress.get("Подкатегория", "")).strip().casefold()
    if CATEGORY_ALIASES.get(category, category) != "матрас" or subcategory != "простой":
        raise ValueError(f"У {identifier} должны быть категория «Матрас» и подкатегория «Простой».")
    if set(_pairs(str(mattress.get("Размер", "")))) != {size}:
        raise ValueError(f"Размер матраса {identifier} должен быть {size[0]:g}*{size[1]:g} см. Проверьте каталог.")
    try:
        return numeric_price(mattress.get("Опт цена"))
    except ValueError:
        raise ValueError(f"У матраса {identifier} не заполнена или некорректна «Опт цена». Проверьте каталог.") from None
