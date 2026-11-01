"""Голосовые клиенты: настоящий Dispatcher, дисковые черновики, fake AI/Sheets."""
import copy
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.types import Update

from config import ADMIN_ID
from handlers.admin_middleware import AdminWorkflowMiddleware
from handlers.voice import VoiceInputMiddleware, VoiceDispatchGuard
from services.crm.customer_edit import format_customer_edit
from services.crm.customer_fields import CustomerError
from services.crm.customer_parser import ParsedCustomer
from services.crm.drafts import CRMDrafts
from services.voice_commands import new_customer_command
from services.voice_context import VoiceContexts
import test_crm_customers as customer_tests
from test_crm_customers import VALUES


class CustomerCommandTests(unittest.TestCase):
    def test_only_command_prefix_is_removed_and_customer_case_is_preserved(self):
        for prefix in ("Добавь нового клиента", "Создай нового клиента", "Новый клиент",
                       "Пожалуйста, добавь нового клиента", "Добавь. Нового клиента"):
            with self.subTest(prefix=prefix):
                self.assertEqual(new_customer_command(prefix + ": Иванов Иван. Москва, 1"),
                                 "Иванов Иван. Москва, 1")
                self.assertEqual(new_customer_command(prefix + "."), "")
        for phrase in ("Новый клиентский шкаф", "Комментарий: новый клиент", "Создай заказ", "Удали клиента"):
            self.assertIsNone(new_customer_command(phrase))


