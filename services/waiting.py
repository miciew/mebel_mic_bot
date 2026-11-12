"""Один временный индикатор на запрос, общий для всех сценариев бота."""
import asyncio
import logging
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import DeleteMessage, EditMessageCaption, EditMessageText, SendAnimation, SendMessage
from aiogram.types import CallbackQuery, FSInputFile, Message

logger = logging.getLogger(__name__)
ANIMATION = Path(__file__).resolve().parents[1] / "assets" / "waiting.gif"
current_waiting = ContextVar("waiting_request", default=None)
internal_request = ContextVar("waiting_internal", default=False)
SEARCH_ACCEPTED = "Запрос принят, ищу товары…"


def search_is_current():
    """После ожидания AI пользователь мог перейти в другой раздел."""
    from services.voice_context import interaction
    screen = interaction.get()
    scope = current_waiting.get()
    if scope and (scope.closed or scope.state.progress_scope is not scope):
        return False
    return not screen or screen[1].revision == screen[2]


def start_search_progress():
    """Запускаем отправку подтверждения, не ожидая Telegram перед поиском."""
    scope = current_waiting.get()
    if scope and not scope.closed and not scope.manager.closed:
        state = scope.state
        if state.progress_scope is scope:
            return
        if state.progress_scope:
            # Новый поиск забирает индикатор; старый AI может ещё завершать поток.
            state.progress_scope.closed = True
            state.holders.discard(state.progress_scope)
        state.progress_scope = scope
        state.loop = asyncio.get_running_loop()
        state.changed = state.changed or asyncio.Event()
        search_stage("Разбираю запрос…")
        if state.render is None:
            state.render = asyncio.create_task(scope.manager._render(state, None))
        if state.progress is None:
            state.progress = asyncio.create_task(scope.manager._progress(state))


def search_stage(text=None, *, slow_text=None):
    """Можно вызывать из AI-потока: ContextVar переносится через to_thread."""
    scope = current_waiting.get()
    if not scope or scope.closed or scope.state.progress_scope is not scope:
        return
    state = scope.state

    def update():
        if scope.closed or state.closed or state.progress_scope is not scope or not search_is_current():
            return
        state.stage, state.slow_text = text or state.stage, slow_text
        state.stage_started = state.loop.time()
        state.changed.set()

    try:
        if asyncio.get_running_loop() is state.loop:
            update()
            return
    except RuntimeError:
        pass
    if not state.loop.is_closed():
        state.loop.call_soon_threadsafe(update)


def normalized(text):
    return " ".join((text or "").split()).rstrip(".…")


# Только служебные фразы: ошибки, подтверждения и пользовательский текст не скрываем.
WAIT_TEXTS = frozenset(map(normalized, (
    "🎙 Распознаю голосовое сообщение…", "🔍 Подбираю подходящие варианты...",
    "Ищу похожую мебель…", "Разбираю описание и проверяю каталог…",
    "Разбираю данные клиента и проверяю поля…", "Сохраняю товар…",
    "Публикую сохранённый товар…", "Сохраняю главное фото…", "Сохраняю медиа…",
    "Сохраняю изменения…", "Проверяю данные…", "Проверяю таблицу…",
)))
BUSY_TEXTS = frozenset(map(normalized, (
    "Дождитесь обработки предыдущего голосового сообщения.",
    "Предыдущая фотография ещё обрабатывается. Дождитесь результата.",
    "Предыдущее действие ещё выполняется. Дождитесь завершения.",
    "Операция уже выполняется. Дождитесь завершения.",
    "Публикация уже выполняется. Дождитесь результата.",
)))


async def show_waiting():
    """Показываем индикатор до синхронного вызова, который не уступает event loop."""
    scope = current_waiting.get()
    if scope and not scope.closed:
        revision = scope.state.revision
        if scope.state.progress_scope:
            await asyncio.sleep(0)
        else:
            await scope.manager.show(scope.state)
        return not scope.closed and scope.state.revision == revision
    return True


