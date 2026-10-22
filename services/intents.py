
from services.dictionaries import CATEGORY_ALIASES


def detect_intent(text):

    text = text.lower()

    # Поиск мебели
    for word in CATEGORY_ALIASES:

        if word in text:
            return "search"

    # Доставка
    if "доставка" in text:
        return "delivery"

    # Рассрочка
    if "рассрочка" in text:
        return "credit"

    # Менеджер
    if "менеджер" in text:
        return "manager"

    return "unknown"