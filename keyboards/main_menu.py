from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

from config import ITEM_MENU_SEARCH
from config import ITEM_MENU_CATALOG
from config import ITEM_MENU_DELIVERY
from config import ITEM_MENU_PAY
from config import ITEM_MENU_MANAGER
from config import ITEM_MENU_PHOTO_SEARCH


"""
РИСУЕТ КНОПКИ БОТА
"""


NAME_SEARCH = "🔎 Поиск по названию"
ID_SEARCH = "🔢 Поиск по ID"

photo_search_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=NAME_SEARCH), KeyboardButton(text=ID_SEARCH)],
        [KeyboardButton(text=ITEM_MENU_SEARCH), KeyboardButton(text=ITEM_MENU_PHOTO_SEARCH)],
        [KeyboardButton(text="🏠 Главное меню")],
    ],
    resize_keyboard=True,
    input_field_placeholder="Отправьте одну фотографию мебели",
)

name_search_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=NAME_SEARCH), KeyboardButton(text=ID_SEARCH)],
        [KeyboardButton(text=ITEM_MENU_SEARCH), KeyboardButton(text=ITEM_MENU_PHOTO_SEARCH)],
        [KeyboardButton(text="🏠 Главное меню")],
    ],
    resize_keyboard=True,
    input_field_placeholder="Введите название товара или модели",
)

id_search_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=NAME_SEARCH), KeyboardButton(text=ID_SEARCH)],
        [KeyboardButton(text=ITEM_MENU_SEARCH), KeyboardButton(text=ITEM_MENU_PHOTO_SEARCH)],
        [KeyboardButton(text="🏠 Главное меню")],
    ],
    resize_keyboard=True,
    input_field_placeholder="ID товаров через пробел или запятую",
)

main_menu=ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text = ITEM_MENU_SEARCH),
            KeyboardButton(text = ITEM_MENU_CATALOG)
         ],
        [KeyboardButton(text=NAME_SEARCH), KeyboardButton(text=ID_SEARCH)],
        [KeyboardButton(text=ITEM_MENU_PHOTO_SEARCH)],
        [
            KeyboardButton(text = ITEM_MENU_PAY),
            KeyboardButton(text = ITEM_MENU_DELIVERY),
        ],
        [
            KeyboardButton(text = ITEM_MENU_MANAGER)
        ]
    ],
    resize_keyboard = True,
    is_persistent = True,
    input_field_placeholder = f"Выберите <<{ITEM_MENU_SEARCH}>> и отправьте запрос"
)
