"""Голос: настоящий Dispatcher и workflow guard, подменено только распознавание/сеть."""
import asyncio
import io
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiogram.types import Update

from config import ADMIN_ID, ITEM_MENU_SEARCH, ITEM_MENU_DELIVERY
from handlers import search_refinement
from handlers.voice import VoiceInputMiddleware, VoiceDispatchGuard
from keyboards.main_menu import ADMIN, FAVORITES, REFINE_SEARCH, LEGACY_REFINE_SEARCH
from keyboards.admin_menu import ADMIN_TITLE, DELIVERY, EXIT_ADMIN, CUSTOMERS, ORDERS, PAYMENTS, OVERDUE, NEW_ORDER
from services import conversation
from services.voice_commands import COMMANDS, navigation, navigation_error
from services.voice_commands import search_command
from services.voice_search import normalize_spoken_search
from services.voice_context import VoiceContexts, ScreenObserver
from services.voice_transcription import VoiceBuffer, VoiceBusy, VoiceTranscriber, VoiceUnavailable
from services.voice_worker import InvalidVoice, decode_voice, transcribe
import test_admin_mode as admin_tests


def audio(seconds=1, rate=16000):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\0\0" * int(seconds * rate))
    return output.getvalue()


class VoiceServiceTests(unittest.TestCase):
    def test_search_commands_extract_query_after_checking_menu_targets(self):
        for prefix in ("найди", "найдите", "покажи", "покажите", "пришли", "пришлите", "поиск", "поиск мебели",
                       "начать поиск", "начни поиск", "начните поиск"):
            with self.subTest(prefix=prefix):
                phrase = prefix + " угловой диван"
                self.assertIsNone(navigation(phrase))
                self.assertEqual(search_command(phrase), "угловой диван")
        self.assertEqual(navigation("покажи избранное").text, FAVORITES)
        self.assertEqual(navigation("Покажи. Избранное.").text, FAVORITES)
        self.assertEqual(search_command("Найди. Угловой диван."), "угловой диван")
        for prefix in ("открой", "перейди в", "зайди в", "зайдите в"):
            self.assertTrue(navigation(prefix + " админку").admin_only)
        self.assertIsNone(search_command("диван Найди"))
        self.assertIsNone(search_command("начни поисковый запрос"))
        self.assertIsNone(search_command("начни поискать диван"))
        for phrase in ("Начать поиск", "Начни поиск", "Начните поиск"):
            self.assertEqual(navigation(phrase).screen, "search")
            self.assertEqual(search_command(phrase), "")
        self.assertEqual(search_command("Начните поиск: угловой диван."), "угловой диван")

    def test_spoken_text_preparation_does_not_create_phantom_model(self):
        import pandas as pd
        from services.unified_search import parse_search_request
        frame = pd.DataFrame([{"ID": "TEST", "Название": "Милан", "Категория": "Диван",
                               "Подкатегория": "Прямой", "Цвет": "хаки", "Цена": 40000}])
        for text in ("Прямой диван. Цвет хаки. До 60 тысяч.",
                     "Прямой диван цветхаки до 60 тысяч рублей.",
                     "Прямой диван цветхаки до60тысяч рублей."):
            with self.subTest(text=text):
                query = normalize_spoken_search(text, frame)
                with patch("services.query_parser.get_catalog", return_value=frame):
                    params = parse_search_request(frame, query, allow_llm=False).params
                self.assertEqual(params["category"], "диван")
                self.assertEqual(params["sub_category"], "прямой")
                self.assertEqual(params["color"], "хаки")
                self.assertEqual(params["max_price"], 60000)
                self.assertNotIn("name", params)

    def test_voice_normalization_preserves_models_and_decimal_dimensions(self):
        for text, expected in (("Милан длина 1.5 м до 30,5 тысячи", "Милан длина 1.5 м до 30500"),
                               ("Цветочный диван до 60 тыс.", "Цветочный диван до 60000"),
                               ("до 1 200 тысяч", "до 1200000"), ("MIC00436", "MIC00436")):
            with self.subTest(text=text):
                self.assertEqual(normalize_spoken_search(text), expected)

    def test_navigation_is_whole_phrase_not_substring(self):
        for phrase in ("Открой избранное", "перейди в избранное", "Избранное.",
                       "Пожалуйста, открой избранное!", "Открой избранное, пожалуйста"):
            self.assertEqual(navigation(phrase).text, FAVORITES)
        self.assertEqual(navigation("перейди в главное меню").screen, "home")
        self.assertEqual(navigation("Откройте админку").screen, "admin")
        self.assertEqual(navigation("Покажи варианты").screen, "search")
        for phrase in ("диван избранное", "найди шкаф", "удали клиента", "/edit_product 125", "назад"):
            self.assertIsNone(navigation(phrase))
        self.assertEqual(navigation("назад", "search").text, "⬅ Назад")
        for phrase in ("Изменить поиска", "Изменить поиск", "Измени поиск", "Уточнить поиск"):
            self.assertEqual(navigation(phrase).text, REFINE_SEARCH)

    def test_navigation_mode_is_independent_of_screen_and_admin_rights(self):
        for phrase in COMMANDS:
            for mode in ("client", "admin"):
                for screen in ("home", "search", "favorites", "catalog", "collections", "admin", "delivery"):
                    with self.subTest(phrase=phrase, mode=mode, screen=screen):
                        command = navigation(phrase, screen, mode=mode)
                        self.assertIsNotNone(command)
                        if command.admin_only:
                            self.assertIsNotNone(navigation_error(command, mode, False))
                            self.assertEqual(navigation_error(command, mode, True) is None,
                                             mode == "admin" or command.mode_switch)
                        elif command.client_only:
                            self.assertEqual(navigation_error(command, mode, True) is None, mode == "client")
                        else:
                            self.assertIsNone(navigation_error(command, mode, False))
        self.assertEqual(navigation("Главное меню", mode="admin").screen, "admin")
        self.assertEqual(navigation("Главное меню", mode="client").screen, "home")
        self.assertTrue(navigation("Открой доставку", mode="admin").admin_only)
        self.assertTrue(navigation("Открой доставку", mode="client").client_only)
        self.assertEqual(navigation("Новый заказ", mode="admin").text, NEW_ORDER)

    def test_buffer_rejects_size_overrun(self):
        with patch("services.voice_transcription.MAX_VOICE_BYTES", 10), VoiceBuffer() as buffer:
            buffer.write(b"12345")
            with self.assertRaises(InvalidVoice):
                buffer.write(b"123456")
            self.assertEqual(buffer.getvalue(), b"12345")

    def test_decoded_duration_is_checked_even_if_telegram_metadata_lies(self):
        self.assertEqual(decode_voice(audio(1), 2).shape, (16000,))
        self.assertEqual(decode_voice(audio(1, rate=48000), 2).shape, (16000,))
        for data in (b"bad audio", audio(0.1), audio(3)):
            with self.assertRaises(InvalidVoice):
                decode_voice(data, 2)

    def test_empty_recognition_and_silence_do_not_become_commands(self):
        model = Mock()
        model.transcribe.return_value = ([], None)
        with self.assertRaises(InvalidVoice):
            transcribe(model, [])
        model.transcribe.return_value = ([SimpleNamespace(text=" Главное меню ", no_speech_prob=0.1)], None)
        self.assertEqual(transcribe(model, []), "Главное меню")
        model.transcribe.return_value = ([SimpleNamespace(text="Открой избранное", no_speech_prob=0.9)], None)
        with self.assertRaises(InvalidVoice):
            transcribe(model, [])

    def test_screen_cache_is_bounded(self):
        contexts = VoiceContexts(limit=2)
        old = contexts.begin((1, 1))
        contexts.begin((2, 2))
        contexts.begin((3, 3))
        self.assertNotIn((1, 1), contexts.items)
        self.assertIsNot(contexts.get((1, 1)), old)


class VoiceQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_limit_and_timeout_release_worker(self):
        service = VoiceTranscriber({}, timeout=0.02, queue_size=1)
        service.process, service.connection = Mock(), Mock()
        entered, release = threading.Event(), threading.Event()
        def exchange(*args):
            entered.set()
            release.wait(timeout=1)
            return "ok", "Текст"
        with patch.object(service, "exchange", side_effect=exchange), patch.object(service, "stop") as stop:
            task = asyncio.create_task(service.recognize(b"audio"))
            try:
                await asyncio.to_thread(entered.wait, 1)
                with self.assertRaises(VoiceBusy):
                    await service.recognize(b"second")
                with self.assertRaises(VoiceUnavailable):
                    await task
                stop.assert_called_once()
            finally:
                release.set()
        self.assertEqual(service.pending, 0)

    async def test_invalid_payload_and_closed_service(self):
        service = VoiceTranscriber({})
        with self.assertRaises(InvalidVoice):
            await service.recognize(b"")
        await service.close()
        with self.assertRaises(VoiceUnavailable):
            await service.recognize(b"audio")

    async def test_shutdown_cancels_inflight_recognition_and_waiting_queue(self):
        service = VoiceTranscriber({}, timeout=60, queue_size=2)
        service.process, service.connection = Mock(), Mock()
        entered, release = threading.Event(), threading.Event()
        def exchange(*args):
            entered.set()
            release.wait(timeout=2)
            return "ok", "Текст"
        with patch.object(service, "exchange", side_effect=exchange), patch.object(service, "stop") as stop:
            first = asyncio.create_task(service.recognize(b"first"))
            await asyncio.to_thread(entered.wait, 1)
            second = asyncio.create_task(service.recognize(b"second"))
            await asyncio.sleep(0)
            try:
                await service.close()
                self.assertTrue(first.cancelled())
                self.assertTrue(second.cancelled())
                self.assertEqual(service.pending, 0)
                self.assertFalse(service.requests)
                self.assertTrue(stop.called)
            finally:
                release.set()


