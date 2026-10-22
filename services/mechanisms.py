"""Одно поле механизма для поиска, ввода товара и ручных правок."""
import re

from services.dictionaries import CATEGORY_ALIASES, MECHANISM_ALIASES

NO_MECHANISM = "Без механизма"
ANY_MECHANISM = "не важно"
WITH_MECHANISM = "с механизмом"

MECHANISM_RULES = """
Механизм возвращай одной строкой, не массивом.
Значения: Подъемный; Еврософа; Дельфин / Выкатной; Тик-так / Пума; Без механизма.
«дельфин» и «выкатной» -> «Дельфин / Выкатной»;
«тик-так» и «пума» -> «Тик-так / Пума».
Для категорий «спальня» и «кровать» фразы «с механизмом», «есть механизм»
означают «Подъемный». Фраза «без механизма» означает «Без механизма».
Если механизм не указан, верни пустую строку. Не считай отсутствие информации
отсутствием механизма и не придумывай тип по названию модели мебели.
"""


def key(value):
    text = " ".join(str(value or "").casefold().replace("ё", "е").split())
    return re.sub(r"\s*/\s*", " / ", text).strip('«»"')


def is_bed(category):
    category = key(category)
    return CATEGORY_ALIASES.get(category, category) in ("кровать", "спальня")


_WITHOUT = re.compile(
    r"\b(?:без\s+(?:подъемного\s+)?механизм\w*|"
    r"механизм\w*\s*[:—-]?\s*(?:нет|отсутствует))\b"
)
_WITH = re.compile(r"\b(?:с\s+(?:подъемным\s+)?механизм\w*|есть\s+механизм\w*)\b")
_ANY = re.compile(r"\b(?:любой\s+механизм|механизм\s+(?:не\s*важен|не\s*важно|любой))\b")


def extract_mechanism(text, category=None):
    """Из свободного запроса извлекаем только явные характеристики."""
    text = key(text)
    if _WITHOUT.search(text):
        return NO_MECHANISM
    if _ANY.search(text):
        return ANY_MECHANISM
    for alias, value in sorted(MECHANISM_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text):
            return value
    if _WITH.search(text):
        return "Подъемный" if is_bed(category) else WITH_MECHANISM
    return None


def normalize_mechanism(value, category=None):
    """Канонизация значения поля; неизвестные реальные названия не теряем."""
    if not isinstance(value, str):
        return None
    normalized = key(value)
    if normalized in ("", "nan", "none", "null", "неизвестно", "не указан", "не указано"):
        return None
    if normalized in ("не важно", "неважно", "любой", "не имеет значения"):
        return ANY_MECHANISM
    if normalized in ("нет", "отсутствует"):
        return NO_MECHANISM
    if normalized in ("да", "есть", "с механизмом", "есть механизм"):
        return "Подъемный" if is_bed(category) else WITH_MECHANISM
    return MECHANISM_ALIASES.get(normalized) or extract_mechanism(value, category) or value.strip()


def product_mechanism(value, category=None):
    result = normalize_mechanism(value, category)
    if result in (ANY_MECHANISM, WITH_MECHANISM):
        raise ValueError("Укажите конкретный механизм товара или «Без механизма».")
    return result or ""


def mechanism_matches(value, requested, category=None):
    wanted = normalize_mechanism(requested, category)
    if wanted in (None, ANY_MECHANISM):
        return True
    actual = normalize_mechanism(value, category)
    if wanted == WITH_MECHANISM:
        return actual not in (None, ANY_MECHANISM, WITH_MECHANISM, NO_MECHANISM)
    return actual is not None and key(actual) == key(wanted)
