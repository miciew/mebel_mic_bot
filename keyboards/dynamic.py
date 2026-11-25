
from hashlib import sha256
from keyboards.main_menu import SHOW_RESULTS, NEW_SEARCH, FAVORITES, REFINE_SEARCH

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
             KeyboardButton(text=RESTART_SEARCH)],
            [KeyboardButton(text=FAVORITES)],
            [KeyboardButton(text=REFINE_SEARCH)],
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

    rows.append([KeyboardButton(text=SHOW_RESULTS)])
    rows.append([KeyboardButton(text=REFINE_SEARCH), KeyboardButton(text=NEW_SEARCH)])
    rows.append([
        KeyboardButton(text="⬅ Назад")
    ])

    rows.append([KeyboardButton(text=FAVORITES)])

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


def product_action_rows(product_id, *, admin=False, favorite=False, personal=True, has_publication=False):
    token = product_callback_id(product_id)
    rows = []
    if personal:
        action = "remove" if favorite else "add"
        rows.append([
            InlineKeyboardButton(text="❤️ Убрать из избранного" if favorite else "🤍 В избранное",
                                 callback_data=f"fav:{action}:{token}"),
        ])
        rows.append([InlineKeyboardButton(text="🔎 Похожие товары", callback_data=f"similar:open:{token}")])
    if admin and personal:
        publication_buttons = []
        if has_publication:
            publication_buttons.append(InlineKeyboardButton(
                text="🔗 Публикации в каналах", callback_data=f"pl:open:{token}"))
        publication_buttons.append(InlineKeyboardButton(
            text="🔗 Изменить ссылку на публикацию", callback_data=f"pl:add:{token}"))
        rows.extend([
            publication_buttons,
            [InlineKeyboardButton(text="📷 Добавить фото", callback_data=f"adm:media:{token}"),
             InlineKeyboardButton(text="🖼 Галерея", callback_data=f"adm:gallery:{token}")],
            [InlineKeyboardButton(text="✏️ Изменить товар", callback_data=f"adm:edit:{token}")],
            [InlineKeyboardButton(text="✏️ Изменить цену", callback_data=f"adm:price:{token}"),
             InlineKeyboardButton(text="✏️ Изменить опт цену", callback_data=f"adm:wholesale:{token}")],
        ])
    return rows


def product_keyboard(product_id, index=0, total=1, *, whatsapp_url, admin=False,
                     favorite=False, personal=True, view="search", has_publication=False):
    actions = product_action_rows(product_id, admin=admin, favorite=favorite, personal=personal,
                                  has_publication=has_publication)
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
                    callback_data=f"fav:details:{product_id}" if view == "favorites" else f"product:details:{product_id}"
                )

            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Предыдущий",
                    callback_data=f"fav:page:{(index - 1) % total}" if view == "favorites" else f"product:prev:{index}"
                ),
                InlineKeyboardButton(
                    text=f"{index+1}/{total}",
                    callback_data="ignore"
                ),
                InlineKeyboardButton(
                    text="➡️ Следующий",
                    callback_data=f"fav:page:{(index + 1) % total}" if view == "favorites" else f"product:next:{index}"
                )
            ],
            *actions,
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
