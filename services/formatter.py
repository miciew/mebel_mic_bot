from html import escape
import math
import re
from config import is_admin
from services.card_settings import field_key, get_card_settings
from services.colors import normalize_colors

def _get(product, *names, default=""):

    for name in names:

        try:

            if hasattr(product, "index"):

                if name not in product.index:
                    continue

                value = product[name]

            else:

                if name not in product:
                    continue

                value = product[name]

        except Exception:
            continue

        if value is None:
            continue

        text = str(value).strip()

        if text and text.lower() not in (
            "nan",
            "none",
            "null"
        ):

            return text

    return default

def _format_price(value):
    """
    Форматирует цену товара в рублях.

    Примеры:
    45900        -> 45 900 руб
    45900.0      -> 45 900 руб
    "45 900"     -> 45 900 руб
    "45.900"     -> 45 900 руб
    "45,900"     -> 45 900 руб
    "45 900 ₽"   -> 45 900 руб
    "р.45 900"   -> 45 900 руб
    """

    if value is None:
        return ""

    text = str(value).strip()

    if not text or text.lower() in (
        "nan",
        "none",
        "null"
    ):
        return ""

    # Валюта может стоять до или после суммы в формате Google Sheets.
    text = re.sub(
        r"^(?:₽|руб\.?|р\.)\s*|\s*(?:₽|руб\.?|р\.)$",
        "",
        text,
        flags=re.IGNORECASE,
    )

    # В денежном формате встречаются обычные, неразрывные и узкие пробелы.
    text = re.sub(r"\s+", "", text)

    try:
        # Если есть и точка, и запятая,
        # считаем последний разделитель десятичным.
        if "." in text and "," in text:

            if text.rfind(",") > text.rfind("."):
                text = text.replace(".", "")
                text = text.replace(",", ".")
            else:
                text = text.replace(",", "")

        # Только точка
        elif "." in text:

            parts = text.split(".")

            # 45.900 -> 45900
            # 45.900.000 -> 45900000
            if (
                len(parts) > 1
                and all(part.isdigit() for part in parts)
                and all(len(part) == 3 for part in parts[1:])
            ):
                text = "".join(parts)

            else:
                # 45900.50 -> 45900.50
                number = float(text)
                text = str(round(number))

        # Только запятая
        elif "," in text:

            parts = text.split(",")

            # 45,900 -> 45900
            if (
                len(parts) > 1
                and all(part.isdigit() for part in parts)
                and all(len(part) == 3 for part in parts[1:])
            ):
                text = "".join(parts)

            else:
                # 45900,50 -> 45900.50
                text = text.replace(",", ".")

        number = float(text)
        if not math.isfinite(number):
            return ""
        number = round(number)

        return f"{number:,}".replace(",", " ") + " руб"

    except (ValueError, TypeError, OverflowError):

        return str(value)




def _is_true(value):
    """
    Проверяет значения типа:
    Да / true / 1 / yes
    """

    return str(value).strip().lower() in (
        "да",
        "true",
        "1",
        "yes",
        "y",
    )


def get_product_id(product):
    """
    Получает стабильный идентификатор товара.
    """

    return _get(
        product,
        "ID",
        "id",
        "Артикул",
        "article",
        default=""
    )


def get_product_name(product):
    return _get(
        product,
        "Название",
        "Наименование",
        "name",
        default="Мебель"
    )


def get_product_photo(product):
    return _get(
        product,
        "Фото",
        "Фото URL",
        "photo",
        "image",
        "image_url",
        default=""
    )


