import json
import math
from decimal import Decimal, InvalidOperation
from services.dimensions import parse_dimension_constraints, extract_dimension_values

from services.dictionaries import (
    CATEGORY_ALIASES,
    SUBCATEGORY_ALIASES,
    COLOR_ALIASES,
    MATERIAL_ALIASES,
)

from services.catalog import get_catalog
from services.colors import ANY_COLOR, normalize_colors, normalize_color_filter
import re
from services.llm import ask_llm
from services.mechanisms import (MECHANISM_RULES, extract_mechanism, normalize_mechanism,
                                 WITH_MECHANISM, NO_MECHANISM, ANY_MECHANISM)

#
# def find_subcategory_alias(text, category):
#     """
#     Ищет подкатегорию внутри выбранной категории.
#     """
#
#     if not category:
#         return None
#
#     category_key = str(category).strip().lower()
#
#     aliases = SUBCATEGORY_ALIASES.get(
#         category_key,
#         {}
#     )
#
#     for key, value in aliases.items():
#
#         if re.search(
#             rf"\b{re.escape(key)}\b",
#             text,
#             flags=re.IGNORECASE
#         ):
#             return value
#
#     return None


def find_alias(text, aliases):

    # \b означает границу слова (пробел, знак препинания, начало/конец строки)
    # flag=re.IGNORECASE отключает чувствительность к регистру
    for key, value in aliases.items():
        if re.search(rf"\b{key}\b", text, flags=re.IGNORECASE):
            return value

    return None


def find_color(text):
    """Ищет названия цветов в актуальном каталоге, затем синонимы."""
    def normalize(value):
        return normalize_colors(value).replace("ё", "е")

    text = normalize(text)
    for start, end, _ in _excluded_color_matches(text):
        text = text[:start] + (" " * (end - start)) + text[end:]
    if normalize_color_filter(text) == ANY_COLOR:
        return ANY_COLOR
    catalog = get_catalog()
    candidates = {}
    if catalog is not None and not catalog.empty and "Цвет" in catalog.columns:
        for value in catalog["Цвет"].dropna().astype(str):
            # Полное сочетание имеет приоритет над отдельным цветом.
            for color in [value, *value.split(",")]:
                color = normalize_colors(color)
                if color:
                    candidates.setdefault(normalize(color), color)

    for name in sorted(candidates, key=len, reverse=True):
        pattern = r"\s*,\s*".join(
            re.escape(part.strip()).replace(r"\ ", r"\s+")
            for part in name.split(",")
        )
        if re.search(rf"(?<!\w){pattern}(?!\w)", text):
            return candidates[name]

    color = normalize_colors(find_alias(text, COLOR_ALIASES))
    if color:
        return color
    if re.search(r"(?<!\w)(?:любой\s+цвет|цвет\s+любой)(?!\w)", text):
        return ANY_COLOR
    return None


def _excluded_color_matches(text):
    normalized_text = normalize_colors(text).replace("ё", "е")
    catalog = get_catalog()
    candidates = {normalize_colors(alias).replace("ё", "е"): normalize_colors(value).replace("ё", "е")
                  for alias, value in COLOR_ALIASES.items()}
    if catalog is not None and not catalog.empty and "Цвет" in catalog.columns:
        for value in catalog["Цвет"].dropna().astype(str):
            for color in (value, *value.split(",")):
                color = normalize_colors(color).replace("ё", "е")
                if color:
                    candidates.setdefault(color, color)

    alternatives = "|".join(
        r"[\W_]+".join(re.escape(part) for part in name.split())
        for name in sorted(candidates, key=len, reverse=True)
    )
    color_pattern = re.compile(rf"(?<!\w)(?P<color>{alternatives})(?!\w)", re.I)
    marker_pattern = re.compile(r"(?<!\w)(?:не|кроме)\s+", re.I)
    separator_pattern = re.compile(r"\s*(?:,|и)\s*", re.I)

    found = []
    for marker in marker_pattern.finditer(normalized_text):
        first = color_pattern.match(normalized_text, marker.end())
        if first is None:
            continue
        matches = [first]
        end = first.end()
        while separator := separator_pattern.match(normalized_text, end):
            next_color = color_pattern.match(normalized_text, separator.end())
            if next_color is None:
                break
            matches.append(next_color)
            end = next_color.end()
        if any(marker.start() < previous_end and end > previous_start
               for previous_start, previous_end, _ in found):
            continue
        for color_match in matches:
            alias = normalize_colors(color_match.group("color")).replace("ё", "е")
            canonical = candidates.get(alias, alias)
            found.append((marker.start(), end, canonical))
    return found