@dataclass(eq=False)
class Indicator:
    bot: object
    chat_id: int
    thread_id: int | None = None
    business_id: str | None = None
    holders: set = field(default_factory=set)
    timer: asyncio.Task | None = None
    render: asyncio.Task | None = None
    cleanup: asyncio.Task | None = None
    message: Message | None = None
    sent: bool = False
    closed: bool = False
    revision: int = 0
    progress_scope: object = None
    progress: asyncio.Task | None = None
    loop: object = None
    changed: asyncio.Event | None = None
    stage: str = ""
    slow_text: str | None = None
    stage_started: float = 0


@dataclass(eq=False)
class WaitingScope:
    manager: object
    key: tuple
    state: Indicator
    closed: bool = False


class WaitingIndicators:
    def __init__(self, *, animation=ANIMATION, delay=0.7, timeout=5, slow_after=10):
        self.animation, self.delay, self.timeout = Path(animation), delay, timeout
        self.states, self.messages, self.file_ids = {}, {}, {}
        self.cleanups = set()
        self.closed = False
        self.slow_after = slow_after

    def enter(self, bot, message, owner):
        key = (bot.id, message.chat.id, owner)
        state = self.states.get(key)
        if state is None:
            state = Indicator(bot, message.chat.id, message.message_thread_id, message.business_connection_id)
            self.states[key] = state
        scope = WaitingScope(self, key, state)
        state.revision += 1
        state.holders.add(scope)
        if state.timer is None and not self.closed:
            state.timer = asyncio.create_task(self._delayed(state))
        return scope

    async def _delayed(self, state):
        await asyncio.sleep(self.delay)
        await self.show(state)

    async def show(self, state, method=None):
        if state.closed or self.closed:
            return state.message
        # Создание task без await до присваивания исключает две одновременные отправки.
        if state.render is None:
            state.render = asyncio.create_task(self._render(state, method))
        return await asyncio.shield(state.render)

    async def _render(self, state, method):
        token = internal_request.set(True)
        try:
            options = dict(chat_id=state.chat_id, message_thread_id=state.thread_id,
                           business_connection_id=state.business_id, disable_notification=True)
            if method is not None:
                options.update(reply_markup=method.reply_markup,
                               message_thread_id=method.message_thread_id or state.thread_id,
                               business_connection_id=method.business_connection_id or state.business_id)
            try:
                method = (SendMessage(text=SEARCH_ACCEPTED, **options) if state.progress_scope else
                          SendAnimation(animation=self.file_ids.get(state.bot.id) or FSInputFile(self.animation),
                                        **options))
                result = await asyncio.wait_for(state.bot(method), self.timeout)
                if result.animation:
                    self.file_ids[state.bot.id] = result.animation.file_id
            except Exception as error:
                logger.warning("Индикатор ожидания недоступен (%s)", type(error).__name__)
                if isinstance(method, SendMessage):
                    # При таймауте текст уже мог уйти: не создаём второе сообщение.
                    state.message = Message(message_id=0, date=datetime.now(timezone.utc),
                                            chat={"id": state.chat_id, "type": "private"}).as_(state.bot)
                    return state.message
                try:
                    result = await asyncio.wait_for(state.bot(SendMessage(
                        text=SEARCH_ACCEPTED if state.progress_scope else "Обрабатываю запрос…",
                        **options)), self.timeout)
                except Exception as fallback_error:
                    logger.warning("Индикатор ожидания недоступен (%s)", type(fallback_error).__name__)
                    # Сбой оформления ожидания не должен отменять сохранение/оплату.
                    state.message = Message(message_id=0, date=datetime.now(timezone.utc),
                                            chat={"id": state.chat_id, "type": "private"}).as_(state.bot)
                    return state.message
            state.message, state.sent = result, True
            self.messages[(state.bot.id, state.chat_id, result.message_id)] = state
            return result
        finally:
            internal_request.reset(token)

    async def _progress(self, state):
        """Меняем одно сообщение; ошибки индикатора не прерывают поиск."""
        await asyncio.shield(state.render)
        if not state.sent:
            return
        displayed = SEARCH_ACCEPTED if not state.message.animation else ""
        token = internal_request.set(True)
        try:
            while not state.closed:
                state.changed.clear()
                remaining = self.slow_after - (state.loop.time() - state.stage_started)
                text = state.stage
                if state.slow_text and remaining <= 0:
                    text += "\n" + state.slow_text
                if text and text != displayed:
                    method = (EditMessageCaption(caption=text, parse_mode=None) if state.message.animation else
                              EditMessageText(text=text, parse_mode=None))
                    method.chat_id, method.message_id = state.chat_id, state.message.message_id
                    method.business_connection_id = state.business_id
                    try:
                        await asyncio.wait_for(state.bot(method), self.timeout)
                        displayed = text
                    except Exception as error:
                        logger.warning("Обновление этапа поиска недоступно (%s)", type(error).__name__)
                if state.changed.is_set():
                    continue
                delay = remaining if state.slow_text and remaining > 0 else None
                try:
                    await asyncio.wait_for(state.changed.wait(), delay)
                except asyncio.TimeoutError:
                    pass
        finally:
            internal_request.reset(token)

    def _finish_task(self, state):
        if state.cleanup is None:
            state.closed = True
            state.cleanup = asyncio.create_task(self._finish(state))
            self.cleanups.add(state.cleanup)
            state.cleanup.add_done_callback(self.cleanups.discard)
        return state.cleanup

    async def leave(self, scope):
        if scope.closed:
            return
        scope.closed = True
        state = scope.state
        state.holders.discard(scope)
        if state.holders:
            return
        if self.states.get(scope.key) is state:
            self.states.pop(scope.key)
        # Отмена исходного обработчика не прерывает удаление индикатора.
        await asyncio.shield(self._finish_task(state))

    async def _finish(self, state):
        if state.progress:
            state.progress.cancel()
            with suppress(asyncio.CancelledError):
                await state.progress
        if state.timer:
            state.timer.cancel()
            with suppress(asyncio.CancelledError):
                await state.timer
        if state.render:
            await asyncio.shield(state.render)
        if not state.sent:
            return
        token = internal_request.set(True)
        try:
            for attempt in range(2):
                try:
                    await asyncio.wait_for(state.bot.delete_message(state.chat_id, state.message.message_id), self.timeout)
                    break
                except Exception as error:
                    if attempt:
                        logger.warning("Не удалось удалить индикатор (%s)", type(error).__name__)
                    else:
                        await asyncio.sleep(0.2)
        finally:
            self.messages.pop((state.bot.id, state.chat_id, state.message.message_id), None)
            internal_request.reset(token)

    async def close(self):
        self.closed = True
        states = list(self.states.values())
        self.states.clear()
        tasks = {self._finish_task(state) for state in states} | self.cleanups
        if tasks:
            await asyncio.gather(*tasks)


