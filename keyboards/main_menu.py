from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

from config import ITEM_MENU_SEARCH
from config import ITEM_MENU_CATALOG
from config import ITEM_MENU_DELIVERY
from config import ITEM_MENU_PAY
from config import ITEM_MENU_MANAGER
from config import ITEM_MENU_PHOTO_SEARCH
from config import is_admin


"""
РИСУЕТ КНОПКИ БОТА
"""


NAME_SEARCH = "🔎 Поиск по названию"
ID_SEARCH = "🔢 Поиск по ID"
SHOW_RESULTS = "📋 Показать варианты"
NEW_SEARCH = "🔄 Новый поиск"
FAVORITES = "⭐ Избранное"
CHECK_CATALOG = "🧹 Проверка каталога"
DIAGNOSTICS = "🩺 Диагностика бота"
FAVORITE_NOTIFICATIONS = "🔔 Уведомления избранного"
SHARE_COLLECTION = "🔗 Поделиться подборкой"
MY_COLLECTIONS = "📁 Мои подборки"
CLEAR_FAVORITES = "Очистить избранное"
LEGACY_REFINE_SEARCH = "⚙️ Уточнить поиск"
REFINE_SEARCH = "⚙️ Изменить поиск"
REFINE_SEARCH_ALIASES = (REFINE_SEARCH, LEGACY_REFINE_SEARCH, "⚙️ Изменить поиска")
ADMIN = "🛠 Админка"

search_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=SHOW_RESULTS)],
        [KeyboardButton(text=REFINE_SEARCH), KeyboardButton(text=NEW_SEARCH)],
        [KeyboardButton(text=FAVORITES), KeyboardButton(text="🏠 Главное меню")],
    ],
    resize_keyboard=True,
    input_field_placeholder="Описание, голосовое, модель, артикул или фото",
)

# Совместимость с сохранёнными клавиатурами и прежними обработчиками.
photo_search_menu = name_search_menu = id_search_menu = search_menu

main_menu=ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text = ITEM_MENU_SEARCH),
            KeyboardButton(text = ITEM_MENU_CATALOG)
         ],
        [
            KeyboardButton(text = ITEM_MENU_PAY),
            KeyboardButton(text = ITEM_MENU_DELIVERY),
            KeyboardButton(text = ITEM_MENU_MANAGER)
        ],
        [
            KeyboardButton(text=FAVORITES)
        ]
    ],
    resize_keyboard = True,
    is_persistent = True,
    input_field_placeholder = "Напишите запрос или отправьте фотографию мебели"
)


def main_menu_for(user_id, chat_type="private"):
    if chat_type != "private" or not is_admin(user_id):
        return main_menu
    return main_menu.model_copy(update={
        "keyboard": [*main_menu.keyboard, [KeyboardButton(text=ADMIN)]]
    })


def favorites_menu_for(user_id, *, has_favorites=False):
    menu = main_menu_for(user_id)
    rows = []
    clear_buttons = [KeyboardButton(text=CLEAR_FAVORITES)] if has_favorites else []
    for row in menu.keyboard:
        if any(button.text == FAVORITES for button in row):
            rows.append([*row, *clear_buttons, KeyboardButton(text=FAVORITE_NOTIFICATIONS)])
            rows.append([KeyboardButton(text=SHARE_COLLECTION), KeyboardButton(text=MY_COLLECTIONS)])
        else:
            rows.append(row)
    rows.append([KeyboardButton(text="🏠 Главное меню")])
    return menu.model_copy(update={"keyboard": rows})
