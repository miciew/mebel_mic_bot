"""Администратор: сводка → список проблем → товар → существующий редактор."""
from datetime import datetime
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import is_admin
from handlers.product_actions import begin_action
from keyboards.main_menu import CHECK_CATALOG
from services.catalog_check import ISSUES, text

router = Router(name="catalog_check")
logger = logging.getLogger(__name__)
PAGE_SIZE = 8


def allowed(user, message):
    return (is_admin(user) and isinstance(message, Message)
            and message.chat.type == "private" and message.chat.id == user)


def button(label, data):
    return InlineKeyboardButton(text=label, callback_data=data)


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_summary(message, report):
    lines = ["🧹 Проверка каталога", "", "Проверена свежая таблица, включая скрытые товары.",
             f"Время: {datetime.fromtimestamp(report.created):%d.%m.%Y %H:%M}",
             f"Товаров: {report.total}", f"Строк с замечаниями: {len(report.items)}", ""]
    rows = []
    for kind, label in ISSUES.items():
        count = len(report.indices(kind))
        lines.append(f"{label}: {count}")
        if count:
            rows.append([button(f"{label} ({count})", f"chk:{report.token}:list:{kind}:0")])
    if report.items:
        rows.append([button("Все замечания", f"chk:{report.token}:list:all:0")])
    else:
        lines.append("\n✅ Замечаний по этим проверкам нет.")
    lines.append("\nВ разделе дублей учитываются также подготовленные пустые строки.")
    rows.append([button("🔄 Проверить заново", "chk:refresh")])
    rows.append([button("◀️ Админка", "am:home")])
    await message.answer("\n".join(lines), parse_mode=None, reply_markup=markup(rows))


async def run_check(message, owner, service):
    if service is None:
        await message.answer("Проверка каталога временно недоступна.")
        return
    await message.answer("Проверяю таблицу…")
    try:
        report = await service.scan(owner)
    except Exception as error:
        logger.warning("Проверка каталога не выполнена (%s)", type(error).__name__)
        await message.answer("Не удалось прочитать таблицу. Проверьте доступ и повторите /check_catalog. "
                             "Данные не изменялись.", parse_mode=None)
        return
    await show_summary(message, report)


@router.message(Command("check_catalog"))
@router.message(F.text == CHECK_CATALOG)
async def check_catalog(message: Message, catalog_check=None):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Проверка каталога доступна только администратору в личном чате.")
        return
    await run_check(message, message.from_user.id, catalog_check)