def format_search_summary(query, count):
    """Показывает клиенту условия из первоначального запроса и ответов."""
    if count % 10 == 1 and count % 100 != 11:
        ending = "подходящий вариант"
    elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        ending = "подходящих варианта"
    else:
        ending = "подходящих вариантов"

    heading = "По выбранным условиям товаров не найдено." if count == 0 else f"🔎 Нашёл {count} {ending}."
    lines = [heading, "", "Ваш запрос:"]
    if query.get("similar_mode"):
        method = {"visual": "похожие внешне", "sizes": "близкие по размерам", "cheaper": "дешевле"}.get(query["similar_mode"], "похожие товары")
        lines = [f"Похожие товары для «{query.get('similar_title', '')[:200]}»: {method}.", heading, "", "Условия подбора:"]
        if query.get("similar_mode") == "cheaper":
            lines.append(f"• Цена строго ниже {query['similar_price_ceiling']:g} ₽")
    if query.get("photo"):
        lines.append("• По фотографии: похожая мебель")
    if query.get("ids"):
        lines.append("• ID: " + ", ".join(query["ids"]))
    for field, label in (
        ("name", "Модель"),
        ("factory", "Фабрика / производитель"),
        ("category", "Категория"),
        ("sub_category", "Тип"),
        ("color", "Цвет"),
        ("material", "Материал"),
        ("mechanism", "Механизм"),
        ("style", "Стиль"),
        ("room", "Комната"),
    ):
        value = query.get(field)
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value if item)
        if value:
            lines.append(f"• {label}: {value}")
    excluded_colors = query.get("exclude_colors")
    if isinstance(excluded_colors, str):
        excluded_colors = [excluded_colors]
    if excluded_colors:
        lines.append("• Исключить цвет: " + ", ".join(str(item) for item in excluded_colors if item))
    excluded_models = query.get("exclude_models")
    if isinstance(excluded_models, str):
        excluded_models = [excluded_models]
    if excluded_models:
        lines.append("• Исключить модель: " + ", ".join(str(item) for item in excluded_models if item))
    if query.get("exclude_corner") and not query.get("sub_category"):
        lines.append("• Тип: не угловой")
    if query.get("availability") in ("Да", "Нет"):
        lines.append("• Наличие: " + ("в наличии" if query["availability"] == "Да" else "нет в наличии"))
    from services.search_sorting import SORT_OPTIONS
    if query.get("sort") in SORT_OPTIONS:
        lines.append("• Сортировка: " + SORT_OPTIONS[query["sort"]].lower())

    def number(value):
        try:
            return format(float(value), ",.10f").rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")
        except (ValueError, TypeError):
            return str(value)

    minimum = query.get("min_price")
    maximum = query.get("max_price")
    bounds = []
    if minimum not in (None, ""):
        bounds.append(f"от {number(minimum)}")
    if maximum not in (None, ""):
        bounds.append(f"до {number(maximum)}")
    if bounds:
        lines.append(f"• Бюджет: {' '.join(bounds)} ₽")

    corner_mode = query.get("corner_size_mode")
    if corner_mode in ("exact", "max", "ranges"):
        def side(field):
            minimum, maximum = query.get("min_" + field), query.get("max_" + field)
            value = query.get(field)
            if corner_mode == "exact" or field in (query.get("dimension_sides") or {}).get("exact_fields", ()):
                return number(value)
            if minimum is not None or maximum is not None:
                return " ".join(part for part in (
                    f"от {number(minimum)}" if minimum is not None else "",
                    f"до {number(maximum)}" if maximum is not None else "",
                ) if part)
            return f"до {number(value)}" if value else "не указана"
        sides = f"{side('length_cm')} × {side('width_cm')}"
        if re.search(r"\bуглов\w*\b|\bг[- ]образн\w*\b", str(query.get("sub_category") or ""), re.I):
            lines.append(f"• Стороны угла: {sides} см")
        else:
            lines.append(f"• Размер: {sides} см")

    for field, label in (
        ("length_cm", "Длина"),
        ("width_cm", "Ширина"),
        ("height_cm", "Высота"),
        ("depth_cm", "Глубина"),
    ):
        if corner_mode in ("exact", "max", "ranges") and field in ("length_cm", "width_cm"):
            continue
        value = query.get(field)
        minimum = query.get("min_" + field)
        maximum = query.get("max_" + field)
        bounds = []
        if minimum is not None:
            bounds.append(f"от {number(minimum)}")
        if maximum is not None:
            bounds.append(f"до {number(maximum)}")
        if bounds:
            lines.append(f"• {label}: {' '.join(bounds)} см")
        elif value not in (None, "", 0):
            lines.append(f"• {label}: до {number(value)} см")

    if len(lines) == 3:
        lines.append("Без дополнительных условий.")
    return "\n".join(lines)