class VoiceCustomerTests(unittest.IsolatedAsyncioTestCase):
    send = customer_tests.CustomerRoutingTests.send
    press = customer_tests.CustomerRoutingTests.press
    buttons = customer_tests.CustomerRoutingTests.buttons
    button = customer_tests.CustomerRoutingTests.button
    click = customer_tests.CustomerRoutingTests.click
    transport = customer_tests.CustomerRoutingTests.transport
    asyncTearDown = customer_tests.CustomerRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await customer_tests.CustomerRoutingTests.asyncSetUp(self)
        self.contexts = VoiceContexts()
        voice = VoiceInputMiddleware(self.contexts)
        for manager in (self.dp.message.outer_middleware, self.dp.callback_query.outer_middleware):
            guard = next(item for item in manager._middlewares if isinstance(item, AdminWorkflowMiddleware))
            manager.unregister(guard)
            manager.register(voice)
            manager.register(guard)
            manager.register(VoiceDispatchGuard(self.contexts))
        self.engine = AsyncMock()
        self.dp["voice_transcriber"] = self.engine

        async def download(file_id, *, destination, **kwargs):
            destination.write(b"test audio")
            return destination

        self.bot.download = AsyncMock(side_effect=download)

    async def say(self, text, **kwargs):
        self.engine.recognize.return_value = text
        kwargs.setdefault("user", ADMIN_ID)
        return await self.send(voice={"file_id": "voice", "file_unique_id": "voice", "duration": 4}, **kwargs)

    def active(self):
        return self.drafts.active(ADMIN_ID, ADMIN_ID)

    async def test_aliases_from_any_admin_screen_parse_parameters_before_review_only(self):
        for screen, prefix in (("home", "Добавь нового клиента"), ("search", "Создай нового клиента"),
                               ("favorites", "Новый клиент")):
            with self.subTest(prefix=prefix):
                self.contexts.get((ADMIN_ID, ADMIN_ID)).name = screen
                self.parser.reset_mock()
                text = "Иванов Иван Иванович 12.03.1980 89281234567. Прописка: Москва"
                with patch("handlers.voice.normalize_spoken_search", side_effect=AssertionError("Customer data")):
                    original = await self.say(prefix + ": " + text)
                self.parser.assert_called_once_with(text, today=self.service.today())
                draft = self.active()
                self.assertEqual(draft["kind"], "create_customer")
                self.assertEqual(draft["stage"], "review")
                self.assertEqual(self.repo.read().records["customers"], {})
                await self.dp.feed_update(self.bot, Update(update_id=99999, message=original))
                self.assertEqual(self.active(), draft)
                self.parser.assert_called_once()
                await self.click("❌ Отмена")

    async def test_confirmation_and_local_edits_do_not_repeat_ai_or_create_duplicates(self):
        await self.say("Новый клиент Иванов Иван 89281234567")
        await self.click("✏️ Изменить данные")
        await self.send(format_customer_edit(dict(VALUES, actual_address="Москва")), user=ADMIN_ID)
        await self.click("Применить изменения")
        self.parser.assert_called_once()
        save = self.button("✅ Создать клиента")
        await self.press(save, user=ADMIN_ID)
        await self.press(save, user=ADMIN_ID)
        records = self.repo.read().records["customers"]
        self.assertEqual(len(records), 1)
        self.assertEqual(next(iter(records.values()))["actual_address"], "Москва")

    async def test_empty_command_collects_voice_and_text_and_survives_restart(self):
        await self.say("Создай нового клиента")
        self.assertEqual(self.active()["stage"], "collecting")
        self.parser.assert_not_called()
        await self.say("Иванов Иван Иванович")
        await self.send("12.03.1980", user=ADMIN_ID)
        self.drafts = CRMDrafts(self.drafts.path)
        self.admin.store = self.workflow.store = self.drafts
        await self.say("89281234567")
        self.assertEqual(len(self.active()["payload"]["messages"]), 3)
        await self.say("Готово")
        self.parser.assert_called_once_with("Иванов Иван Иванович\n12.03.1980\n89281234567",
                                            today=self.service.today())
        self.assertEqual(self.active()["stage"], "review")
        self.assertEqual(self.repo.read().records["customers"], {})

    async def test_command_does_not_replace_existing_customer_or_other_operation(self):
        for kind in ("create_customer", "create_order"):
            draft = self.drafts.create(ADMIN_ID, ADMIN_ID, kind, {"text": "Сохранено"})
            await self.say("Добавь нового клиента Иванов Иван 89281234567")
            self.assertEqual(self.active(), draft)
            self.assertIn("незавершённая операция", self.messages[-1].text)
            self.drafts.cancel(ADMIN_ID, ADMIN_ID, draft["token"], draft["revision"])
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = copy.deepcopy(self.editor.store.get(ADMIN_ID))
        await self.say("Новый клиент Иванов Иван 89281234567")
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertIn("незавершённая операция", self.messages[-1].text)
        self.parser.assert_not_called()

    async def test_missing_fields_and_parser_failure_keep_draft_without_record(self):
        self.parser.side_effect = CustomerError("Тестовая ошибка AI")
        await self.say("Новый клиент Иванов Иван")
        self.assertEqual(self.active()["stage"], "collecting")
        self.assertEqual(self.active()["payload"]["messages"][0]["text"], "Иванов Иван")
        self.parser.side_effect = None
        self.parser.return_value = ParsedCustomer({"name": "Иванов Иван"})
        await self.click("Готово")
        draft = self.active()
        self.assertEqual(draft["stage"], "text_review")
        self.assertIn("телефон", draft["payload"]["validation_error"].lower())
        await self.say("89281234567")
        self.assertEqual(self.active(), draft)
        self.assertIn("Изменить данные", self.messages[-1].text)
        self.assertEqual(self.parser.call_count, 2)
        await self.click("✏️ Изменить данные")
        await self.send(format_customer_edit(dict(VALUES)), user=ADMIN_ID)
        await self.click("Применить изменения")
        self.assertEqual(self.active()["stage"], "review")
        self.assertEqual(self.parser.call_count, 2)
        self.assertEqual(self.repo.read().records["customers"], {})

    async def test_client_mode_non_admin_groups_and_foreign_chat_cannot_create_customer(self):
        await self.send("/exit_admin", user=ADMIN_ID)
        await self.say("Новый клиент Иванов Иван 89281234567")
        self.assertIn("Сначала откройте админку", self.messages[-1].text)
        await self.say("Создай нового клиента Иванов Иван 89281234567", user=1)
        self.assertIn("только администратору", self.messages[-1].text)
        for kwargs in ({"chat_type": "group"}, {"chat_id": ADMIN_ID + 1}):
            await self.say("Новый клиент Иванов Иван", **kwargs)
        self.assertIsNone(self.active())
        self.parser.assert_not_called()

    async def test_changed_draft_or_rights_during_recognition_discards_data(self):
        await self.say("Новый клиент")
        original = self.active()

        async def recognize(_):
            self.workflow.collect_text(original, 555, "Ранее добавленные данные")
            return "Иванов Иван"

        self.engine.recognize.side_effect = recognize
        await self.say("ignored")
        self.assertEqual(len(self.active()["payload"]["messages"]), 1)
        self.assertIn("изменились", self.messages[-1].text)
        draft = self.active()
        with patch("handlers.voice.is_admin", return_value=True) as rights:
            async def revoked(_):
                rights.return_value = False
                return "Новый клиент Иванов Иван"
            self.engine.recognize.side_effect = revoked
            await self.say("ignored")
        self.assertEqual(self.active(), draft)
        self.parser.assert_not_called()

    async def test_unavailable_crm_does_not_create_draft(self):
        self.dp["customer_workflow"] = None
        await self.say("Добавь нового клиента Иванов Иван")
        self.assertIsNone(self.active())
        self.assertIn("временно недоступно", self.messages[-1].text)


if __name__ == "__main__":
    unittest.main()
