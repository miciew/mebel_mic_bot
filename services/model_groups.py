"""Группы моделей внутри уже отфильтрованной и ограниченной выдачи."""
from dataclasses import dataclass, field
import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.dictionaries import CATEGORY_ALIASES
from services.formatter import _get, _format_price
from services.product_parser import numeric_price
from services.search_results_view import PAGE_SIZE, compact_product


@dataclass
class ModelGroup:
    name: str
    category: str
    factory: str
    indices: list = field(default_factory=list)
    prices: list = field(default_factory=list)

    @property
    def title(self):
        title = self.name or "Модель не указана"
        if self.category and not title.casefold().startswith(self.category.casefold()):
            title = f"{self.category.capitalize()} {title}"
        return title + (f" ({self.factory})" if self.factory else "")


def _key(value):
    return " ".join(value.casefold().replace("ё", "е").strip('«»“”"').split())


def group_models(products):
    groups = {}
    for index, product in enumerate(products):
        name = _get(product, "Название", "Наименование", "name")
        category = _get(product, "Категория")
        category_key = CATEGORY_ALIASES.get(_key(category), _key(category))
        factory = _get(product, "Фабрика", "Производитель")
        # Без названия не угадываем модель по категории или другим характеристикам.
        key = (category_key, _key(name), _key(factory)) if name else ("unnamed", index)
        group = groups.setdefault(key, ModelGroup(name, category, factory))
        group.indices.append(index)
        try:
            group.prices.append(numeric_price(product.get("Цена")))
        except (ValueError, TypeError):
            pass
    return list(groups.values())


def _short(text, units=300):
    text = re.sub(r"\s+", " ", text).strip()
    encoded = text.encode("utf-16-le")
    return text if len(encoded) <= units * 2 else encoded[:(units - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def _count(count):
    ending = "вариантов" if 11 <= count % 100 <= 14 else (
        "вариант" if count % 10 == 1 else "варианта" if count % 10 in (2, 3, 4) else "вариантов")
    return f"{count} {ending}"


def button(text, action, value):
    return InlineKeyboardButton(text=text, callback_data=f"models:{action}:{value}")


def models_page(products, page=0):
    groups = group_models(products)
    pages = max(1, (len(groups) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * PAGE_SIZE
    lines = [f"🧩 Моделей: {len(groups)} · Товаров в выдаче: {len(products)}",
             f"Страница {page + 1}/{pages}", ""]
    rows = []
    for index in range(start, min(start + PAGE_SIZE, len(groups))):
        group = groups[index]
        price = "от " + _format_price(min(group.prices)).removesuffix(" руб") + " ₽" if group.prices else "цена уточняется"
        lines.append(_short(f"{index + 1}] {_short(group.title, 200)} · {_count(len(group.indices))} · {price}"))
    indices = list(range(start, min(start + PAGE_SIZE, len(groups))))
    for offset in range(0, len(indices), 5):
        rows.append([InlineKeyboardButton(text=str(index + 1), callback_data=f"models:group:{index}:0")
                     for index in indices[offset:offset + 5]])
    navigation = []
    if page:
        navigation.append(button("⬅️ Назад", "page", page - 1))
    if page + 1 < pages:
        navigation.append(button("Далее ➡️", "page", page + 1))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="📋 Все товары", callback_data="results:list:0"),
                 InlineKeyboardButton(text="🖼 Карточки", callback_data="results:cards:0")])
    rows.append([InlineKeyboardButton(text="🔄 Новый поиск", callback_data="product:new_search"),
                 InlineKeyboardButton(text="🏠 Главное меню", callback_data="product:menu")])
    lines.extend(["", "Выберите модель, чтобы посмотреть её варианты.",
                  "Количество и цены относятся к товарам текущей выдачи."])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def variants_page(products, group_index, page=0):
    group = group_models(products)[group_index]
    pages = max(1, (len(group.indices) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * PAGE_SIZE
    lines = [_short(f"🧩 {group.title}"), f"{_count(len(group.indices))} · Страница {page + 1}/{pages}", ""]
    selected = group.indices[start:start + PAGE_SIZE]
    lines.extend(compact_product(products[index], start + offset) for offset, index in enumerate(selected))
    rows = [[button(str(start + offset + 1), "card", index)
             for offset, index in list(enumerate(selected))[chunk:chunk + 5]]
            for chunk in range(0, len(selected), 5)]
    navigation = []
    for label, target in (("⬅️ Назад", page - 1), ("Далее ➡️", page + 1)):
        if 0 <= target < pages:
            navigation.append(InlineKeyboardButton(text=label, callback_data=f"models:group:{group_index}:{target}"))
    if navigation:
        rows.append(navigation)
    rows.append([button("↩️ К моделям", "page", group_index // PAGE_SIZE)])
    lines.extend(["", "Выберите вариант, чтобы открыть его альбом."])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)