def find_excluded_colors(text):
    """Извлекает цвета, перед которыми в запросе стоят «не» или «кроме»."""
    found = []
    for _, _, color in _excluded_color_matches(text):
        if color not in found:
            found.append(color)
    return found


def find_subcategory(text, category):
    """
    Ищет подкатегорию.

    Приоритет:
    1. Словарь алиасов.
    2. Подкатегории из Google Sheets.
    """

    if not category:
        return None

    text = text.lower().replace("ё", "е")

    # ----------------------------------------
    # 1. Алиасы
    # ----------------------------------------

    category_norm = category.lower().replace("ё", "е")

    aliases = SUBCATEGORY_ALIASES.get(category_norm, {})

    # Сначала длинные фразы
    for alias, value in sorted(
        aliases.items(),
        key=lambda x: len(x[0]),
        reverse=True
    ):
        if alias in text:
            return value

    # ----------------------------------------
    # 2. Подкатегории из каталога
    # ----------------------------------------

    catalog = get_catalog()

    if (
        catalog is None
        or catalog.empty
        or "Категория" not in catalog.columns
        or "Подкатегория" not in catalog.columns
    ):
        return None

    category_norm = category.lower().replace("ё", "е")

    rows = catalog[
        catalog["Категория"]
        .fillna("")
        .astype(str)
        .str.lower()
        .str.replace("ё", "е", regex=False)
        == category_norm
    ]

    subcategories = (
        rows["Подкатегория"]
        .dropna()
        .astype(str)
        .str.strip()
        .unique()
    )

    # Длинные названия проверяем первыми
    subcategories = sorted(
        subcategories,
        key=len,
        reverse=True
    )

    endings = {
        "ой": ["ой", "ая"],
        "ый": ["ый", "ая"],
        "ий": ["ий", "яя"],
    }

    for sub in subcategories:

        sub_norm = sub.lower().replace("ё", "е")

        variants = [sub_norm]

        for end, forms in endings.items():
            if sub_norm.endswith(end):
                base = sub_norm[:-len(end)]
                variants = [base + form for form in forms]
                break

        for variant in variants:
            if re.search(
                    rf"\b{re.escape(variant)}\b",
                    text,
                    flags=re.IGNORECASE
            ):
                return sub

    return None



# ---------- ЦЕНА ----------
_PRICE_NUMBER = (
    r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+"
    r"|\d{1,3}(?:\.\d{3})+|\d+)(?:[.,]\d+)?"
)
_PRICE_UNIT = r"(?:тысяч[аи]?|тыс\.?|млн\.?|[кk])"

# Полное выражение «не дороже» не разбивается на отдельное «дороже».
_PRICE_MENTION = re.compile(
    rf"(?<!\w)(?P<marker>"
    rf"не\s+(?:дороже|дешевле|ниже|выше|менее|более)"
    rf"|минимум|максимум|макс\.?|дороже|дешевле|от|до)"
    rf"\s*(?P<number>{_PRICE_NUMBER})"
    rf"(?:\s*(?P<unit>{_PRICE_UNIT})(?!\w))?"
    rf"(?!\d|[.,]\d)",
    flags=re.IGNORECASE,
)
_MIN_PRICE_MARKERS = {
    "от", "минимум", "не дешевле", "не ниже", "не менее", "дороже",
}
_MAX_PRICE_MARKERS = {
    "до", "максимум", "макс", "не дороже", "не выше", "не более", "дешевле",
}
_LENGTH_TAIL = re.compile(
    r"^\s*(?:мм|см|м|метр(?:ов|ами|ах|ом|а|ы|е|у)?"
    r"|сантиметр(?:ов|а|ы)?|миллиметр(?:ов|а|ы)?)(?!\w)",
    flags=re.IGNORECASE,
)
_DIMENSION_TAIL = re.compile(r"^\s*(?:[xх×*]|на)\s*\d", re.IGNORECASE)
_CURRENCY_TAIL = re.compile(
    r"^(?:₽|(?:руб(?:лей|ля|ль)?\.?|р\.)(?!\w))",
    flags=re.IGNORECASE,
)
_RANGE_UPPER = re.compile(
    rf"^\s*до\s*(?P<number>{_PRICE_NUMBER})"
    rf"\s*(?P<unit>{_PRICE_UNIT})(?!\w)(?!\d|[.,]\d)",
    flags=re.IGNORECASE,
)


