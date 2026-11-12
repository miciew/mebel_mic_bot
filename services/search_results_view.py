"""Компактная страница поисковой выдачи без отправки медиа."""
import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.colors import normalize_colors
from services.formatter import _get, _format_price, get_product_id, get_product_name

PAGE_SIZE = 10


def compact_product(product, index):
    def clean(value):
        return re.sub(r"\s+", " ", str(value)).strip()[:180]

    category = _get(product, "Категория")
    name = get_product_name(product)
    title = name if not category or name.casefold().startswith(category.casefold()) else f"{category.capitalize()} {name}"
    size = _get(product, "Размер")
    if size:
        size = re.sub(r"\s*см\.?$", "", size, flags=re.IGNORECASE) + " см"
    price = _format_price(_get(product, "Цена"))
    if price.endswith(" руб"):
        price = price[:-4] + " ₽"
    fields = (get_product_id(product), title, normalize_colors(_get(product, "Цвет")), size, price)
    line = f"{index + 1}] " + " · ".join(clean(value) for value in fields if value)
    if len(line.encode("utf-16-le")) > 600:
        line = line.encode("utf-16-le")[:594].decode("utf-16-le", errors="ignore") + "…"
    return line


def list_page(products, page):
    pages = max(1, (len(products) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * PAGE_SIZE
    indices = list(range(start, min(start + PAGE_SIZE, len(products))))
    text = f"📋 Найдено товаров: {len(products)} · Страница {page + 1}/{pages}\n\n"
    text += "\n".join(compact_product(products[index], index) for index in indices)
    text += "\n\nВыберите номер товара, чтобы открыть альбом."

    def button(label, action, value):
        return InlineKeyboardButton(text=label, callback_data=f"results:{action}:{value}")

    rows = [[button(str(index + 1), "open", index) for index in indices[offset:offset + 5]]
            for offset in range(0, len(indices), 5)]
    navigation = []
    if page:
        navigation.append(button("⬅️ Назад", "page", page - 1))
    if page + 1 < pages:
        navigation.append(button("Далее ➡️", "page", page + 1))
    if navigation:
        rows.append(navigation)
    rows.append([button("🖼 Карточки", "cards", start)])
    from services.model_groups import group_models
    if any(len(group.indices) > 1 for group in group_models(products)):
        rows.append([InlineKeyboardButton(text="🧩 По моделям", callback_data="models:page:0")])
    rows.append([InlineKeyboardButton(text="🔄 Новый поиск", callback_data="product:new_search"),
                 InlineKeyboardButton(text="🏠 Главное меню", callback_data="product:menu")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows), page