class WaitingMiddleware(BaseMiddleware):
    def __init__(self, indicators):
        self.indicators = indicators

    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        user = getattr(event, "from_user", None)
        if not isinstance(message, Message) or not user or self.indicators.closed:
            return await handler(event, data)
        scope = self.indicators.enter(message.bot, message, user.id)
        token = current_waiting.set(scope)
        try:
            return await handler(event, data)
        finally:
            current_waiting.reset(token)
            await self.indicators.leave(scope)


class WaitingRequests(BaseRequestMiddleware):
    def __init__(self, indicators):
        self.indicators = indicators

    async def __call__(self, make_request, bot, method):
        if internal_request.get():
            return await make_request(bot, method)
        if isinstance(method, DeleteMessage):
            # Старый код мог удалять текст ожидания сам: GIF живёт до конца всего запроса.
            if (bot.id, method.chat_id, method.message_id) in self.indicators.messages:
                return True
            scope = current_waiting.get()
            if scope and scope.state.progress_scope and method.message_id == 0 and method.chat_id == scope.state.chat_id:
                return True
            if scope and scope.manager is self.indicators and scope.state.message and not scope.state.sent:
                if method.message_id == 0 and method.chat_id == scope.state.chat_id:
                    return True
        scope = current_waiting.get()
        if (isinstance(method, SendMessage) and scope and not scope.closed
                and scope.manager is self.indicators and method.chat_id == scope.state.chat_id):
            text = normalized(method.text)
            if text in WAIT_TEXTS or text in BUSY_TEXTS and len(scope.state.holders) > 1:
                if scope.state.progress_scope:
                    return scope.state.message or Message(
                        message_id=0, date=datetime.now(timezone.utc),
                        chat={"id": scope.state.chat_id, "type": "private"}).as_(bot)
                return await self.indicators.show(scope.state, method)
        return await make_request(bot, method)
