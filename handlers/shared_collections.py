"""Выбор из избранного, управление своими ссылками и публичный просмотр подборки."""
import asyncio
from collections import Counter
import logging
import sqlite3
import time
from urllib.parse import urlencode

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart, Filter
from aiogram.types import CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.dynamic import product_action_rows
from handlers.favorites import current_favorites_menu
from keyboards.main_menu import MY_COLLECTIONS, SHARE_COLLECTION, main_menu_for
from services import catalog
from services.formatter import format_product_details, get_product_id
from services.product_detail_media import send_detail_media
from services.text_delivery import send_card_text

router = Router(name="shared_collections")
logger = logging.getLogger(__name__)
PAGE_SIZE = 8
_delete_requests = {}


def allowed(owner, message):
    return isinstance(message, Message) and message.chat.type == "private" and message.chat.id == owner


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def public_products(frame):
    if frame is None or frame.empty or "ID" not in frame.columns:
        return {}
    products = frame.to_dict("records")
    counts = Counter(get_product_id(product).casefold() for product in products)
    return {get_product_id(product).casefold(): product for product in products
            if get_product_id(product) and counts[get_product_id(product).casefold()] == 1
            and str(product.get("Название", "")).strip().casefold() not in ("", "nan", "none", "<na>")
            and ("Показывать" not in product or str(product["Показывать"]).strip() == "Да")}


async def error_message(message, error):
    if isinstance(error, sqlite3.Error):
        logger.exception("Shared collection database operation failed")
        text = "Подборки временно недоступны. Попробуйте позже."
    else:
        text = str(error)
    await message.answer(text, parse_mode=None, reply_markup=markup([[button("🏠 Главное меню", "product:menu")]]))


async def ready(message, store):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Подборки доступны в личном чате с ботом.")
        return False
    if store is None:
        await message.answer("Подборки временно недоступны. Попробуйте позже.")
        return False
    return True


