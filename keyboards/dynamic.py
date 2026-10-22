
from hashlib import sha256
from config import ITEM_MENU_SEARCH, ITEM_MENU_PHOTO_SEARCH
from keyboards.main_menu import NAME_SEARCH, ID_SEARCH

from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
)

RETRY_ANSWER = "↩️ Ответить повторно"
RESTART_SEARCH = "🔄 Начать заново"


def no_results_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=RETRY_ANSWER),
             KeyboardButton(text=ITEM_MENU_SEARCH)],
            [KeyboardButton(text=NAME_SEARCH), KeyboardButton(text=ID_SEARCH)],
            [KeyboardButton(text=ITEM_MENU_PHOTO_SEARCH)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def make_keyboard(buttons, *, first_button_full_width=False):

    rows = []
    buttons = list(buttons)
    if first_button_full_width and buttons:
        rows.append([KeyboardButton(text=buttons[0])])
        buttons = buttons[1:]

    row = []

    for button in buttons:

        row.append(
            KeyboardButton(text=button)
        )

        if len(row) == 2:
            rows.append(row)
            row = []

    if row:
        rows.append(row)

    rows.append([
        KeyboardButton(text="⬅ Назад")
    ])

    rows.append([
        KeyboardButton(text="🏠 Главное меню")
    ])

    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True
    )


from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
def build_question_keyboard(buttons=None):
    """
    Старая логика вопросов:
    если есть варианты ответа — показываем их и кнопку «⬅️ Назад».
    Если вариантов нет — клавиатуру не показываем.
    """

    buttons = list(buttons or [])

    if not buttons:
        return None

    buttons.append("⬅️ Назад")

    return make_keyboard(buttons)

def product_callback_id(product_id):
    value = str(product_id)
    if len(value.encode("utf-8")) > 48 or value.startswith("~"):
        return "~" + sha256(value.encode("utf-8")).hexdigest()[:32]
    return value


def product_keyboard(product_id, index=0, total=1, *, whatsapp_url):
    product_id = product_callback_id(product_id)

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❤️ Оформить заказ",
                    url=whatsapp_url
                ),
                InlineKeyboardButton(
                    text="ℹ️ Подробнее",
                    callback_data=f"product:details:{product_id}"
                )

            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Предыдущий",
                    callback_data=f"product:prev:{index}"
                ),
                InlineKeyboardButton(
                    text=f"{index+1}/{total}",
                    callback_data="ignore"
                ),
                InlineKeyboardButton(
                    text="➡️ Следующий",
                    callback_data=f"product:next:{index}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔄 Новый поиск",
                    callback_data="product:new_search"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🏠 Главное меню",
                    callback_data="product:menu"
                )
            ]
        ]
    )
