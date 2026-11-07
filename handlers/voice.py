"""Один голосовой вход до workflow guard; обработчики получают обычный текст."""
import asyncio
import logging

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, User

from config import is_admin
from services.catalog import get_catalog
from services.conversation import get_session, clear_session, create_session
from services.voice_commands import (HOME, SEARCH, NEW_CUSTOMER, navigation, navigation_error,
                                     navigation_intent, requested_screen, search_command, new_customer_command)
from services.voice_context import VoiceContexts, interaction
from services.voice_search import normalize_spoken_search
from services.voice_transcription import MAX_VOICE_BYTES, VoiceBuffer, VoiceUnavailable
from services.voice_worker import InvalidVoice

logger = logging.getLogger(__name__)


class VoiceInputMiddleware(BaseMiddleware):
    def __init__(self, contexts: VoiceContexts, *, max_seconds=60, max_pending=3):
        self.contexts, self.max_seconds = contexts, max_seconds
        self.max_pending, self.pending = max_pending, set()

    @staticmethod
    def status(owner, chat, data):
        service = data.get("admin_workflows")
        if service is None or not service.store.known(owner):
            return "client", (), is_admin(owner)
        mode = service.store.session(owner, chat)["mode"]
        active = tuple((item.kind, item.token, item.revision, item.target["fingerprint"])
                       for item in service.active(owner, chat))
        return mode, active, is_admin(owner)

    @staticmethod
    def signature(state, status, session):
        return (state.revision, state.name, status, id(session),
                session.get("search_revision", 0) if session else None)

    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        user = event.from_user
        if not isinstance(message, Message) or not user:
            return await handler(event, data)
        if message.chat.type != "private" or message.chat.id != user.id:
            if isinstance(event, Message) and event.voice:
                await event.answer("Голосовой ввод доступен в личном чате с ботом.")
                return
            return await handler(event, data)
        key = (user.id, message.chat.id)
        state = self.contexts.get(key)
        if isinstance(event, Message) and event.voice:
            if event.message_id in state.seen_voice:
                return
            state.seen_voice.append(event.message_id)
            if key in self.pending:
                return await event.answer("Дождитесь обработки предыдущего голосового сообщения.")
            if len(self.pending) >= self.max_pending:
                return await event.answer("Распознавание занято. Повторите чуть позже или напишите текстом.")
        state = self.contexts.begin(key)
        if isinstance(event, Message) and event.voice:
            self.pending.add(key)
            try:
                return await self.voice(handler, event, data, key, state)
            finally:
                self.pending.discard(key)
        token = interaction.set((key, state, state.revision, None))
        try:
            return await handler(event, data)
        finally:
            interaction.reset(token)

    async def voice(self, handler, message, data, key, state):
        owner, chat = key
        transcriber = data.get("voice_transcriber")
        if transcriber is None:
            return await message.answer("Голосовой ввод временно недоступен. Напишите текстом.")
        if (message.voice.duration > self.max_seconds
                or (message.voice.file_size or 0) > MAX_VOICE_BYTES):
            return await message.answer(f"Отправьте голосовое сообщение до {self.max_seconds} секунд и 5 МБ.")
        try:
            status = self.status(owner, chat, data)
            if (status[0] == "admin" or status[1]) and not status[2]:
                return await message.answer("Доступ администратора недоступен.")
            session = get_session(owner)
            before = self.signature(state, status, session)
            await message.answer("🎙 Распознаю голосовое сообщение…")
            with VoiceBuffer() as buffer:
                await asyncio.wait_for(message.bot.download(message.voice.file_id, destination=buffer, timeout=20), 25)
                text = await transcriber.recognize(buffer.getvalue())
            if (not isinstance(text, str) or not text.strip() or len(text) > 2000
                    or any(ord(char) < 32 and char not in "\n\r\t" for char in text)):
                raise InvalidVoice("Не удалось разобрать речь. Повторите запись или напишите текстом.")
            text = text.strip()
            if (self.contexts.items.get(key) is not state
                    or before != self.signature(state, self.status(owner, chat, data), get_session(owner))):
                return await message.answer("Раздел или данные изменились во время распознавания. "
                                            "Голосовое сообщение не применено. Повторите его в текущем разделе.")
        except (InvalidVoice, VoiceUnavailable) as error:
            return await message.answer(str(error), parse_mode=None)
        except Exception as error:
            logger.warning("Голосовой ввод недоступен (%s)", type(error).__name__)
            return await message.answer("Не удалось обработать голосовое сообщение. Повторите позже или напишите текстом.")

        await message.answer("🎙 Распознано: " + text, parse_mode=None)
        if (self.contexts.items.get(key) is not state
                or before != self.signature(state, self.status(owner, chat, data), get_session(owner))):
            return await message.answer("Раздел изменился. Голосовое сообщение не применено; повторите его.")

        customer_text = new_customer_command(text)
        command = NEW_CUSTOMER if customer_text is not None else navigation(text, state.name, mode=status[0])
        search_text = search_command(text) if command is None else None
        if search_text == "":
            command = SEARCH
        new_search = search_text is not None and command is None
        # Клиентская команда не должна попадать в административный черновик.
        # Показываем существующий выбор продолжения/отмены под workflow guard.
        pending_navigation = bool(status[1] and status[0] == "admin"
                                  and (customer_text is not None or new_search or command is not None
                                       and (command.client_only or command.screen == "search")))
        if pending_navigation:
            command, new_search = HOME, False
        if command is not None:
            error = navigation_error(command, status[0], status[2])
            if error:
                return await message.answer(error)
            translated, reply = command.text, None
        else:
            if navigation_intent(text):
                return await message.answer("Не удалось определить раздел в команде: «" + text + "». "
                                            "Повторите, например: «Открой избранное», «Главное меню» или «Начать поиск».",
                                            parse_mode=None)
            workflow = data.get("customer_workflow")
            draft = workflow.store.active(owner, chat) if workflow and status[0] == "admin" else None
            customer_input = bool(len(status[1]) == 1 and draft and draft["kind"] == "create_customer"
                                  and draft["stage"] == "collecting" and not draft["payload"].get("ai_parsed")
                                  and not text.startswith("/"))
            if status[1] and not customer_input:
                if draft and draft["kind"] == "create_customer" and draft["payload"].get("ai_parsed"):
                    return await message.answer("Данные клиента уже разобраны. Для исправления нажмите "
                                                "«Изменить данные» и отправьте исправленную форму текстом.")
                return await message.answer("В текущей операции голосовое заполнение пока не подключено. "
                                            "Напишите данные текстом. Черновик сохранён.")
            if not customer_input and ((not new_search and (state.name != "search" or session is None)) or text.startswith("/")):
                return await message.answer("Для голосового поиска сначала откройте «Поиск мебели» "
                                            "или скажите «Начать поиск». Можно также сказать «Открой избранное» "
                                            "или «Главное меню».")
            refinement = (session.get("refinement") or {}) if session and not new_search and not customer_input else {}
            try:
                translated = (text if customer_input or refinement.get("model_prompt") else
                              normalize_spoken_search(search_text if new_search else text, get_catalog()))
            except ValueError:
                return await message.answer("Не удалось разобрать сумму в голосовом запросе. Уточните её текстом.")
            reply = None
            # Именованное поле меняется локально, без повторного разбора запроса.
            prompt = refinement.get("model_prompt") or refinement.get("budget_prompt") or refinement.get("dimensions_prompt")
            if prompt:
                from handlers.search_refinement import BUDGET_PROMPT, MODEL_PROMPT, DIMENSIONS_PROMPT
                reply = Message(message_id=prompt, date=message.date, chat=message.chat,
                                from_user=User(id=message.bot.id, is_bot=True, first_name="Bot"),
                                text=(MODEL_PROMPT if refinement.get("model_prompt") else
                                      DIMENSIONS_PROMPT if refinement.get("dimensions_prompt") else BUDGET_PROMPT)).as_(message.bot)
        try:
            unchanged = (self.contexts.items.get(key) is state
                         and before == self.signature(state, self.status(owner, chat, data), get_session(owner)))
        except Exception:
            unchanged = False
        if not unchanged:
            return await message.answer("Раздел изменился. Голосовое сообщение не применено; повторите его.")
        # Не создаём Update заново: тот же пользователь/чат и прежний workflow guard.
        converted = message.model_copy(update={"voice": None, "text": translated,
                                                "entities": [], "reply_to_message": reply}).as_(message.bot)
        forwarded = dict(data, voice_expected=(key, state, state.revision), voice_new_search=new_search,
                         voice_navigation=command, voice_mode=status[0], voice_pending=pending_navigation,
                         voice_customer_command=customer_text, voice_customer_target=status[1])
        token = interaction.set((key, state, state.revision, None))
        try:
            return await handler(converted, forwarded)
        finally:
            interaction.reset(token)