async def show_picker(message, owner, store, draft, page=0):
    if draft["completed_token"]:
        await show_manage(message, owner, store, draft["completed_token"])
        return
    identifiers = draft["identifiers"]
    pages = max(1, (len(identifiers) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    products = public_products(catalog.get_catalog())
    selected = set(draft["selected"])
    rows = []
    for index in range(page * PAGE_SIZE, min((page + 1) * PAGE_SIZE, len(identifiers))):
        identifier = identifiers[index]
        product = products.get(identifier.casefold())
        label = f"{identifier[:24]} · {str(product.get('Категория') or '')[:20]} · {str(product['Название'])[:45]}" if product else f"{identifier[:50]} · Товар недоступен"
        chosen = identifier.casefold() in selected
        rows.append([button(("✅ " if chosen else "☐ ") + label,
                            f"sh:pick:{draft['token']}:{index}:{0 if chosen else 1}")])
    nav = []
    if page:
        nav.append(button("⬅️ Назад", f"sh:choose:{draft['token']}:{page - 1}"))
    if page + 1 < pages:
        nav.append(button("Далее ➡️", f"sh:choose:{draft['token']}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.extend([
        [button("Выбрать все", f"sh:all:{draft['token']}:1"), button("Снять отметки", f"sh:all:{draft['token']}:0")],
        [button("✏️ Задать название", f"sh:title:draft:{draft['token']}")],
        [button("🔗 Создать ссылку", f"sh:publish:{draft['token']}")],
        [button("📁 Мои подборки", "sh:mine:0"), button("Отмена", "sh:cancel")],
    ])
    await message.answer(f"🔗 Поделиться подборкой\nНазвание: {draft['title']}\n"
                         f"Выбрано: {len(selected)} из {len(identifiers)}. Страница {page + 1}/{pages}.\n\n"
                         "Отметьте товары и создайте ссылку. Название можно оставить без изменений.",
                         parse_mode=None, reply_markup=markup(rows))


async def show_mine(message, owner, store, page=0):
    items, total, page = await asyncio.to_thread(store.list_owned, owner, page, PAGE_SIZE)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    rows = [[button(("⛔ " if item["revoked"] else "🔗 ") + item["title"], f"sh:manage:{item['token']}")]
            for item in items]
    nav = []
    if page:
        nav.append(button("⬅️ Назад", f"sh:mine:{page - 1}"))
    if page + 1 < pages:
        nav.append(button("Далее ➡️", f"sh:mine:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.extend([[button("🔗 Новая подборка", "sh:new")], [button("⭐ К избранному", "fav:list")],
                 [button("🏠 Главное меню", "product:menu")]])
    await message.answer(f"📁 Мои подборки\nВсего: {total}. Страница {page + 1}/{pages}."
                         if total else "У вас пока нет созданных подборок.", parse_mode=None, reply_markup=markup(rows))


async def collection_link(message, token):
    me = await message.bot.me()
    if not me.username:
        raise ValueError("Не удалось получить ссылку бота. Откройте «Мои подборки» позже.")
    return f"https://t.me/{me.username}?start=set_{token}"


async def show_manage(message, owner, store, token):
    item = await asyncio.to_thread(store.owned, owner, token)
    rows = []
    text = f"📁 {item['title']}\n"
    if item["revoked"]:
        text += ("Ссылка отключена. Получатели больше не смогут открыть подборку по ней.\n\n"
                 "После включения прежняя ссылка снова станет доступна всем, у кого она есть.")
        rows.append([button("✅ Включить ссылку", f"sh:enable:{token}")])
    else:
        link = await collection_link(message, token)
        text += f"\n{link}\n\nПо ссылке видны только выбранные товары. Её может открыть любой получатель."
        rows.extend([
            [InlineKeyboardButton(text="📤 Поделиться", url="https://t.me/share/url?" + urlencode({"url": link, "text": item["title"]}))],
            [button("👀 Посмотреть подборку", f"sh:view:{token}:0")],
            [button("⛔ Отключить ссылку", f"sh:revoke:{token}")],
        ])
    rows.extend([[button("✏️ Переименовать", f"sh:title:rename:{token}")],
                 [button("🗑 Удалить подборку", f"sh:delete:{token}")],
                 [button("📁 Мои подборки", "sh:mine:0")], [button("⭐ К избранному", "fav:list")],
                 [button("🏠 Главное меню", "product:menu")]])
    await message.answer(text, parse_mode=None, reply_markup=markup(rows), disable_web_page_preview=True)


async def ask_delete(message, owner, store, token):
    item = await asyncio.to_thread(store.owned, owner, token)
    now = time.monotonic()
    for user_id, (_, _, expires) in list(_delete_requests.items()):
        if user_id == owner or expires <= now:
            _delete_requests.pop(user_id, None)
    sent = await message.answer(f"🗑 Удалить подборку «{item['title']}»?\n\nВы уверены?\n"
                                "Подборка будет удалена без возможности восстановления, ссылка перестанет работать. "
                                "Товары останутся в избранном.", parse_mode=None, reply_markup=markup([[
        button("Да", f"sh:delete_yes:{token}"), button("Нет", f"sh:delete_no:{token}"),
    ]]))
    _delete_requests[owner] = (token, sent.message_id, time.monotonic() + 300)


async def finish_delete(message, owner, store, token, confirmed):
    request = _delete_requests.get(owner)
    if (request is None or request[0] != token or request[1] != message.message_id
            or request[2] <= time.monotonic()):
        raise ValueError("Подтверждение устарело. Откройте подборку и запросите удаление заново.")
    _delete_requests.pop(owner, None)
    try:
        await message.edit_reply_markup(reply_markup=None)
    except Exception as error:
        logger.warning("Collection deletion confirmation refresh failed: %s", type(error).__name__)
    if confirmed:
        await asyncio.to_thread(store.delete, owner, token)
        await message.answer("Подборка удалена. Товары остались в избранном.")
        await show_mine(message, owner, store)
    else:
        await show_manage(message, owner, store, token)


async def ask_title(message, owner, store, kind, target):
    if kind == "draft":
        draft = await asyncio.to_thread(store.draft, owner, target)
        if draft["completed_token"]:
            raise ValueError("Подборка уже создана. Переименуйте её в «Моих подборках».")
    elif kind == "rename":
        await asyncio.to_thread(store.owned, owner, target)
    else:
        raise ValueError("Неизвестное действие с названием.")
    sent = await message.answer("✏️ Название подборки\nОтветьте на это сообщение названием от 1 до 80 символов. "
                                "Оно будет видно получателям ссылки. Отмена: /cancel_share.", parse_mode=None,
                                reply_markup=ForceReply(force_reply=True, selective=True, input_field_placeholder="Название подборки"))
    await asyncio.to_thread(store.register_prompt, owner, sent.message_id, kind, target)


def view_rows(token, index, count):
    return [
        [button("⬅️ Предыдущий", f"sh:view:{token}:{(index - 1) % count}"), button(f"{index + 1}/{count}", "ignore"),
         button("➡️ Следующий", f"sh:view:{token}:{(index + 1) % count}")],
        [button("⭐ Моё избранное", "fav:list"), button("🏠 Главное меню", "product:menu")],
    ]


async def show_public(message, viewer, store, token, index=0, *, details=False):
    from handlers.dialog import product_options, product_whatsapp_url, send_product
    item = await asyncio.to_thread(store.public, token)
    count = len(item["identifiers"])
    if not count:
        raise ValueError("В этой подборке нет товаров.")
    if details and not 0 <= index < count:
        raise ValueError("Товар отсутствует в этой подборке.")
    index = min(max(index, 0), count - 1)
    identifier = item["identifiers"][index]
    product = public_products(catalog.get_catalog()).get(identifier.casefold())
    back = view_rows(token, index, count)
    await message.answer(f"🔗 {item['title']}\nТовар {index + 1}/{count}", parse_mode=None,
                         reply_markup=main_menu_for(viewer, message.chat.type))
    if product is None:
        await message.answer(f"Товар ID {identifier[:100]} сейчас недоступен. Остальные товары можно листать кнопками.",
                             parse_mode=None, reply_markup=markup(back))
        return
    identifier = get_product_id(product)
    options = product_options(identifier, viewer, personal=True, product=product)
    if details:
        failed = await send_detail_media(message, product)
        if failed:
            await message.answer("Не удалось показать некоторые фото или видео. Описание показано ниже.")
        keyboard = markup([
            [InlineKeyboardButton(text="❤️ Оформить заказ", url=product_whatsapp_url(product))],
            *product_action_rows(identifier, **options),
            [button("↩️ К карточке", f"sh:view:{token}:{index}")], *back,
        ])
        await send_card_text(message, format_product_details(product, viewer_id=viewer), reply_markup=keyboard)
    else:
        keyboard = markup([
            [InlineKeyboardButton(text="❤️ Оформить заказ", url=product_whatsapp_url(product)),
             button("ℹ️ Подробнее", f"sh:detail:{token}:{index}")],
            *product_action_rows(identifier, **options), *back,
        ])
        await send_product(message, product, index, count, user_id=viewer, keyboard=keyboard, track_search=False)


@router.message(CommandStart(deep_link=True, magic=F.args.startswith("set_")))
async def open_link(message: Message, command: CommandObject, shared_collections=None):
    if not await ready(message, shared_collections):
        return
    try:
        await show_public(message, message.from_user.id, shared_collections, command.args[4:])
    except (ValueError, sqlite3.Error) as error:
        await error_message(message, error)


@router.message(Command("share_selection"))
@router.message(F.text == SHARE_COLLECTION)
async def begin(message: Message, shared_collections=None):
    if not await ready(message, shared_collections):
        return
    try:
        draft = await asyncio.to_thread(shared_collections.begin, message.from_user.id)
        await show_picker(message, message.from_user.id, shared_collections, draft)
    except (ValueError, sqlite3.Error) as error:
        await error_message(message, error)


@router.message(Command("my_collections"))
@router.message(F.text == MY_COLLECTIONS)
async def mine(message: Message, shared_collections=None):
    if not await ready(message, shared_collections):
        return
    try:
        await show_mine(message, message.from_user.id, shared_collections)
    except (ValueError, sqlite3.Error) as error:
        await error_message(message, error)


@router.message(Command("cancel_share"))
async def cancel(message: Message, shared_collections=None):
    if not await ready(message, shared_collections):
        return
    try:
        await asyncio.to_thread(shared_collections.cancel, message.from_user.id)
        await message.answer("Создание подборки отменено. Готовые подборки сохранены.",
                             reply_markup=await current_favorites_menu(message.from_user.id))
    except sqlite3.Error as error:
        await error_message(message, error)


class CollectionTitleReply(Filter):
    async def __call__(self, message: Message, shared_collections=None):
        if (shared_collections is None or not message.from_user or not allowed(message.from_user.id, message)
                or not message.reply_to_message or message.text and message.text.startswith("/")):
            return False
        try:
            prompt = await asyncio.to_thread(shared_collections.prompt, message.from_user.id, message.reply_to_message.message_id)
        except sqlite3.Error:
            if str(message.reply_to_message.text or "").startswith("✏️ Название подборки"):
                return {"collection_prompt": {"unavailable": True}}
            return False
        return {"collection_prompt": prompt} if prompt is not None else False


@router.message(CollectionTitleReply())
async def title_reply(message: Message, shared_collections, collection_prompt):
    owner = message.from_user.id
    if collection_prompt.get("unavailable"):
        await message.answer("Подборки временно недоступны. Попробуйте позже.")
        return
    try:
        if not collection_prompt["active"]:
            raise ValueError("Запрос названия устарел. Откройте подборку заново.")
        kind, target = await asyncio.to_thread(shared_collections.apply_title, owner, message.reply_to_message.message_id, message.text)
        if kind == "draft":
            await show_picker(message, owner, shared_collections, await asyncio.to_thread(shared_collections.draft, owner, target))
        else:
            await show_manage(message, owner, shared_collections, target)
    except (ValueError, sqlite3.Error) as error:
        await error_message(message, error)
        if isinstance(error, ValueError) and collection_prompt["active"]:
            try:
                await ask_title(message, owner, shared_collections, collection_prompt["kind"], collection_prompt["target"])
            except (ValueError, sqlite3.Error):
                pass


@router.callback_query(F.data.startswith("sh:"))
async def callback(callback: CallbackQuery, shared_collections=None):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message):
        await callback.answer("Доступно только в своём личном чате", show_alert=True)
        return
    if shared_collections is None:
        await callback.answer("Подборки временно недоступны", show_alert=True)
        return
    await callback.answer()
    parts = callback.data.split(":")
    action = parts[1]
    try:
        if action == "new" and len(parts) == 2:
            await show_picker(message, owner, shared_collections, await asyncio.to_thread(shared_collections.begin, owner))
        elif action == "choose" and len(parts) == 4:
            await show_picker(message, owner, shared_collections,
                              await asyncio.to_thread(shared_collections.draft, owner, parts[2]), int(parts[3]))
        elif action == "pick" and len(parts) == 5 and parts[4] in ("0", "1"):
            index = int(parts[3])
            draft = await asyncio.to_thread(shared_collections.select, owner, parts[2], index, parts[4] == "1")
            await show_picker(message, owner, shared_collections, draft, index // PAGE_SIZE)
        elif action == "all" and len(parts) == 4 and parts[3] in ("0", "1"):
            draft = await asyncio.to_thread(shared_collections.select, owner, parts[2], None, parts[3] == "1")
            await show_picker(message, owner, shared_collections, draft)
        elif action == "publish" and len(parts) == 3:
            item = await asyncio.to_thread(shared_collections.publish, owner, parts[2])
            await show_manage(message, owner, shared_collections, item["token"])
        elif action == "mine" and len(parts) == 3:
            await show_mine(message, owner, shared_collections, int(parts[2]))
        elif action == "manage" and len(parts) == 3:
            await show_manage(message, owner, shared_collections, parts[2])
        elif action == "revoke" and len(parts) == 3:
            await asyncio.to_thread(shared_collections.revoke, owner, parts[2])
            await show_manage(message, owner, shared_collections, parts[2])
        elif action == "enable" and len(parts) == 3:
            await asyncio.to_thread(shared_collections.enable, owner, parts[2])
            await show_manage(message, owner, shared_collections, parts[2])
        elif action == "delete" and len(parts) == 3:
            await ask_delete(message, owner, shared_collections, parts[2])
        elif action in ("delete_yes", "delete_no") and len(parts) == 3:
            await finish_delete(message, owner, shared_collections, parts[2], action == "delete_yes")
        elif action == "title" and len(parts) == 4:
            await ask_title(message, owner, shared_collections, parts[2], parts[3])
        elif action in ("view", "detail") and len(parts) == 4:
            await show_public(message, owner, shared_collections, parts[2], int(parts[3]), details=action == "detail")
        elif action == "cancel" and len(parts) == 2:
            await asyncio.to_thread(shared_collections.cancel, owner)
            await message.answer("Создание подборки отменено. Готовые подборки сохранены.",
                                 reply_markup=await current_favorites_menu(owner))
        else:
            raise ValueError("Кнопка устарела. Откройте подборки заново.")
    except (ValueError, sqlite3.Error) as error:
        await error_message(message, error)