# Без настроек показываем только известные клиентские поля.
_FALLBACK_SUMMARY = (
    "Название", "ID", "Категория", "Подкатегория", "Фабрика", "Цвет",
    "Размер", "Материал", "Цена", "Наличие", "Сроки доставки",
)
_FALLBACK_DETAILS = _FALLBACK_SUMMARY + (
    "Механизм", "Стиль", "Описание", "Ширина", "Высота", "Глубина", "Длина",
)
_ALWAYS_PRIVATE = {"опт цена", "публиковать в канал"}


def _field_value(product, field):
    key = field_key(field)
    for name, value in product.items():
        if field_key(name) == key:
            text = _get({"value": value}, "value")
            if text:
                return text
    return ""


def _render_field(field, value):
    key = field_key(field)
    if key == "цвет":
        value = normalize_colors(value)
        if not value:
            return ""
    if key in ("цена", "опт цена"):
        value = _format_price(value)
        if not value:
            return ""
        if key == "цена":
            return f"💰 <b>{escape(value)}</b>"
    if key == "название":
        return f"<b>{escape(field)}:</b> {escape(value)}"
    if key == "описание":
        return f"<b>{escape(field)}:</b>\n{escape(value)}"
    if key == "размер":
        value = re.sub(r"\s*см\.?$", "", value, flags=re.IGNORECASE) + " см"
    if key == "наличие":
        if _is_true(value):
            return "✅ В наличии"
        if value.casefold() in ("нет", "false", "0"):
            return "❌ Нет в наличии"
    label = "Артикул" if key == "id" else field
    return f"<b>{escape(label)}:</b> {escape(value)}"


def _format_card(product, *, details, viewer_id):
    settings = get_card_settings()
    admin = viewer_id is not None and is_admin(viewer_id)
    if settings is None:
        fields = _FALLBACK_DETAILS if details else _FALLBACK_SUMMARY
        admin_fields = ("Опт цена", "Публиковать в канал")
    else:
        fields = settings.details if details else settings.summary
        admin_fields = settings.admin
    private = _ALWAYS_PRIVATE | {field_key(field) for field in admin_fields}
    # Поля из списка администратора всегда добавляются после клиентских.
    fields = tuple(field for field in fields if field_key(field) not in private)
    if admin:
        fields += tuple(admin_fields)
    if not details:
        fields = sorted(fields, key=lambda field: {"id": 0, "название": 1}.get(field_key(field), 2))
    result, seen = [], set()
    separate_after = False
    for field in fields:
        key = field_key(field)
        if key in seen:
            continue
        seen.add(key)
        value = _field_value(product, field)
        if settings is None:
            if key == "фабрика" and not value:
                value = _get(product, "Производитель")
            if key == "сроки доставки" and not value:
                value = "уточните у менеджера"
        if value:
            if key == "id" and not details and not value.startswith("#"):
                value = "#" + value
            rendered = _render_field(field, value)
            if rendered:
                price = key == "цена"
                if result and (price or separate_after):
                    result.append("")
                result.append(rendered)
                separate_after = price or (key == "id" and not details)
    return "\n".join(result) or "Информация о товаре уточняется."


def format_product(product, *, viewer_id=None):
    """Карточка в результатах поиска; viewer_id передаётся только для личного чата."""
    return _format_card(product, details=False, viewer_id=viewer_id)


def format_product_details(product, *, viewer_id=None):
    """Независимый список полей для кнопки «Подробнее»."""
    return _format_card(product, details=True, viewer_id=viewer_id)
