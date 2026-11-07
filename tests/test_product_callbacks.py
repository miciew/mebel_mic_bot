"""Offline regression checks for expired callbacks and prompt acknowledgement."""
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import pandas as pd

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import Message

from handlers import dialog
from services import conversation


EXPIRED = "Bad Request: query is too old and response timeout expired or query ID is invalid"
PRODUCTS = [{"ID": "A", "Название": "Первый"}, {"ID": "B", "Название": "Второй"}]
BUTTONS = (
    ("next_product", "product:next:0", "B"),
    ("prev_product", "product:prev:0", "B"),
    ("return_to_products", "product:return", "A"),
    ("product_details", "product:details:A", "A"),
    ("product_buy", "product:buy:A", "A"),
)


def bad_request(message=EXPIRED):
    return TelegramBadRequest(method=AnswerCallbackQuery(callback_query_id="test"), message=message)


def callback(data="product:next:0", message_id=10):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=1), data=data, answer=AsyncMock(),
        message=Mock(spec=Message, message_id=message_id, chat=SimpleNamespace(id=1, type="private"),
                     answer=AsyncMock(return_value=SimpleNamespace(message_id=20))),
    )


class ProductCallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("services.conversation.SESSIONS", {}))
        self.session = conversation.create_session(1)
        conversation.set_search_results(1, PRODUCTS)
        # set_search_results starts a new result set and clears old message IDs.
        self.session["product_message_ids"] = {10}

    def mock_delivery(self, order):
        async def typing(_):
            order.append("typing")

        def find(_, identifier):
            order.append("lookup")
            return next((p for p in PRODUCTS if p["ID"] == identifier), None)

        async def media(*_):
            order.append("media")
            return []

        async def send(*_, **__):
            order.append("delivery")
            return SimpleNamespace(message_id=20)

        self.stack.enter_context(patch("handlers.dialog.typing", new=AsyncMock(side_effect=typing)))
        finder = self.stack.enter_context(patch("handlers.dialog.find_current_product", side_effect=find))
        self.stack.enter_context(patch("handlers.dialog.send_detail_media", new=AsyncMock(side_effect=media)))
        self.stack.enter_context(patch("handlers.dialog.send_card_text", new=AsyncMock(side_effect=send)))
        sender = self.stack.enter_context(patch("handlers.dialog.send_product", new=AsyncMock(side_effect=send)))
        self.stack.enter_context(patch("handlers.dialog.product_whatsapp_url", return_value="https://wa.me/79991234567"))
        return finder, sender

    async def test_buttons_acknowledge_once_before_typing_lookup_and_delivery(self):
        order = []
        finder, sender = self.mock_delivery(order)
        for handler, data, expected_id in BUTTONS:
            with self.subTest(handler=handler):
                conversation.set_search_index(1, 0)
                order.clear()
                finder.reset_mock()
                sender.reset_mock()
                event = callback(data)

                async def acknowledge(**_):
                    order.append("acknowledge")

                event.answer.side_effect = acknowledge
                await getattr(dialog, handler)(event)
                self.assertEqual(order[:3], ["acknowledge", "typing", "lookup"])
                event.answer.assert_awaited_once_with(text=None, show_alert=False)
                self.assertEqual(finder.call_args.args[1], expected_id)
                if handler in ("next_product", "prev_product", "return_to_products"):
                    self.assertEqual(sender.call_args.args[1]["ID"], expected_id)
                else:
                    self.assertIn("delivery", order)
                if handler == "product_details":
                    self.assertLess(order.index("acknowledge"), order.index("media"))

    async def test_stale_buttons_with_expired_callback_warn_without_loading_products(self):
        for handler, data, _ in BUTTONS:
            with self.subTest(handler=handler):
                event = callback(data, message_id=9)
                event.answer.side_effect = bad_request()
                with patch("handlers.dialog.typing", new=AsyncMock()) as typing, \
                        patch("handlers.dialog.find_current_product") as find, \
                        patch("handlers.dialog.get_search_results") as results:
                    await getattr(dialog, handler)(event)
                event.answer.assert_awaited_once()
                event.message.answer.assert_awaited_once()
                self.assertIn("Начните новый поиск", event.message.answer.call_args.args[0])
                typing.assert_not_awaited()
                find.assert_not_called()
                results.assert_not_called()

    async def test_stale_card_uses_alert_while_callback_is_still_valid(self):
        event = callback(message_id=9)
        self.assertFalse(await dialog.check_product_message(event))
        self.assertTrue(event.answer.call_args.kwargs["show_alert"])
        event.message.answer.assert_not_awaited()

    async def test_restart_lost_session_with_expired_callback_shows_new_search_hint(self):
        conversation.SESSIONS.clear()
        event = callback()
        event.answer.side_effect = bad_request()
        self.assertFalse(await dialog.check_product_message(event))
        self.assertIn("Начните новый поиск", event.message.answer.call_args.args[0])

    async def test_other_telegram_errors_are_not_suppressed(self):
        for error in (bad_request("Bad Request: unexpected failure"),
                      TelegramNetworkError(method=AnswerCallbackQuery(callback_query_id="test"),
                                           message="network unavailable")):
            with self.subTest(error=type(error).__name__):
                event = callback(message_id=9)
                event.answer.side_effect = error
                with self.assertRaises(type(error)):
                    await dialog.check_product_message(event)
                event.message.answer.assert_not_awaited()

    async def test_current_cards_continue_after_expired_acknowledgement(self):
        order = []
        finder, _ = self.mock_delivery(order)
        for handler, data, _ in BUTTONS:
            with self.subTest(handler=handler):
                event = callback(data)
                event.answer.side_effect = bad_request()
                finder.reset_mock()
                await getattr(dialog, handler)(event)
                event.answer.assert_awaited_once()
                finder.assert_called_once()

    async def test_deleted_product_is_reported_after_early_acknowledgement(self):
        for handler, data, _ in BUTTONS:
            with self.subTest(handler=handler):
                event = callback(data)
                with patch("handlers.dialog.typing", new=AsyncMock()), \
                        patch("handlers.dialog.find_current_product", return_value=None):
                    await getattr(dialog, handler)(event)
                event.answer.assert_awaited_once_with(text=None, show_alert=False)
                event.message.answer.assert_awaited_once()
                self.assertIn("Товар больше недоступен", event.message.answer.call_args.args[0])

    async def test_empty_results_reported_without_second_callback_answer(self):
        self.session["search_results"] = []
        for handler, data, _ in BUTTONS:
            if handler in ("product_details", "product_buy"):
                continue
            with self.subTest(handler=handler):
                event = callback(data)
                with patch("handlers.dialog.typing", new=AsyncMock()), \
                        patch("handlers.dialog.find_current_product") as find:
                    await getattr(dialog, handler)(event)
                event.answer.assert_awaited_once()
                event.message.answer.assert_awaited_once()
                find.assert_not_called()

    async def test_expired_page_counter_does_not_send_an_empty_message(self):
        event = callback("ignore")
        event.answer.side_effect = bad_request()
        await dialog.acknowledge_counter(event)
        event.answer.assert_awaited_once()
        event.message.answer.assert_not_awaited()

    async def test_new_search_still_resets_session_after_expired_acknowledgement(self):
        event = callback("product:new_search")
        event.answer.side_effect = bad_request()
        with patch("handlers.dialog.typing", new=AsyncMock()), \
             patch("handlers.unified_search.get_catalog", return_value=pd.DataFrame(PRODUCTS)), \
             patch("services.search.get_next_question", return_value=None):
            await dialog.product_new_search(event)
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertIn("модель или артикул", event.message.answer.call_args.args[0])
        self.assertEqual(event.message.answer.call_args.kwargs["parse_mode"], "MarkdownV2")
        event.answer.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