class VoiceRoutingTests(admin_tests.AdminModeRoutingTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.stack.enter_context(patch("handlers.dialog.log_search"))
        self.stack.enter_context(patch("services.search.log_search"))
        self.contexts = VoiceContexts()
        voice = VoiceInputMiddleware(self.contexts)
        for manager in (self.dp.message.outer_middleware, self.dp.callback_query.outer_middleware):
            manager.unregister(self.guard)
            manager.register(voice)
            manager.register(self.guard)
            manager.register(VoiceDispatchGuard(self.contexts))
        self.bot.session.middleware(ScreenObserver(self.contexts))
        self.engine = SimpleNamespace(recognize=AsyncMock(return_value="главное меню"))
        self.dp["voice_transcriber"] = self.engine
        async def download(file_id, *, destination, **kwargs):
            destination.write(b"audio")
            destination.seek(0)
            return destination
        self.bot.download = AsyncMock(side_effect=download)
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        self.routers = (search_refinement.router, *self.routers)
        self.dp.include_routers(*self.routers)

    async def say(self, text, *, user=1, **kwargs):
        self.engine.recognize.return_value = text
        voice = {"file_id": "voice", "file_unique_id": "unique", "duration": 4, "file_size": 200}
        return await self.send(user=user, voice=voice, **kwargs)

    def screen(self, user=1):
        return self.contexts.get((user, user)).name

    async def test_screenshot_favorites_command_from_every_client_screen(self):
        session = conversation.create_session(1)
        session["query"] = {"category": "диван", "max_price": 60000}
        for screen in ("home", "search", "favorites", "catalog", "collections", "delivery", "credit", "manager"):
            with self.subTest(screen=screen):
                self.contexts.get((1, 1)).name = screen
                await self.say("Открой избранное.")
                self.assertEqual(self.screen(), "favorites")
                self.assertEqual(session["query"], {"category": "диван", "max_price": 60000})
                self.assertIn("В избранном пока пусто", self.messages[-1].text)

    async def test_admin_sections_require_explicit_entry_even_for_admin(self):
        await self.send("/start", user=ADMIN_ID)
        session = conversation.create_session(ADMIN_ID)
        session["query"] = {"category": "диван"}
        for phrase in ("Клиенты", "Заказы", "Оплаты", "Просрочки", "Новый заказ", "Проверка каталога", "Диагностика"):
            with self.subTest(phrase=phrase):
                await self.say("Открой " + phrase, user=ADMIN_ID)
                self.assertIn("Сначала откройте админку", self.messages[-1].text)
                self.assertEqual(self.mode(), "client")
                self.assertIs(conversation.get_session(ADMIN_ID), session)

    async def test_admin_sections_from_any_admin_screen(self):
        await self.say("Открой админку", user=ADMIN_ID)
        for index, (phrase, label) in enumerate((("клиентов", CUSTOMERS), ("заказы", ORDERS),
                                                ("оплаты", PAYMENTS), ("просрочки", OVERDUE),
                                                ("новый заказ", NEW_ORDER))):
            self.contexts.get((ADMIN_ID, ADMIN_ID)).name = ("home", "search", "favorites", "catalog", "admin")[index]
            await self.say("Открой " + phrase, user=ADMIN_ID)
            self.assertIn(label, self.messages[-1].text)
            self.assertEqual(self.mode(), "admin")
            self.assertIn(EXIT_ADMIN, sum(self.reply_keyboard(), []))

    async def test_home_and_delivery_follow_current_mode(self):
        await self.say("Открой доставку", user=ADMIN_ID)
        self.assertIn("Доставка осуществляется", self.messages[-1].text)
        self.assertEqual(self.mode(), "client")
        await self.say("Главное меню", user=ADMIN_ID)
        self.assertNotIn(EXIT_ADMIN, sum(self.reply_keyboard(), []))
        await self.say("Открой админку", user=ADMIN_ID)
        await self.say("Открой доставку", user=ADMIN_ID)
        self.assertIn(DELIVERY, self.messages[-1].text)
        self.assertNotIn("Доставка осуществляется", self.messages[-1].text)
        await self.say("Главное меню", user=ADMIN_ID)
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)
        self.assertEqual(self.screen(ADMIN_ID), "admin")
        self.assertEqual(self.mode(), "admin")

    async def test_all_client_sections_are_blocked_in_admin_mode(self):
        await self.say("Открой админку", user=ADMIN_ID)
        for phrase in ("Открой избранное", "Открой каталог", "Открой мои подборки", "Условия рассрочки",
                       "Менеджер"):
            with self.subTest(phrase=phrase):
                await self.say(phrase, user=ADMIN_ID)
                self.assertIn("Сначала выйдите из админки", self.messages[-1].text)
                self.assertEqual(self.mode(), "admin")
                self.assertIsNone(conversation.get_session(ADMIN_ID))

    async def test_admin_voice_search_opens_from_menu_and_accepts_followup_queries(self):
        await self.say("Открой админку", user=ADMIN_ID)
        await self.say("Начать поиск", user=ADMIN_ID)
        self.assertEqual(self.screen(ADMIN_ID), "search")
        await self.say("диван до 60 тысяч", user=ADMIN_ID)
        session = conversation.get_session(ADMIN_ID)
        self.assertEqual(session["query"]["max_price"], 60000)
        self.assertEqual(session["search_results"][0]["ID"], "125")
        self.assertIn("adm:price:125", [b.callback_data for b in self.buttons()])
        self.assertNotIn("fav:add:125", [b.callback_data for b in self.buttons()])
        self.assertEqual(self.mode(), "admin")
        await self.say("Главное меню", user=ADMIN_ID)
        self.assertEqual(self.screen(ADMIN_ID), "admin")
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)

    async def test_explicit_admin_voice_search_replaces_readonly_customer_search(self):
        await self.send("/admin", user=ADMIN_ID)
        self.drafts.view(ADMIN_ID, ADMIN_ID, "customer_search", input_mode=True)
        await self.say("Найди диван", user=ADMIN_ID)
        self.assertEqual(self.drafts.input(ADMIN_ID, ADMIN_ID)["action"], "product_search")
        self.assertEqual(conversation.get_session(ADMIN_ID)["search_results"][0]["ID"], "125")
        self.assertEqual(self.screen(ADMIN_ID), "search")

    async def test_admin_voice_refinement_uses_existing_budget_handler(self):
        await self.send("/admin", user=ADMIN_ID)
        await self.say("Найди диван", user=ADMIN_ID)
        await self.say("Измени поиск", user=ADMIN_ID)
        state = conversation.get_session(ADMIN_ID)["refinement"]
        await self.press(f"rf:{state['token']}:custom", user=ADMIN_ID, message=self.messages[-1])
        await self.say("до 30000", user=ADMIN_ID)
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["max_price"], 30000)
        self.assertEqual(self.mode(), "admin")

    async def test_voice_dimensions_refinement_replaces_sizes_in_both_modes(self):
        for user in (1, ADMIN_ID):
            with self.subTest(user=user):
                if user == ADMIN_ID:
                    await self.say("Открой админку", user=user)
                await self.say("Найди диван", user=user)
                session = conversation.get_session(user)
                session["query"]["max_height_cm"] = 120
                await self.say("Измени поиск", user=user)
                state = session["refinement"]
                await self.press(f"rf:{state['token']}:open:dimensions", user=user, message=self.messages[-1])
                await self.say("Длина от 2 до 3 метров, ширина до 2 метров.", user=user)
                self.assertEqual(session["query"]["min_length_cm"], 200)
                self.assertEqual(session["query"]["max_length_cm"], 300)
                self.assertEqual(session["query"]["max_width_cm"], 200)
                self.assertNotIn("max_height_cm", session["query"])
                self.assertEqual(session["query"]["category"], "диван")
                self.assertEqual(self.mode(user), "admin" if user == ADMIN_ID else "client")

    async def test_voice_island_model_without_category_finds_only_island(self):
        self.products.loc[self.products.index[0], ["Название", "Категория", "Подкатегория"]] = ["Анна", "Кухня", "Островок"]
        self.products.loc[self.products.index[1], ["Название", "Категория", "Подкатегория"]] = ["Анна", "Кухня", "Прямой"]
        await self.say("Найди островок Анна")
        session = conversation.get_session(1)
        self.assertEqual(session["query"]["sub_category"], "островок")
        self.assertEqual(session["query"]["category"], "кухня")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], [str(self.products.iloc[0]["ID"])])

    async def test_stale_admin_voice_waiting_for_guard_does_not_replace_selected_input(self):
        await self.send("/admin", user=ADMIN_ID)
        self.drafts.view(ADMIN_ID, ADMIN_ID, "customer_search", input_mode=True)
        original = conversation.create_session(ADMIN_ID)
        original["query"] = {"name": "Сохранить"}
        entered = asyncio.Event()

        async def recognize(_):
            entered.set()
            return "Найди диван"

        self.engine.recognize.side_effect = recognize
        lock = self.admin.lock(ADMIN_ID)
        await lock.acquire()
        task = asyncio.create_task(self.say("ignored", user=ADMIN_ID))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            # Новый update меняет ревизию до получения предыдущим owner-lock.
            await self.send(ADMIN, user=ADMIN_ID)
        finally:
            lock.release()
            await task
        self.assertEqual(self.drafts.input(ADMIN_ID, ADMIN_ID)["action"], "customer_search")
        self.assertIs(conversation.get_session(ADMIN_ID), original)
        self.assertIn("Раздел изменился", self.messages[-1].text)

    async def test_user_commands_prompt_for_existing_draft_without_changes(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        for phrase in ("Открой избранное", "Открой каталог", "найди диван", "Начать поиск дивана"):
            await self.say(phrase, user=ADMIN_ID)
            self.assertIn("незавершённая операция", self.messages[-1].text)
            self.assertTrue(self.prompt_data("continue").startswith("ap:"))
            self.assertTrue(self.prompt_data("cancel").startswith("ap:"))
            self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
            self.assertEqual(self.mode(), "admin")
            self.assertIsNone(conversation.get_session(ADMIN_ID))
        self.assertEqual(self.sheets.writes, [])

    async def test_actual_transcription_is_visible_when_no_command_matches(self):
        await self.say("Избрание")
        self.assertIn("🎙 Распознано: Избрание", [message.text for message in self.messages])
        self.assertIn("сначала откройте", self.messages[-1].text)

    async def test_search_command_opens_search_from_client_menu_and_discards_old_conditions(self):
        for index, prefix in enumerate(("найди", "покажи", "пришли", "поиск",
                                        "начать поиск", "начни поиск", "начните поиск")):
            await self.send("🏠 Главное меню" if index % 2 == 0 else FAVORITES)
            old = conversation.create_session(1)
            old["query"] = {"category": "кухня", "max_price": 1, "name": "Ненужная старая модель"}
            await self.say(prefix + " угловой диван")
            session = conversation.get_session(1)
            self.assertIsNot(session, old)
            self.assertEqual(session["query"]["category"].casefold(), "диван")
            self.assertEqual(session["query"]["sub_category"].casefold(), "угловой")
            self.assertNotIn("name", session["query"])
            self.assertNotIn("max_price", session["query"])
            self.assertEqual(self.screen(), "search")

    async def test_start_search_with_screenshot_parameters_from_home(self):
        self.products.loc[0, "Цвет"] = "хаки"
        self.products.loc[0, "Подкатегория"] = "Прямой"
        with patch("handlers.voice.normalize_spoken_search", wraps=normalize_spoken_search) as prepare:
            await self.say("Начать поиск дивана прямой цвет хаки до 60 000 рублей.")
        # Проверяем передачу всех параметров без команды в существующий поиск.
        self.assertEqual(prepare.call_args.args[0], "дивана прямой цвет хаки до 60 000 рублей")
        session = conversation.get_session(1)
        self.assertEqual(self.screen(), "search")
        self.assertEqual(session["query"]["color"], "хаки")
        self.assertEqual(session["query"]["max_price"], 60000)
        self.assertNotIn("name", session["query"])
        self.assertEqual(session["search_results"][0]["ID"], "125")

    async def test_screenshot_voice_phrase_passes_clean_attributes_to_existing_search(self):
        self.products.loc[0, "Цвет"] = "хаки"
        self.products.loc[0, "Подкатегория"] = "Прямой"
        await self.send(ITEM_MENU_SEARCH)
        await self.say("Прямой диван. Цветхаки. До 60 тысяч рублей.")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["max_price"], 60000)
        self.assertEqual(query["color"], "хаки")
        self.assertNotIn("name", query)
        self.assertEqual(conversation.get_session(1)["search_results"][0]["ID"], "125")

    async def test_show_favorites_and_go_into_admin_are_navigation(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.say("Покажи избранное")
        self.assertEqual(self.screen(), "favorites")
        self.assertEqual(conversation.get_session(1)["query"], {})
        await self.say("Зайди в админку", user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        for prefix in ("найди", "начать поиск", "начни поиск", "начните поиск"):
            await self.say(prefix + " угловой диван", user=ADMIN_ID)
            self.assertEqual(self.mode(), "admin")
            self.assertEqual(self.screen(ADMIN_ID), "search")
            self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["category"], "диван")

    async def test_explicit_search_preserves_unfinished_admin_draft(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        for prefix in ("Покажи", "Начать поиск", "Начни поиск", "Начните поиск"):
            await self.say(prefix + " угловой диван", user=ADMIN_ID)
            self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
            self.assertEqual(self.sheets.writes, [])
            self.assertIsNone(conversation.get_session(ADMIN_ID))

    async def test_manual_text_does_not_use_voice_preparation(self):
        with patch("handlers.voice.normalize_spoken_search", side_effect=AssertionError("Voice only")):
            await self.send(ITEM_MENU_SEARCH)
            await self.send("диван")
        self.assertEqual(conversation.get_session(1)["search_results"][0]["ID"], "125")

    async def test_voice_starts_search_then_reuses_existing_query_handler(self):
        await self.say("диван")
        self.assertIsNone(conversation.get_session(1))
        self.assertIn("сначала откройте", self.messages[-1].text)
        await self.say("Начать поиск")
        self.assertEqual(self.screen(), "search")
        await self.say("диван")
        session = conversation.get_session(1)
        self.assertEqual(session["query"]["category"].casefold(), "диван")
        self.assertEqual(session["search_results"][0]["ID"], "125")

    async def test_favorites_navigation_preserves_search_but_blocks_voice_query(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван")
        session = conversation.get_session(1)
        query = dict(session["query"])
        await self.say("Открой избранное")
        self.assertEqual(self.screen(), "favorites")
        await self.say("кухня")
        self.assertEqual(session["query"], query)
        self.assertIn("сначала откройте", self.messages[-1].text)
        await self.say("Перейди в главное меню")
        self.assertEqual(self.screen(), "home")

    async def test_catalog_delivery_and_old_inline_main_menu_update_context(self):
        await self.say("открой каталог")
        self.assertEqual(self.screen(), "catalog")
        await self.press("product:menu")
        self.assertEqual(self.screen(), "home")
        await self.send(ITEM_MENU_DELIVERY)
        self.assertEqual(self.screen(), "delivery")
        await self.say("диван")
        self.assertIsNone(conversation.get_session(1)["query"].get("category"))

    async def test_admin_navigation_never_becomes_product_search(self):
        await self.say("Открой админку", user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        await self.say("диван", user=ADMIN_ID)
        self.assertIsNone(conversation.get_session(ADMIN_ID))
        await self.say("Открой избранное", user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertIn("Сначала выйдите", self.messages[-1].text)
        await self.say("Главное меню", user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        await self.say("Выйти из админки", user=ADMIN_ID)
        self.assertEqual(self.mode(), "client")

    async def test_non_admin_cannot_open_admin_section_by_voice(self):
        for phrase in ("Открой админку", "Открой заказы", "Открой клиенты"):
            await self.say(phrase)
            self.assertIn("только администратору", self.messages[-1].text)
        self.assertEqual(self.mode(1), "client")

    async def test_voice_does_not_fill_price_and_navigation_preserves_draft(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        await self.say("30к", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertIn("пока не подключено", self.messages[-1].text)
        await self.say("Открой избранное", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertIn("незаверш", self.messages[-1].text)
        await self.say("Выйти из админки", user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_changed_context_during_recognition_discards_result(self):
        await self.send(ITEM_MENU_SEARCH)
        async def recognize(_):
            await self.send(FAVORITES)
            return "диван"
        self.engine.recognize.side_effect = recognize
        await self.say("ignored")
        self.assertEqual(self.screen(), "favorites")
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertIn("изменились", self.messages[-1].text)

    async def test_other_user_navigation_does_not_discard_recognition(self):
        await self.send(ITEM_MENU_SEARCH)
        async def recognize(_):
            await self.send(FAVORITES, user=2)
            return "диван"
        self.engine.recognize.side_effect = recognize
        await self.say("ignored")
        self.assertEqual(conversation.get_session(1)["query"]["category"].casefold(), "диван")

    async def test_group_voice_and_excessive_duration_are_not_downloaded(self):
        await self.say("избранное", chat_type="group")
        await self.send(user=1, voice={"file_id": "voice", "file_unique_id": "u", "duration": 61})
        self.bot.download.assert_not_awaited()
        self.engine.recognize.assert_not_awaited()

    async def test_duplicate_voice_update_is_processed_once(self):
        original = await self.say("Главное меню")
        await self.dp.feed_update(self.bot, Update(update_id=10000, message=original))
        self.engine.recognize.assert_awaited_once()

    async def test_custom_search_budget_accepts_voice_through_original_handler(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван")
        await self.send(REFINE_SEARCH)
        token = conversation.get_session(1)["refinement"]["token"]
        await self.press(f"rf:{token}:custom")
        await self.say("до 30000")
        self.assertEqual(conversation.get_session(1)["query"]["max_price"], 30000)

    async def test_model_voice_reply_edits_existing_query_without_search_parser(self):
        session = conversation.create_session(1)
        session["query"] = {"category": "диван", "name": "свет", "max_price": 60000}
        await self.say("Измени поиск")
        state = session["refinement"]
        await self.press(f"rf:{state['token']}:open:name")
        with patch("handlers.voice.normalize_spoken_search", side_effect=AssertionError("Model is a field")):
            await self.say("Милан")
        self.assertEqual(session["query"], {"category": "диван", "name": "милан", "max_price": 60000})
        self.assertEqual(session["search_results"][0]["ID"], "125")

    async def test_renamed_and_legacy_buttons_preserve_admin_draft(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        for label in (REFINE_SEARCH, LEGACY_REFINE_SEARCH):
            await self.send(label, user=ADMIN_ID)
            self.assertIn("незавершённая операция", self.messages[-1].text)
            self.assertEqual(self.editor.store.get(ADMIN_ID), draft)

    async def test_engine_failure_preserves_search(self):
        await self.send(ITEM_MENU_SEARCH)
        before = dict(conversation.get_session(1)["query"])
        self.engine.recognize.side_effect = VoiceUnavailable("Временно недоступно")
        await self.say("ignored")
        self.assertEqual(conversation.get_session(1)["query"], before)
        self.assertIn("Временно недоступно", self.messages[-1].text)

    async def test_unrecognized_navigation_never_turns_into_product_query(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.say("Открой избрены")
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertIn("Не удалось определить раздел", self.messages[-1].text)

    async def test_client_draft_voice_does_not_write_data(self):
        from keyboards.main_menu import ADMIN
        await self.send(ADMIN, user=ADMIN_ID)
        draft = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_customer", {"text": "Сохранённый ввод"})
        await self.say("Иванов Иван", user=ADMIN_ID)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
        self.assertIn("пока не подключено", self.messages[-1].text)

    async def test_rights_revoked_during_recognition_discard_navigation(self):
        await self.send("/admin", user=ADMIN_ID)
        async def recognize(_):
            self.stack.enter_context(patch("config.ADMIN_IDS", []))
            return "Открой заказы"
        self.engine.recognize.side_effect = recognize
        await self.say("ignored", user=ADMIN_ID)
        self.assertIn("изменились", self.messages[-1].text)

    async def test_navigation_during_recognized_text_delivery_also_discards_query(self):
        await self.send(ITEM_MENU_SEARCH)
        transport = self.bot.session.make_request.side_effect
        async def changed(bot, method, **kwargs):
            if (getattr(method, "text", "") or "").startswith("🎙 Распознано:"):
                await self.send(FAVORITES)
            return await transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = changed
        await self.say("диван")
        self.assertEqual(conversation.get_session(1)["query"], {})
        self.assertIn("не применено", self.messages[-1].text)

    async def test_second_voice_while_busy_does_not_invalidate_first(self):
        await self.send(ITEM_MENU_SEARCH)
        entered, release = asyncio.Event(), asyncio.Event()
        async def recognize(_):
            entered.set()
            await release.wait()
            return "диван"
        self.engine.recognize.side_effect = recognize
        first = asyncio.create_task(self.say("ignored"))
        await entered.wait()
        try:
            await self.say("ignored")
            self.assertIn("Дождитесь", self.messages[-1].text)
        finally:
            release.set()
            await first
        self.engine.recognize.assert_awaited_once()
        self.assertEqual(conversation.get_session(1)["query"]["category"].casefold(), "диван")
