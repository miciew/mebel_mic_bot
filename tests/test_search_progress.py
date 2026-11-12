"""Поиск и Telegram работают параллельно; этапы живут в одном сообщении."""
import asyncio
import threading
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pandas as pd
import test_waiting as waiting
from aiogram.types import Message

from services import catalog, conversation, llm
from services.unified_search import SearchRequest
from services.waiting import SEARCH_ACCEPTED, start_search_progress, search_stage


class SearchProgressTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = waiting.WaitingTests.asyncSetUp
    asyncTearDown = waiting.WaitingTests.asyncTearDown
    transport = waiting.WaitingTests.transport
    methods = waiting.WaitingTests.methods
    run_request = waiting.WaitingTests.run_request

    async def until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.005)

    def edits(self):
        return self.methods("editMessageText") + self.methods("editMessageCaption")

    async def test_slow_indicator_does_not_delay_work(self):
        sending, release, working = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def transport(bot, method, **kwargs):
            if method.__api_method__ == "sendMessage" and method.text == SEARCH_ACCEPTED:
                sending.set()
                await release.wait()
            return await self.transport(bot, method, **kwargs)

        self.bot.session.make_request.side_effect = transport

        async def work():
            start_search_progress()
            working.set()
            await release.wait()

        task = asyncio.create_task(self.run_request(work))
        try:
            await asyncio.wait_for(sending.wait(), 1)
            self.assertTrue(working.is_set())
        finally:
            release.set()
            await task
        self.assertEqual(len(self.methods("sendMessage")), 1)
        self.assertFalse(self.methods("sendAnimation"))
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_stages_and_slow_hints_edit_one_message(self):
        self.indicators.slow_after = 0.02

        async def wait_for_text(text):
            await self.until(lambda: any(text in edit.text for edit in self.edits()))

        async def work():
            start_search_progress()
            await wait_for_text("Разбираю запрос")
            await asyncio.sleep(0.03)
            self.assertFalse(any("AI" in edit.text for edit in self.edits()))
            # Настоящий синхронный AI-вызов идёт в потоке с тем же ContextVar.
            entered, release = threading.Event(), threading.Event()

            def complete(**kwargs):
                entered.set()
                if not release.wait(2):
                    raise TimeoutError("test worker was not released")
                return type("Response", (), {"choices": [type("Choice", (), {
                    "message": type("Content", (), {"content": "{}"})(),
                })()]})()

            with patch.object(llm, "MODELS", ["offline"]), patch.object(
                    llm.client.chat.completions, "create", side_effect=complete):
                task = asyncio.create_task(asyncio.to_thread(llm.ask_llm, "system", "user"))
                try:
                    await self.until(entered.is_set)
                    await wait_for_text("AI ещё не ответил")
                finally:
                    release.set()
                    await task
            search_stage("Подбираю товары…")
            await wait_for_text("Подбираю товары")
            search_stage("Отправляю фотографии…", slow_text="Ожидаю файлы…")
            await wait_for_text("Ожидаю файлы")

        await self.run_request(work)
        sent = self.methods("sendMessage")
        self.assertEqual([message.text for message in sent], [SEARCH_ACCEPTED])
        self.assertEqual({edit.message_id for edit in self.edits()}, {1})
        self.assertFalse(self.indicators.states)
        self.assertFalse(self.indicators.messages)

    async def test_indicator_failure_does_not_cancel_search(self):
        async def transport(bot, method, **kwargs):
            if method.__api_method__ == "sendMessage":
                raise OSError("offline")
            return await self.transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = transport

        async def work():
            start_search_progress()
            await asyncio.sleep(0.02)
            return "found"

        self.assertEqual(await self.run_request(work), "found")
        self.assertFalse(self.indicators.states)

    async def test_existing_voice_indicator_is_reused(self):
        async def work():
            await waiting.show_waiting()
            start_search_progress()
            search_stage("Подбираю товары…")
            await self.until(lambda: bool(self.methods("editMessageCaption")))
        await self.run_request(work)
        self.assertEqual(len(self.methods("sendAnimation")), 1)
        self.assertFalse(self.methods("sendMessage"))
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_cancellation_cleans_up_progress_task(self):
        async def work():
            start_search_progress()
            search_stage("Отправляю фотографии…", slow_text="Ожидаю файлы…")
            await asyncio.Event().wait()
        task = asyncio.create_task(self.run_request(work))
        await self.until(lambda: bool(self.edits()))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.indicators.states)
        self.assertEqual(len(self.methods("deleteMessage")), 1)

    async def test_new_query_wins_while_old_parser_runs(self):
        from handlers.unified_search import handle_text
        conversation.clear_session(1)
        self.addCleanup(conversation.clear_session, 1)
        entered, release = threading.Event(), threading.Event()

        def parse(products, text, **kwargs):
            if text == "old":
                entered.set()
                if not release.wait(2):
                    raise TimeoutError("test worker was not released")
            return SearchRequest({"ids": [text]})

        def message(text):
            return Message(message_id=100, date=datetime.now(timezone.utc),
                           chat={"id": 1, "type": "private"},
                           from_user={"id": 1, "is_bot": False, "first_name": "User"}, text=text).as_(self.bot)

        products = pd.DataFrame([{"ID": "old"}, {"ID": "new"}])
        with patch.object(catalog, "CATALOG_CACHE", products), patch(
                "handlers.unified_search.parse_search_request", side_effect=parse), patch(
                "handlers.unified_search.present_results", new_callable=AsyncMock) as present:
            old = asyncio.create_task(self.run_request(lambda: handle_text(message("old"))))
            try:
                await self.until(entered.is_set)
                await self.run_request(lambda: handle_text(message("new")))
                self.assertEqual(conversation.get_session(1)["query"]["ids"], ["new"])
                self.assertFalse(self.indicators.states)
                self.assertEqual(len(self.methods("deleteMessage")), 1)
            finally:
                release.set()
                await old
            self.assertEqual(present.await_count, 1)
            self.assertEqual(conversation.get_session(1)["query"]["ids"], ["new"])
