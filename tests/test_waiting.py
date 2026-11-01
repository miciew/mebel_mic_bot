"""Временная GIF: настоящий Bot/Dispatcher, Telegram заменён локальным transport."""
import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.types import CallbackQuery, FSInputFile, Message
from PIL import Image

from services.waiting import ANIMATION, BUSY_TEXTS, WAIT_TEXTS, WaitingIndicators, WaitingMiddleware, WaitingRequests, show_waiting


class WaitingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot("123456:offline-token")
        self.indicators = WaitingIndicators(delay=60, timeout=1)
        self.middleware = WaitingMiddleware(self.indicators)
        self.bot.session.middleware(WaitingRequests(self.indicators))
        self.calls = []
        self.animation_sent = asyncio.Event()
        self.bot.session.make_request = AsyncMock(side_effect=self.transport)

    async def asyncTearDown(self):
        await self.indicators.close()
        await self.bot.session.close()

    async def transport(self, bot, method, **kwargs):
        self.calls.append(method)
        if method.__api_method__ == "deleteMessage":
            return True
        result = Message(message_id=len(self.calls), date=datetime.now(timezone.utc),
                         chat={"id": method.chat_id, "type": "private"},
                         text=getattr(method, "text", None),
                         animation=({"file_id": "cached-animation", "file_unique_id": "loader",
                                     "width": 128, "height": 128, "duration": 1}
                                    if method.__api_method__ == "sendAnimation" else None)).as_(bot)
        if result.animation:
            self.animation_sent.set()
        return result

    def methods(self, name):
        return [call for call in self.calls if call.__api_method__ == name]

    async def run_request(self, work, *, owner=1, chat=None, callback=False):
        message = Message(message_id=100, date=datetime.now(timezone.utc),
                          chat={"id": chat or owner, "type": "private"},
                          from_user={"id": owner, "is_bot": False, "first_name": "User"}, text="request").as_(self.bot)
        event = (CallbackQuery(id="callback", chat_instance="chat", from_user=message.from_user,
                               message=message, data="action").as_(self.bot) if callback else message)
        async def handler(event, data):
            return await work()
        return await self.middleware(handler, event, {})

    async def progress(self, text="Сохраняю товар…", chat=1):
        return await self.bot.send_message(chat, text)

    async def test_asset_is_animated_gif(self):
        with Image.open(ANIMATION) as animation:
            self.assertEqual(animation.format, "GIF")
            self.assertGreater(animation.n_frames, 1)
            animation.seek(animation.n_frames - 1)
            animation.load()

    async def test_fast_response_does_not_flash_animation(self):
        await self.run_request(lambda: self.bot.send_message(1, "Готово"))
        self.assertEqual(len(self.methods("sendAnimation")), 0)
        self.assertFalse(self.indicators.states)

    async def test_explicit_start_is_visible_before_synchronous_work(self):
        async def work():
            await show_waiting()
            self.assertTrue(self.animation_sent.is_set())
            return "synchronous result"
        self.assertEqual(await self.run_request(work), "synchronous result")
        animation = self.methods("sendAnimation")[0]
        self.assertEqual(animation.animation.path, ANIMATION)
        self.assertIsNone(animation.thumbnail)
        self.assertEqual((animation.width, animation.height, animation.duration), (None, None, None))
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_new_request_during_upload_invalidates_old_search(self):
        started, release = asyncio.Event(), asyncio.Event()
        applied = []
        async def upload(bot, method, **kwargs):
            if method.__api_method__ == "sendAnimation":
                started.set()
                await release.wait()
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = upload
        async def old_search():
            if await show_waiting():
                applied.append("old query")
        old = asyncio.create_task(self.run_request(old_search))
        await asyncio.wait_for(started.wait(), 1)
        try:
            await self.run_request(lambda: self.bot.send_message(1, "Новое меню"))
        finally:
            release.set()
            await old
        self.assertEqual(applied, [])
        self.assertEqual(len(self.methods("sendAnimation")), 1)
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_long_request_without_progress_text_uses_animation(self):
        self.indicators.delay = 0
        async def work():
            await asyncio.wait_for(self.animation_sent.wait(), 1)
            await self.bot.send_message(1, "Готово")
        await self.run_request(work)
        self.assertEqual(len(self.methods("sendAnimation")), 1)
        self.assertEqual(self.calls[-1].__api_method__, "deleteMessage")

    async def test_all_progress_phrases_share_one_animation_until_result(self):
        async def work():
            first = None
            for text in WAIT_TEXTS:
                message = await self.progress(text)
                first = first or message
                self.assertEqual(message.message_id, first.message_id)
                await message.delete()  # старый обработчик не должен погасить общую GIF
                self.assertFalse(self.methods("deleteMessage"))
            return await self.bot.send_message(1, "Результат")
        result = await self.run_request(work)
        self.assertEqual(result.text, "Результат")
        self.assertEqual(len(self.methods("sendAnimation")), 1)
        self.assertEqual([method.text for method in self.methods("sendMessage")], ["Результат"])
        self.assertEqual(len(self.methods("deleteMessage")), 1)
        self.assertFalse(self.indicators.messages)

    async def test_exception_removes_animation_without_swallowing_error(self):
        async def work():
            await self.progress()
            raise ValueError("operation failed")
        with self.assertRaisesRegex(ValueError, "operation failed"):
            await self.run_request(work)
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_cancelled_handler_removes_animation(self):
        async def work():
            await self.progress()
            await asyncio.Event().wait()
        task = asyncio.create_task(self.run_request(work))
        await asyncio.wait_for(self.animation_sent.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(self.methods("deleteMessage")), 1)
        self.assertFalse(self.indicators.states)

    async def test_cancellation_during_upload_waits_for_message_id_then_deletes(self):
        upload_started, release = asyncio.Event(), asyncio.Event()
        async def upload(bot, method, **kwargs):
            if method.__api_method__ == "sendAnimation":
                upload_started.set()
                await release.wait()
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = upload
        task = asyncio.create_task(self.run_request(self.progress))
        await asyncio.wait_for(upload_started.wait(), 1)
        task.cancel()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(self.methods("sendAnimation")), 1)
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_duplicate_requests_reuse_indicator_and_cannot_delete_it_early(self):
        release = asyncio.Event()
        async def work():
            await self.progress()
            await release.wait()
        first = asyncio.create_task(self.run_request(work))
        await asyncio.wait_for(self.animation_sent.wait(), 1)
        try:
            for text in BUSY_TEXTS:
                await self.run_request(lambda: self.progress(text))
            self.assertEqual(len(self.methods("sendAnimation")), 1)
            self.assertFalse(self.methods("sendMessage"))
            self.assertFalse(self.methods("deleteMessage"))
        finally:
            release.set()
            await first
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_different_users_in_same_chat_have_separate_indicators(self):
        release = asyncio.Event()
        async def first_work():
            await self.progress()
            await release.wait()
        first = asyncio.create_task(self.run_request(first_work))
        await asyncio.wait_for(self.animation_sent.wait(), 1)
        try:
            await self.run_request(self.progress, owner=2, chat=1)
            self.assertEqual(len(self.methods("sendAnimation")), 2)
            self.assertEqual(len(self.methods("deleteMessage")), 1)
        finally:
            release.set()
            await first
        self.assertEqual(len(self.methods("deleteMessage")), 2)

    async def test_gif_failure_falls_back_to_temporary_text(self):
        async def fail_animation(bot, method, **kwargs):
            if method.__api_method__ == "sendAnimation":
                raise OSError("animation unavailable")
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = fail_animation
        with self.assertLogs("services.waiting", level="WARNING"):
            await self.run_request(self.progress)
        self.assertEqual([method.text for method in self.methods("sendMessage")], ["Обрабатываю запрос…"])
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_both_indicator_failures_do_not_abort_business_operation(self):
        async def unavailable(bot, method, **kwargs):
            if method.__api_method__ == "sendAnimation" or getattr(method, "text", "") == "Обрабатываю запрос…":
                raise OSError("indicator unavailable")
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = unavailable
        async def work():
            message = await self.progress()
            await message.delete()
            return await self.bot.send_message(1, "Данные сохранены")
        with self.assertLogs("services.waiting", level="WARNING"):
            result = await self.run_request(work)
        self.assertEqual(result.text, "Данные сохранены")
        self.assertFalse(self.methods("deleteMessage"))

    async def test_delete_failure_is_retried_and_does_not_change_result(self):
        attempts = 0
        async def fail_delete(bot, method, **kwargs):
            nonlocal attempts
            if method.__api_method__ == "deleteMessage":
                attempts += 1
                raise OSError("delete unavailable")
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = fail_delete
        with self.assertLogs("services.waiting", level="WARNING"):
            result = await self.run_request(self.progress)
        self.assertIsNotNone(result.animation)
        self.assertEqual(attempts, 2)
        self.assertFalse(self.indicators.states)
        self.assertFalse(self.indicators.messages)

    async def test_keyboard_is_preserved_for_photo_search_and_callback(self):
        from keyboards.main_menu import photo_search_menu
        async def work():
            return await self.bot.send_message(1, "Ищу похожую мебель…", reply_markup=photo_search_menu)
        await self.run_request(work, callback=True)
        self.assertEqual(self.methods("sendAnimation")[0].reply_markup, photo_search_menu)

    async def test_cached_file_id_is_used_for_later_requests(self):
        await self.run_request(self.progress)
        await self.run_request(self.progress)
        animations = self.methods("sendAnimation")
        self.assertIsInstance(animations[0].animation, FSInputFile)
        self.assertEqual(animations[1].animation, "cached-animation")

    async def test_errors_confirmation_and_other_chats_are_not_hidden(self):
        async def work():
            await self.bot.send_message(1, "Не удалось сохранить. Повторите операцию.")
            await self.bot.send_message(1, "Подтвердите сохранение")
            await self.progress(chat=2)
        await self.run_request(work)
        self.assertEqual(len(self.methods("sendMessage")), 3)
        self.assertFalse(self.methods("sendAnimation"))

    async def test_shutdown_cleans_an_active_indicator(self):
        release = asyncio.Event()
        async def work():
            await self.progress()
            await release.wait()
        task = asyncio.create_task(self.run_request(work))
        await asyncio.wait_for(self.animation_sent.wait(), 1)
        try:
            await self.indicators.close()
            self.assertEqual(len(self.methods("deleteMessage")), 1)
        finally:
            release.set()
            await task
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_voice_and_product_search_use_one_indicator_through_real_dispatcher(self):
        from test_voice import VoiceRoutingTests
        case = VoiceRoutingTests()
        await case.asyncSetUp()
        try:
            waiting = WaitingMiddleware(self.indicators)
            case.dp.message.outer_middleware._middlewares.insert(0, waiting)
            case.dp.callback_query.outer_middleware._middlewares.insert(0, waiting)
            case.bot.session.middleware(WaitingRequests(self.indicators))
            original = case.transport
            async def transport(bot, method, **kwargs):
                if method.__api_method__ == "sendAnimation":
                    case.calls.append(method)
                    return Message(message_id=9000, date=datetime.now(timezone.utc),
                                   chat={"id": method.chat_id, "type": "private"},
                                   animation={"file_id": "gif", "file_unique_id": "gif", "width": 128,
                                              "height": 128, "duration": 1}).as_(bot)
                return await original(bot, method, **kwargs)
            case.bot.session.make_request.side_effect = transport
            await case.say("Найди диван")
            self.assertEqual(sum(call.__api_method__ == "sendAnimation" for call in case.calls), 1)
            self.assertEqual(sum(call.__api_method__ == "deleteMessage" and call.message_id == 9000
                                 for call in case.calls), 1)
            self.assertTrue(any("Милан" in (message.text or "") for message in case.messages))
            self.assertFalse(any(normalized_text in WAIT_TEXTS for normalized_text in
                                 ((message.text or "").rstrip(".…") for message in case.messages)))
        finally:
            await case.asyncTearDown()
            case.doCleanups()
