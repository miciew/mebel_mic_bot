"""Переходы между альбомом и компактной выдачей без Telegram и Sheets."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiogram.types import Message

from handlers import dialog
from services import conversation
from services.search_results_view import compact_product, list_page


PRODUCT = {"ID": "MIC00077", "Категория": "диван", "Название": "Орлеан",
           "Цвет": "Хаки", "Размер": "340", "Цена": 72000}


class ResultsViewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = patch.object(conversation, "SESSIONS", {})
        self.state.start()
        self.addCleanup(self.state.stop)
        self.products = [dict(PRODUCT, ID=f"MIC{index:05}") for index in range(23)]
        self.session = conversation.create_session(1)
        conversation.set_search_results(1, self.products)
        self.session["product_message_ids"] = {10}
        self.message = Mock(spec=Message, message_id=10, chat=SimpleNamespace(id=1, type="private"),
                            answer=AsyncMock(return_value=SimpleNamespace(message_id=20)))
        self.message.bot = SimpleNamespace(edit_message_text=AsyncMock())

    def event(self, data):
        return SimpleNamespace(data=data, from_user=SimpleNamespace(id=1),
                               message=self.message, answer=AsyncMock())

    def test_compact_format_and_empty_fields(self):
        self.assertEqual(compact_product(PRODUCT, 0),
                         "1] MIC00077 · Диван Орлеан · хаки · 340 см · 72 000 ₽")
        self.assertEqual(compact_product({"ID": "A", "Название": "Стол", "Цена": float("nan")}, 2),
                         "3] A · Стол")

    def test_last_page_buttons_and_telegram_length(self):
        text, markup, page = list_page(self.products, 2)
        self.assertIn("21]", text)
        self.assertEqual(page, 2)
        opens = [b.callback_data for row in markup.inline_keyboard for b in row
                 if b.callback_data.startswith("results:open:")]
        self.assertEqual(opens, [f"results:open:{i}" for i in range(20, 23)])
        large = [dict(PRODUCT, Название="😀" * 1000, Цвет="x" * 1000) for _ in range(10)]
        text, _, _ = list_page(large, 0)
        self.assertLess(len(text.encode("utf-16-le")) // 2, 4096)

    async def test_list_and_pagination_reuse_message_without_media(self):
        with patch.object(dialog, "send_card_media", new=AsyncMock()) as media:
            await dialog.results_callback(self.event("results:list:0"))
            self.message.message_id = 20
            await dialog.results_callback(self.event("results:page:1"))
        self.assertEqual(self.session["search_view"], "list")
        self.message.answer.assert_awaited_once()
        self.message.bot.edit_message_text.assert_awaited_once()
        self.assertIn("11]", self.message.bot.edit_message_text.call_args.kwargs["text"])
        media.assert_not_awaited()

    async def test_return_from_album_places_list_after_album(self):
        await dialog.results_callback(self.event("results:list:0"))
        self.message.message_id = 30
        self.session["product_message_ids"].add(30)
        await dialog.results_callback(self.event("results:list:1"))
        self.assertEqual(self.message.answer.await_count, 2)
        self.message.bot.edit_message_text.assert_not_awaited()
        self.assertIn("11]", self.message.answer.call_args.args[0])

    async def test_open_uses_current_product_and_keeps_list_preference(self):
        self.session["search_view"] = "list"
        updated = dict(self.products[12], Цена=80000)
        with patch.object(dialog, "find_current_product", return_value=updated), \
                patch.object(dialog, "send_product", new=AsyncMock()) as send:
            await dialog.results_callback(self.event("results:open:12"))
        self.assertEqual(send.call_args.args[1]["Цена"], 80000)
        self.assertTrue(send.call_args.kwargs["force_card"])
        self.assertEqual(self.session["search_view"], "list")
        self.assertEqual(self.session["search_index"], 12)

    async def test_stale_buttons_do_not_open_other_result_set(self):
        conversation.set_search_results(1, list(reversed(self.products)))
        with patch.object(dialog, "send_current_product", new=AsyncMock()) as send:
            event = self.event("results:open:0")
            await dialog.results_callback(event)
        send.assert_not_awaited()
        self.assertTrue(event.answer.call_args.kwargs["show_alert"])

    async def test_cards_switch_and_deleted_product(self):
        self.session["search_view"] = "list"
        with patch.object(dialog, "find_current_product", return_value=None), \
                patch.object(dialog, "send_product", new=AsyncMock()) as send:
            await dialog.results_callback(self.event("results:cards:0"))
        self.assertEqual(self.session["search_view"], "cards")
        send.assert_not_awaited()
        self.assertIn("Товар больше недоступен", self.message.answer.call_args.args[0])

    async def test_new_search_during_acknowledgement_does_not_open_another_product(self):
        event = self.event("results:open:0")

        async def replace(**kwargs):
            conversation.set_search_results(1, list(reversed(self.products)))

        event.answer.side_effect = replace
        with patch.object(dialog, "send_current_product", new=AsyncMock()) as send:
            await dialog.results_callback(event)
        send.assert_not_awaited()
        self.assertEqual(self.session["search_view"], "cards")

    async def test_default_album_and_list_button_then_list_on_refinement(self):
        with patch.object(dialog, "typing", new=AsyncMock()), \
                patch.object(dialog, "product_options", return_value={}), \
                patch.object(dialog, "product_whatsapp_url", return_value="https://wa.me/79990000000"), \
                patch.object(dialog, "send_card_media", new=AsyncMock(return_value=[SimpleNamespace(message_id=30)])) as media:
            await dialog.send_product(self.message, PRODUCT, total=23, user_id=1)
            markup = media.call_args.args[3]
            self.assertIn("results:list:0", [b.callback_data for row in markup.inline_keyboard for b in row])
            self.session["search_view"] = "list"
            conversation.set_search_results(1, self.products[:5])
            media.reset_mock()
            await dialog.send_product(self.message, self.products[0], total=5, user_id=1)
            media.assert_not_awaited()
            self.assertIn("Найдено товаров: 5", self.message.answer.call_args.args[0])
