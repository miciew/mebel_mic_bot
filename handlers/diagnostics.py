"""Отчёт администратора читает только память и не обращается к Google/Telegram API."""
from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import is_admin
from keyboards.main_menu import DIAGNOSTICS
from services import catalog
from services.diagnostics import bot_diagnostics

router = Router(name="diagnostics")
ERROR_HINTS = {
    "TimeoutError": "превышено время ожидания",
    "TelegramNetworkError": "сбой связи с Telegram",
    "TelegramForbiddenError": "Telegram запретил действие; проверьте права",
    "TelegramBadRequest": "Telegram отклонил запрос",
    "TelegramRetryAfter": "ограничение частоты запросов Telegram",
    "PermissionError": "нет доступа к файлу",
    "FileNotFoundError": "файл не найден",
    "URLError": "не удалось загрузить данные по сети",
    "ConnectionError": "сбой сетевого соединения",
    "HTTPError": "сервер отклонил запрос",
    "OperationalError": "ошибка базы данных",
    "WARNING": "предупреждение в журнале",
    "ERROR": "ошибка в журнале",
}


class DiagnosticsMiddleware(BaseMiddleware):
    def __init__(self, state=bot_diagnostics):
        self.state = state

    async def __call__(self, handler, event, data):
        self.state.update_received()
        try:
            return await handler(event, data)
        except Exception as error:
            self.state.record_error("Обработка сообщения", error)
            raise


def allowed(owner, message):
    return (is_admin(owner) and isinstance(message, Message)
            and message.chat.type == "private" and message.chat.id == owner)


def when(value):
    return value.astimezone().strftime("%d.%m.%Y %H:%M:%S %z") if value else "ещё не было после запуска"


def format_diagnostics(state):
    info = state.snapshot()
    seconds = max(0, int((info["now"] - info["started_at"]).total_seconds()))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    products, questions = catalog.CATALOG_CACHE, catalog.QUESTIONS_CACHE
    loaded = products is not None and info["catalog_source"] != "none"
    source = {"network": "Google Sheets", "snapshot": "локальная копия", "none": "не загружен"}
    outcome = ("отменена" if info["last_result"] is None
               else "успешно" if info["last_result"] else "ошибка; прежние данные сохранены")
    if not loaded:
        outcome = "ошибка; каталог недоступен" if info["last_result"] is False else outcome
    if info["refreshing"]:
        outcome = "выполняется"
    lines = ["🩺 Диагностика бота", "", f"Запуск: {when(info['started_at'])}",
             f"Время работы: {days} д. {hours} ч. {minutes} мин.",
             f"Последнее входящее обновление Telegram: {when(info['last_update'])}", "",
             f"Успешное обновление Google Sheets: {when(info['last_success'])}",
             f"Последняя попытка: {when(info['last_attempt'])}"]
    if info["last_attempt"]:
        lines.append("Результат: " + outcome)
    if info["refreshing"]:
        lines.append("⏳ Обновление таблиц выполняется.")
    lines.extend([f"Источник каталога: {source[info['catalog_source']] if loaded else 'не загружен'}",
                  f"Товаров в памяти (для клиентов): {len(products) if loaded else 0}",
                  f"Категорий: {products['Категория'].nunique() if loaded and 'Категория' in products.columns else 0}",
                  f"Правил вопросов: {len(questions) if questions is not None else 0}", "",
                  "Последние ошибки и предупреждения с запуска:"])
    if not info["errors"]:
        lines.append("Не зарегистрированы.")
    for error in info["errors"]:
        repeats = f" (×{error.count})" if error.count > 1 else ""
        hint = f" — {ERROR_HINTS[error.kind]}" if error.kind in ERROR_HINTS else ""
        lines.append(f"• {when(error.at)} · {error.source} · {error.kind}{hint}{repeats}")
    return "\n".join(lines)


async def show(message):
    await message.answer(format_diagnostics(bot_diagnostics), parse_mode=None,
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                             InlineKeyboardButton(text="🔄 Обновить отчёт", callback_data="diag:refresh")
                         ], [InlineKeyboardButton(text="◀️ Админка", callback_data="am:home")]]))


@router.message(Command("diagnostics", "status"))
@router.message(F.text == DIAGNOSTICS)
async def diagnostics(message: Message):
    if not message.from_user or not allowed(message.from_user.id, message):
        await message.answer("Диагностика доступна только администратору в личном чате.")
        return
    await show(message)


@router.callback_query(F.data == "diag:refresh")
async def refresh(callback: CallbackQuery):
    if not allowed(callback.from_user.id, callback.message):
        await callback.answer("Доступно только администратору в личном чате", show_alert=True)
        return
    await callback.answer()
    await show(callback.message)
