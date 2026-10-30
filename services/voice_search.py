"""Подготовка только распознанной речи; общий текстовый поиск не изменяется."""
import re

from services.dictionaries import COLOR_ALIASES
from services.product_parser import numeric_price


def normalize_spoken_search(text, catalog=None):
    # Слитная подпись исправляется только перед известным цветом, не в названиях моделей.
    colors = set(COLOR_ALIASES) | {"хаки"}
    if catalog is not None and "Цвет" in catalog:
        colors.update(" ".join(color.casefold().split())
                      for value in catalog["Цвет"].dropna().astype(str)
                      for color in value.split(",") if color.strip())
    alternatives = "|".join(re.escape(color) for color in sorted(colors, key=len, reverse=True))
    text = re.sub(rf"(?<!\w)(цвет(?:а|ом)?)(?=(?:{alternatives})(?!\w))", r"\1 ", text, flags=re.I)
    text = re.sub(r"(?<!\w)(до|от)(?=\d)", r"\1 ", text, flags=re.I)

    # Число передаём в поиск уже в рублях, чтобы «тысяч» не превратилось в остаток модели.
    def money(match):
        return str(numeric_price(match[1] + " тыс"))
    text = re.sub(r"(?<![\w.,])((?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[.,]\d{1,2})?)"
                  r"\s*(?:тысяч(?:а|и|у)?|тыс\.?|[кk])(?!\w)",
                  money, text, flags=re.I)
    # Whisper может расставлять точки между характеристиками; десятичные точки сохраняем.
    text = re.sub(r"(?<!\d)\.|\.(?!\d)|[!?;:]", " ", text)
    return " ".join(text.split())
