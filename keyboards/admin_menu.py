from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from .main_menu import CHECK_CATALOG, DIAGNOSTICS

NEW_ORDER = "➕ Новый заказ"
CUSTOMERS = "👥 Клиенты"
ORDERS = "📦 Заказы"
PAYMENTS = "💳 Оплаты"
OVERDUE = "⚠️ Просрочки"
DELIVERY = "🚚 Доставка"
EXIT_ADMIN = "↩️ Выйти из админки"
ADMIN_TITLE = "🛠 Админка Миц Мебель"
SECTIONS = frozenset((NEW_ORDER, CUSTOMERS, ORDERS, PAYMENTS, OVERDUE, DELIVERY))

admin_menu = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text=NEW_ORDER)],
    [KeyboardButton(text=CUSTOMERS), KeyboardButton(text=ORDERS)],
    [KeyboardButton(text=PAYMENTS), KeyboardButton(text=OVERDUE)],
    [KeyboardButton(text=DELIVERY)],
    [KeyboardButton(text=CHECK_CATALOG), KeyboardButton(text=DIAGNOSTICS)],
    [KeyboardButton(text=EXIT_ADMIN)],
], resize_keyboard=True, is_persistent=True, input_field_placeholder="Выберите действие в админке")
