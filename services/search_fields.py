"""Границы явно названных полей до поиска модели; сохраняет исходные позиции и размеры."""
from dataclasses import dataclass
import re

from services.dictionaries import SEARCH_FIELD_ALIASES


def phrase_pattern(value):
    return r"[\W_]+".join(re.escape(word).replace("е", "[её]") for word in value.casefold().replace("ё", "е").split())


_LABELS = "|".join(phrase_pattern(label) for label in sorted(SEARCH_FIELD_ALIASES, key=len, reverse=True))
_MARKER = re.compile(rf"(?<!\w)(?P<label>{_LABELS})(?:\s*[:=]\s*|\s+)(?![:=])", re.I)
_QUOTES = re.compile(r'«[^»]*»|"[^"\n]*"|\'[^\'\n]*\'')


@dataclass(frozen=True)
class SearchField:
    key: str
    label: str
    value: str
    start: int
    end: int
    value_start: int


def extract_search_fields(text, *, origin_aliases=(), trailing_aliases=()):
    quotes = list(_QUOTES.finditer(text))
    markers = [match for match in _MARKER.finditer(text)
               if not any(quote.start() <= match.start() < quote.end() for quote in quotes)]
    result = []
    for index, marker in enumerate(markers):
        label = " ".join(re.findall(r"[^\W_]+", marker["label"].casefold().replace("ё", "е")))
        key = SEARCH_FIELD_ALIASES[label]
        start = marker.end()
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        delimiter = re.search(r"[;\n]", text[start:end])
        if delimiter:
            end = start + delimiter.start()
        quote = next((quote for quote in quotes if quote.start() == start), None)
        if quote and quote.end() <= end:
            end = quote.end()
            value = quote[0][1:-1].strip()
        else:
            if key not in ("budget", "dimensions", "length_cm", "width_cm", "height_cm", "depth_cm"):
                budget = re.search(r"(?<!\w)(?:до|от|не\s+(?:дороже|дешевле|более|менее)|минимум|максимум)\s*\d",
                                   text[start:end], re.I)
                if budget and budget.start() > 0:
                    end = start + budget.start()
            # Сохраняем свободное продолжение старых запросов «фабрика Фараон Аделина».
            # Полное известное название имеет приоритет над словами его состава.
            if key == "factory":
                raw = text[start:end]
                known_end = max((match.end() for alias in origin_aliases
                                 if (match := re.match(rf"{phrase_pattern(alias)}(?!\w)", raw, re.I))), default=0)
                if known_end:
                    boundaries = [match.start() for alias in trailing_aliases
                                  for match in re.finditer(rf"(?<!\w){phrase_pattern(alias)}(?!\w)", raw, re.I)
                                  if match.start() >= known_end]
                    if boundaries:
                        end = start + min(boundaries)
            value = text[start:end].strip(" \t\r\n,;.!?")
        result.append(SearchField(key, marker["label"], value, marker.start(), end, start))
    return result


def mask_search_fields(text, fields):
    remaining = list(text)
    for field in fields:
        remaining[field.start:field.end] = " " * (field.end - field.start)
    return "".join(remaining)