class VoiceDispatchGuard(BaseMiddleware):
    """После административного guard, до маршрутизации текста и его записи в черновики."""
    def __init__(self, contexts):
        self.contexts = contexts

    async def __call__(self, handler, event, data):
        expected = data.get("voice_expected")
        if expected:
            key, state, revision = expected
            if self.contexts.items.get(key) is not state or state.revision != revision:
                return await event.answer("Раздел изменился. Голосовое сообщение не применено; повторите его.")
            mode, active, admin = VoiceInputMiddleware.status(key[0], key[1], data)
            command = data.get("voice_navigation")
            if mode != data.get("voice_mode") and not (command and command.mode_switch):
                return await event.answer("Режим изменился. Голосовое сообщение не применено; повторите его.")
            if active != data.get("voice_customer_target"):
                return await event.answer("Операция изменилась. Голосовое сообщение не применено; повторите его.")
            if command:
                error = navigation_error(command, mode, admin)
                if error:
                    return await event.answer(error)
            if data.get("voice_pending"):
                if not active:
                    return await event.answer("Операция уже завершена. Повторите команду в текущем разделе.")
                from handlers.admin_mode import pending
                return await pending(event, key[0], data["admin_workflows"])
            if prepare := data.get("prepare_admin_search"):
                prepare()
            if data.get("voice_new_search"):
                if active:
                    return await event.answer("Для поиска товаров сначала завершите или отмените текущую операцию.")
                # Только явная голосовая команда начинает новый поиск; текстовые сценарии не затрагиваются.
                clear_session(key[0])
                create_session(key[0])["search_mode"] = "unified"
        scope = interaction.get()
        if not scope:
            return await handler(event, data)
        token = interaction.set((*scope[:3], requested_screen(event.text or "") if isinstance(event, Message) else None))
        try:
            return await handler(event, data)
        finally:
            interaction.reset(token)