def _normalize_price_marker(marker):
    return re.sub(r"\s+", " ", marker.lower()).rstrip(".")


def _is_price_mention(text, match):
    tail = text[match.end():]
    if _LENGTH_TAIL.match(tail) or _DIMENSION_TAIL.match(tail):
        return False
    if tail and not tail[0].isspace():
        return bool(_CURRENCY_TAIL.match(tail) or re.match(r"[^\w\s]", tail))
    return True


def _parse_price_amount(number, unit=None):
    """Преобразует сумму; множитель относится только к этому числу."""
    number = re.sub(r"[ \u00a0\u202f]", "", number)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", number):
        number = number.replace(".", "")
    number = number.replace(",", ".")
    unit = (unit or "").lower().rstrip(".")
    if unit.startswith("тыс") or unit in {"к", "k"}:
        multiplier = 1000
    elif unit == "млн":
        multiplier = 1_000_000
    else:
        multiplier = 1
    try:
        amount = Decimal(number) * multiplier
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def extract_min_price(text):
    """Возвращает первую нижнюю границу цены или None."""
    _, text, _ = parse_dimension_constraints(text)
    for match in _PRICE_MENTION.finditer(text):
        marker = _normalize_price_marker(match.group("marker"))
        if marker not in _MIN_PRICE_MARKERS or not _is_price_mention(text, match):
            continue
        unit = match.group("unit")
        # Общая единица только для явного диапазона «от 20 до 30 тыс».
        if marker == "от" and unit is None:
            tail = text[match.end():]
            upper = _RANGE_UPPER.match(tail)
            if upper and _is_price_mention(tail, upper):
                unit = upper.group("unit")
        value = _parse_price_amount(match.group("number"), unit)
        if value is not None:
            return value
    return None


def extract_price(text):
    """Возвращает первую верхнюю границу цены или None."""
    _, text, _ = parse_dimension_constraints(text)
    for match in _PRICE_MENTION.finditer(text):
        marker = _normalize_price_marker(match.group("marker"))
        if marker not in _MAX_PRICE_MARKERS or not _is_price_mention(text, match):
            continue
        value = _parse_price_amount(match.group("number"), match.group("unit"))
        if value is not None:
            return value
    return None

# ---------------------------------------------------
# ИЗВЛЕЧЕНИЕ РАЗМЕРОВ
# ---------------------------------------------------

def extract_dimensions(text):
    """Размеры в сантиметрах: длина, ширина, высота, глубина."""
    return extract_dimension_values(text)

def need_llm(result):
    """
    Вызываем модель только если
    почти ничего не удалось определить локально.
    """

    filled = sum(
        [
            result["category"] is not None,
            result["color"] is not None,
            result["material"] is not None,
            result["max_price"] is not None,
            bool(result["width_cm"]),
            bool(result["length_cm"]),
            bool(result.get("mechanism")),
        ]
    )

    return filled < 2


