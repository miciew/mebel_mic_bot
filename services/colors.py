"""Общий формат цветов: нижний регистр, единые пробелы и запятые."""

ANY_COLOR = "любой"


def normalize_colors(value):
    if value is None:
        return ""
    text = str(value).strip()
    if text.casefold() in ("nan", "none", "null", "<na>"):
        return ""
    colors = (" ".join(item.lower().split()) for item in text.split(","))
    return ", ".join(dict.fromkeys(item for item in colors if item))


def normalize_color_filter(value):
    """Ответ клиента; специальное значение не меняет цвета самих товаров."""
    text = normalize_colors(value)
    return ANY_COLOR if text in (ANY_COLOR, "любой цвет", "цвет любой") else text