async def show_list(message, report, kind, page):
    indices = report.indices(kind)
    pages = max(1, (len(indices) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    rows, lines = [], [ISSUES.get(kind, "Все замечания"), f"Страница {page + 1}/{pages}", ""]
    for index in indices[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        item = report.items[index]
        identifier = text(item.product.get("ID")) or "без ID"
        category = " ".join(text(item.product.get("Категория")).split()) or "Без категории"
        subcategory = " ".join(text(item.product.get("Подкатегория")).split()) or "Без подкатегории"
        name = " ".join(text(item.product.get("Название")).split()) or "Без названия"
        label = f"{identifier[:35]} · {category[:30]} · {subcategory[:30]} · {name[:55]}"
        lines.extend([label, "; ".join(ISSUES[issue] for issue in item.issues), ""])
        rows.append([button(label[:100], f"chk:{report.token}:item:{index}:{kind}:{page}")])
    nav = []
    if page:
        nav.append(button("⬅️ Назад", f"chk:{report.token}:list:{kind}:{page - 1}"))
    if page + 1 < pages:
        nav.append(button("Далее ➡️", f"chk:{report.token}:list:{kind}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.extend([[button("📋 Сводка", f"chk:{report.token}:summary")],
                 [button("🔄 Проверить заново", "chk:refresh")],
                 [button("◀️ Админка", "am:home")]])
    await message.answer("\n".join(lines), parse_mode=None, reply_markup=markup(rows))


async def show_item(message, service, report, index, kind, page):
    item = report.items[index]
    product = item.product
    lines = [f"Товар · строка {item.row}"]
    for field in ("ID", "Название", "Категория", "Подкатегория", "Цена", "Размер",
                  "Ширина", "Высота", "Глубина", "Длина", "Показывать"):
        lines.append(f"{field}: {text(product.get(field))[:150] or '(пусто)'}")
    lines.extend(["", "Замечания:", *(f"• {ISSUES[issue]}" for issue in item.issues)])
    identifier = text(product.get("ID"))
    editable = identifier and not identifier.startswith("=") and not item.duplicate_rows
    rows = []
    if editable:
        rows.append([button("✏️ Изменить товар", f"chk:{report.token}:edit:{index}")])
        rows.append([button("📷 Добавить фото", f"chk:{report.token}:media:{index}")])
    else:
        if item.duplicate_rows:
            # Ограничиваем длину даже при массовом дублировании ID.
            affected = ", ".join(map(str, item.duplicate_rows[:30]))
            lines.append(f"Строки с этим ID: {affected}" + ("…" if len(item.duplicate_rows) > 30 else ""))
        lines.append("Исправьте ID вручную в таблице, затем повторите проверку.")
    lines.append("\nСсылка открывает строку на момент проверки; после перестановки строк обновите отчёт.")
    rows.append([InlineKeyboardButton(text="📄 Открыть строку в таблице", url=service.row_url(item.row))])
    rows.append([button("⬅️ К списку", f"chk:{report.token}:list:{kind}:{page}")])
    rows.append([button("🔄 Проверить заново", "chk:refresh")])
    rows.append([button("◀️ Админка", "am:home")])
    await message.answer("\n".join(lines), parse_mode=None, reply_markup=markup(rows))


@router.callback_query(F.data.startswith("chk:"))
async def callback(callback: CallbackQuery, catalog_check=None, product_editor=None,
                   media_addition=None, product_creator=None):
    owner, message = callback.from_user.id, callback.message
    if not allowed(owner, message):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    if catalog_check is None:
        await callback.answer("Проверка каталога временно недоступна", show_alert=True)
        return
    if callback.data == "chk:refresh":
        await callback.answer()
        await run_check(message, owner, catalog_check)
        return
    try:
        _, token, action, *args = callback.data.split(":")
        report = catalog_check.get(owner, token)
        if action == "summary" and not args:
            target = None
        elif action == "list" and len(args) == 2:
            kind, page = args[0], int(args[1])
            report.indices(kind)
            target = None
        elif action == "item" and len(args) == 3:
            index, kind, page = int(args[0]), args[1], int(args[2])
            if index not in report.indices(kind):
                raise ValueError("Товар отсутствует в этом разделе.")
            target = report.items[index]
        elif action in ("edit", "media") and len(args) == 1:
            index = int(args[0])
            if not 0 <= index < len(report.items):
                raise ValueError("Товар отсутствует в отчёте.")
            target = report.items[index]
        else:
            raise ValueError("Неизвестное действие проверки каталога.")
    except (ValueError, IndexError) as error:
        await callback.answer(str(error)[:180], show_alert=True)
        return
    await callback.answer()
    if action == "summary":
        await show_summary(message, report)
    elif action == "list":
        await show_list(message, report, kind, page)
    elif action == "item":
        await show_item(message, catalog_check, report, index, kind, page)
    else:
        try:
            identifier = await catalog_check.current_identifier(target)
        except Exception as error:
            if not isinstance(error, ValueError):
                logger.warning("Товар для исправления не прочитан (%s)", type(error).__name__)
            await message.answer(str(error) if isinstance(error, ValueError)
                                 else "Не удалось прочитать товар. Повторите проверку позже.", parse_mode=None)
            return
        await begin_action(callback, identifier, action, media_addition, product_editor, product_creator)