def ask_llm_manager(user_promt):

    system_promt = "Ты менеджер мебельного магазина."

    promt = f'''
            Извлеки параметры из запроса: '{user_promt}'.

            Сформируй JSON-объект, содержащий только следующие ключи (если параметра нет, запиши в него пустую строку):
            - name (наименование товара, например: адмирал, светлана)
            - procreator (производитель товара, например: краснодар, ставрополь)
            - material (массив строк, например: ткань, дерево)
            - category (тип товара, например: диван, кухня, спальня)
            - sub_category (подкатегория товара, например: прямой, оттоманка, угловой)
            - price_min (минимальная цена числом)
            - price_max (максимальная цена числом)
            - colors (цвета товара массивом(их может быть несколько))
            - description (массив строк со всеми остальными характеристиками)
            - factory (Если фабрика не указана, не придумывай её и оставляй поле пустым)
            - mechanism (Подъемный, Еврософа, Дельфин / Выкатной, Тик-так / Пума, Без механизма)

            {MECHANISM_RULES}
            Для других категорий «с механизмом» без указания типа -> «с механизмом».
            Явное отсутствие требования к механизму -> «не важно».

            не добавляй в ответе слово JSON, Никакого текста вокруг JSON.
        '''

    result = ask_llm(system_promt, promt)

    if not result["success"]:
        return {}

    content = result.get("content")
    if not isinstance(content, str):
        return {}
    content = content.strip()
    if content.startswith("```") and content.endswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content, flags=re.IGNORECASE)[:-3].strip()
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}



# ---------------------------------------------------
# ГЛАВНАЯ ФУНКЦИЯ
# ---------------------------------------------------
def normalize_dimension_query(query, catalog):
    """Общая нормализация пары размеров с сохранением правил формы мебели."""
    query.pop("corner_size_mode", None)
    query.pop("exclude_corner", None)
    inferred = query.pop("inferred_subcategory", None)
    if inferred and query.get("sub_category") == inferred:
        query.pop("sub_category", None)
    layout = query.get("dimension_sides")
    pair = query.get("dimension_pair")
    fields = ("length_cm", "width_cm")
    if pair and (tuple(query.get(field) for field in fields) != tuple(pair[:2])
            or any(query.get(prefix + field) is not None for field in fields for prefix in ("min_", "max_"))):
        query.pop("dimension_pair", None)
        pair = None
    if layout is None and pair:
        layout = {"fields": fields, "unordered": True}
    if not layout or not layout.get("fields"):
        return query
    fields = tuple(field for field in fields if query.get(field) or any(
        query.get(prefix + field) is not None for prefix in ("min_", "max_")))
    if not fields:
        return query
    category = str(query.get("category") or "").strip().casefold().replace("ё", "е")
    subcategory = str(query.get("sub_category") or query.get("subcategory") or "").strip().casefold()
    is_corner = False
    if subcategory:
        if not re.search(r"\bуглов\w*\b|\bг[- ]образн\w*\b", subcategory):
            is_corner = False
        else:
            is_corner = True
    else:
        if len(fields) == 1:
            if category in ("кухня", "диван"):
                query["sub_category"] = "прямой"
                query["inferred_subcategory"] = "прямой"
            else:
                query["exclude_corner"] = True
            return query
        if not category:
            return query
        choices = list(SUBCATEGORY_ALIASES.get(category, {}).values())
        if catalog is not None and {"Категория", "Подкатегория"}.issubset(catalog.columns):
            rows = catalog[catalog["Категория"].astype(str).str.strip().str.casefold().str.replace("ё", "е") == category]
            choices.extend(rows["Подкатегория"].dropna().astype(str))
        corner = next((value for value in choices
                       if re.fullmatch(r"углов\w*|г[- ]образн\w*", str(value).strip(), re.I)), None)
        if corner is None:
            is_corner = False
        else:
            query["sub_category"] = corner
            query["inferred_subcategory"] = corner
            is_corner = True
    if is_corner:
        query["corner_size_mode"] = pair[2] if pair else "ranges"
    elif len(fields) == 2:
        exact = set((layout or {}).get("exact_fields", ()))
        query["corner_size_mode"] = pair[2] if pair else ("exact" if len(exact) == 2 else "ranges")
    return query


def normalize_corner_query(query, catalog):
    """Совместимость со старым именем; нормализует размеры всех категорий."""
    return normalize_dimension_query(query, catalog)


