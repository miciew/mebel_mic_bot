from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from .main_menu import CHECK_CATALOG, DIAGNOSTICS, FAVORITES
from config import ITEM_MENU_SEARCH

NEW_ORDER = "➕ Новый заказ"
CUSTOMERS = "👥 Клиенты"
ORDERS = "📦 Заказы"
PAYMENTS = "💳 Оплаты"
OVERDUE = "⚠️ Просрочки"
DELIVERY = "🚚 Доставка"
EXIT_ADMIN = "↩️ Выйти из админки"
ADMIN_TITLE = "🛠 Админка Миц Мебель\n\n⏳ — раздел пока недоступен."
UNAVAILABLE = {label: label + " ⏳" for label in (PAYMENTS, OVERDUE, DELIVERY)}
SECTIONS = frozenset((NEW_ORDER, CUSTOMERS, ORDERS, PAYMENTS, OVERDUE, DELIVERY, *UNAVAILABLE.values()))

admin_menu = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text=NEW_ORDER)],
    [KeyboardButton(text=ITEM_MENU_SEARCH)],
    [KeyboardButton(text=CUSTOMERS), KeyboardButton(text=ORDERS)],
    [KeyboardButton(text=UNAVAILABLE[PAYMENTS]), KeyboardButton(text=UNAVAILABLE[OVERDUE])],
    [KeyboardButton(text=UNAVAILABLE[DELIVERY])],
    [KeyboardButton(text=FAVORITES)],
    [KeyboardButton(text=CHECK_CATALOG), KeyboardButton(text=DIAGNOSTICS)],
    [KeyboardButton(text=EXIT_ADMIN)],
], resize_keyboard=True, is_persistent=True, input_field_placeholder="Выберите действие в админке")
