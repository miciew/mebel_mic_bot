"""Каталог: выбор раздела, категории, подкатегории и карточки с возвратом."""
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.dynamic import product_action_rows
from services import catalog as catalog_source
from services.card_settings import get_search_limit
from services.catalog_browser import ALL, CatalogBrowser, token
from services.formatter import format_product_details, get_product_id
from services.product_detail_media import send_detail_media
from services.text_delivery import send_card_text

router = Router(name="bot_catalog")
CHANNELS = (
    ("Шкафы, кровати и тд", "https://t.me/+gxjzCyabmmgzZTUy"),
    ("Столы и стулья", "https://t.me/+TR-x096FuKk1YWRi"),
    ("Мягкая мебель", "https://t.me/+VFUSgukpDtpG-zbC"),
    ("Спальни", "https://t.me/+SaHqbQta12ztojLh"),
    ("Кухни", "https://t.me/+TDBWJYZyYrJjYzMy"),
)


def button(label, action):
    return InlineKeyboardButton(text=label, callback_data=action)


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_home(message):
    await message.answer("📚 Каталог\nКак хотите посмотреть ассортимент?", parse_mode=None, reply_markup=markup([
        [button("🪑 Смотреть товары в боте", "bc:categories")],
        [button("📢 Каталоги в Telegram-каналах", "bc:channels")],
        [button("🏠 Главное меню", "product:menu")],
    ]))


async def show_channels(message):
    await message.answer("Перейдите в нужный канал:", reply_markup=markup([
        *[[InlineKeyboardButton(text=label, url=url)] for label, url in CHANNELS],
        [button("⬅️ Назад в каталог", "bc:root")],
    ]))


async def show_categories(message, browser):
    choices = browser.categories()
    await message.answer("Выберите категорию:" if choices else "Каталог товаров временно пуст. Попробуйте позже.",
                         parse_mode=None, reply_markup=markup([
        *[[button(f"{choice.label} ({choice.count})", f"bc:category:{choice.token}")] for choice in choices],
        [button("⬅️ Назад в каталог", "bc:root")],
        [button("🏠 Главное меню", "product:menu")],
    ]))


async def show_category(message, owner, browser, category_token):
    category = browser.category(category_token)
    choices = browser.subcategories(category_token)
    if not choices:
        await show_products(message, owner, browser, category_token, ALL)
        return
    await message.answer(f"📚 {category.label}\nТоваров: {category.count}. Выберите подкатегорию:", parse_mode=None,
                         reply_markup=markup([
        *[[button(f"{choice.label} ({choice.count})", f"bc:items:{category_token}:{choice.token}")]
          for choice in choices],
        [button(f"Все подкатегории ({category.count})", f"bc:items:{category_token}:{ALL}")],
        [button("⬅️ Категории", "bc:categories")],
        [button("⬅️ Назад в каталог", "bc:root")],
    ]))


def back_rows(browser, category_token):
    rows = []
    if browser.subcategories(category_token):
        rows.append([button("⬅️ Подкатегории", f"bc:category:{category_token}")])
    return [*rows, [button("📚 Категории", "bc:categories")],
            [button("⬅️ Назад в каталог", "bc:root")], [button("🏠 Главное меню", "product:menu")]]


async def show_products(message, owner, browser, category_token, subcategory_token, index=0):
    from handlers.dialog import product_options, product_whatsapp_url, send_product

    label, products, found = browser.products(category_token, subcategory_token, limit=get_search_limit())
    if not products:
        raise ValueError("В этом разделе больше нет доступных товаров.")
    index = max(0, min(index, len(products) - 1))
    product = products[index]
    count = len(products)
    description = f"📚 {label}\nНайдено: {found}."
    if found > count:
        description += " Показан первый товар." if count == 1 else f" Показаны первые {count}."
    else:
        description += f" Показано: {count}."
    await message.answer(description, parse_mode=None)
    prefix = f"{category_token}:{subcategory_token}"
    keyboard = markup([
        [InlineKeyboardButton(text="❤️ Оформить заказ", url=product_whatsapp_url(product)),
         button("ℹ️ Подробнее", f"bc:details:{prefix}:{token(get_product_id(product))}")],
        [button("⬅️ Предыдущий", f"bc:page:{prefix}:{(index - 1) % count}"),
         button(f"{index + 1}/{count}", "ignore"),
         button("➡️ Следующий", f"bc:page:{prefix}:{(index + 1) % count}")],
        *product_action_rows(get_product_id(product), **product_options(get_product_id(product), owner, personal=True, product=product)),
        *back_rows(browser, category_token),
    ])
    await send_product(message, product, index, count, user_id=owner, keyboard=keyboard, track_search=False)


async def show_details(message, owner, browser, category_token, subcategory_token, product_token):
    from handlers.dialog import product_options, product_whatsapp_url

    _, products, _ = browser.products(category_token, subcategory_token, limit=get_search_limit())
    matches = [(index, product) for index, product in enumerate(products) if token(get_product_id(product)) == product_token]
    if len(matches) != 1:
        raise ValueError("Товар больше недоступен в этом разделе. Откройте список заново.")
    index, product = matches[0]
    failed = await send_detail_media(message, product)
    if failed:
        await message.answer("Не удалось показать некоторые фото или видео. Описание показано ниже.")
    keyboard = markup([
        [InlineKeyboardButton(text="❤️ Оформить заказ", url=product_whatsapp_url(product))],
        *product_action_rows(get_product_id(product), **product_options(get_product_id(product), owner, personal=True, product=product)),
        [button("↩️ Вернуться к товарам", f"bc:page:{category_token}:{subcategory_token}:{index}")],
        *back_rows(browser, category_token),
    ])
    await send_card_text(message, format_product_details(product, viewer_id=owner), reply_markup=keyboard)


@router.callback_query(F.data.startswith("bc:"))
async def navigate(callback: CallbackQuery):
    from handlers.dialog import answer_product_callback

    message = callback.message
    owner = callback.from_user.id
    if not isinstance(message, Message) or message.chat.type != "private" or message.chat.id != owner:
        await answer_product_callback(callback, "Просмотр товаров доступен в личном чате с ботом", show_alert=True)
        return
    await answer_product_callback(callback)
    parts = callback.data.split(":")
    action = parts[1]
    if action == "root" and len(parts) == 2:
        await show_home(message)
        return
    if action == "channels" and len(parts) == 2:
        await show_channels(message)
        return
    frame = catalog_source.get_catalog()
    if frame is None or frame.empty:
        await message.answer("Каталог товаров временно недоступен. Попробуйте позже.", reply_markup=markup([
            [button("⬅️ Назад в каталог", "bc:root")],
        ]))
        return
    browser = CatalogBrowser(frame)
    try:
        if action == "categories" and len(parts) == 2:
            await show_categories(message, browser)
        elif action == "category" and len(parts) == 3:
            await show_category(message, owner, browser, parts[2])
        elif action == "items" and len(parts) == 4:
            await show_products(message, owner, browser, parts[2], parts[3])
        elif action == "page" and len(parts) == 5:
            try:
                index = int(parts[4])
            except ValueError:
                raise ValueError("Кнопка устарела. Выберите раздел заново.") from None
            await show_products(message, owner, browser, parts[2], parts[3], index)
        elif action == "details" and len(parts) == 5:
            await show_details(message, owner, browser, parts[2], parts[3], parts[4])
        else:
            raise ValueError("Кнопка устарела. Выберите раздел заново.")
    except ValueError as error:
        await message.answer(str(error), parse_mode=None)
        await show_categories(message, browser)