def parse_query(user_promt, *, allow_llm=True):
    """
    Преобразует свободный текст пользователя
    в параметры поиска.

    Явная подкатегория имеет приоритет. Для кухонь и диванов одна сторона
    определяет прямой тип, две — угловой. Остальное уточняется в диалоге.
    """

    # Позиции неоднозначных размеров относятся к исходному тексту, включая пробелы.
    user_promt = user_promt.lower()

    # ---------------------------------------------------
    # Размеры
    # ---------------------------------------------------

    dimension_params, remaining_text, dimension_issues = parse_dimension_constraints(user_promt, infer_sides=True)
    length, width, height, depth = extract_dimensions(remaining_text)

    # ---------------------------------------------------
    # Категория
    # ---------------------------------------------------

    category = find_alias(
        user_promt,
        CATEGORY_ALIASES
    )

    # ---------------------------------------------------
    # Подкатегория
    # ---------------------------------------------------

    sub_category = find_subcategory(
        user_promt,
        category
    )

    # ---------------------------------------------------
    # Цвет
    # ---------------------------------------------------

    color = find_color(user_promt)
    excluded_colors = find_excluded_colors(user_promt)

    # ---------------------------------------------------
    # Материал
    # ---------------------------------------------------

    material = find_alias(
        user_promt,
        MATERIAL_ALIASES
    )

    # ---------------------------------------------------
    # Результат
    # ---------------------------------------------------

    result = {
        "category": category,
        "sub_category": sub_category,
        "color": color,
        "exclude_colors": excluded_colors,
        "material": material,
        "mechanism": extract_mechanism(user_promt, category),
        "style": None,
        "room": None,
        "max_price": extract_price(remaining_text),
        "min_price": extract_min_price(remaining_text),
        "width_cm": width,
        "depth_cm": depth,
        "length_cm": length,
        "height_cm": height,
    }

    result.update(dimension_params)
    if dimension_issues:
        result["dimension_issues"] = dimension_issues

    # ---------------------------------------------------
    # ВАЖНО
    # ---------------------------------------------------
    # Не вызываем LLM для одного слова/выбора категории.
    #
    # Иначе запрос "диван" может превратиться в:
    #
    # category = диван
    # sub_category = ...
    #
    # и бот пропустит вопросы.
    #
    # LLM имеет смысл подключать только для
    # полноценного свободного запроса.
    # ---------------------------------------------------

    words = user_promt.split()

    missing_mechanism = result["mechanism"] in (None, WITH_MECHANISM) and bool(
        re.search(r"\bмеханизм\w*\b", user_promt)
    )
    if allow_llm and len(words) >= 3 and not dimension_issues and (
        (not dimension_params and need_llm(result)) or missing_mechanism
    ):

        llm_result = ask_llm_manager(
            user_promt
        )

        for key, value in llm_result.items():

            if value in (None, ""):
                continue

            # Не позволяем LLM самостоятельно
            # заполнять подкатегорию во время диалога.
            if key == "sub_category":
                continue

            if key == "colors":
                key = "color"
            if key == "color" and result.get("exclude_colors"):
                continue
            key = {"price_min": "min_price", "price_max": "max_price"}.get(key, key)
            if key == "mechanism":
                if isinstance(value, str) and result[key] in (None, "", WITH_MECHANISM):
                    mechanism = normalize_mechanism(value, result.get("category"))
                    if mechanism and not (result[key] == WITH_MECHANISM
                                          and mechanism in (NO_MECHANISM, ANY_MECHANISM)):
                        result[key] = mechanism
                continue
            if key not in result or result[key] not in (None, "", 0):
                continue
            if dimension_params and key in ("length_cm", "width_cm", "height_cm", "depth_cm"):
                continue
            if key in ("min_price", "max_price", "length_cm", "width_cm", "height_cm", "depth_cm"):
                if isinstance(value, bool):
                    continue
                try:
                    value = float(value)
                except (ValueError, TypeError, OverflowError):
                    continue
                if not math.isfinite(value) or value < 0:
                    continue
            else:
                if isinstance(value, list):
                    value = next((item.strip() for item in value if isinstance(item, str) and item.strip()), "")
                if not isinstance(value, str):
                    continue
                value = value.strip()
            if value != "":
                result[key] = value

    result["mechanism"] = normalize_mechanism(result.get("mechanism"), result.get("category"))
    result["color"] = normalize_color_filter(result.get("color")) or None
    if not dimension_issues and "dimension_sides" in result:
        normalize_dimension_query(result, get_catalog())
    print("🧠 РАСПОЗНАННЫЙ ЗАПРОС:")
    print(result)

    return result


