import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from config import ADMIN_ID, is_admin
from services.formatter import format_product, format_product_details
from services.publication_media import format_channel_product


PRODUCT = {"ID": "test", "Название": "Модерн", "Категория": "Кухня",
           "Цена": 28600, "Опт цена": 22000, "Описание": "Описание кухни"}


class WholesaleVisibilityTests(unittest.TestCase):
    def test_public_formats_never_include_wholesale_field(self):
        buyer = 1
        while is_admin(buyer):
            buyer += 1
        for text in (format_product(PRODUCT), format_product_details(PRODUCT),
                     format_product_details(PRODUCT, viewer_id=buyer), format_channel_product(PRODUCT)):
            self.assertNotIn("Опт цена", text)
            self.assertNotIn("22 000", text)
            self.assertNotIn("22000", text)
            self.assertIn("28 600", text)

    def test_admin_details_show_wholesale_even_after_many_fields(self):
        product = dict(PRODUCT, **{f"Поле {i}": "значение" for i in range(20)})
        text = format_product_details(product, viewer_id=ADMIN_ID)
        self.assertIn("Опт цена", text)
        self.assertIn("22 000", text)

    def test_wholesale_header_variants_are_not_public(self):
        for key in ("Опт Цена", " опт  цена ", "ОПТ ЦЕНА"):
            self.assertNotIn("22000", format_product_details(dict(PRODUCT, **{key: 22000})))


class WholesaleDetailsRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_wholesale_only_in_private_chat(self):
        from handlers import dialog
        for chat_type, visible in (("private", True), ("group", False), ("supergroup", False)):
            message = SimpleNamespace(chat=SimpleNamespace(type=chat_type), answer=AsyncMock())
            callback = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID),
                data="product:details:test", message=message, answer=AsyncMock())
            with (patch.object(dialog, "typing", new=AsyncMock()),
                  patch.object(dialog, "check_product_message", new=AsyncMock(return_value=True)),
                  patch.object(dialog, "get_search_results", return_value=[PRODUCT]),
                  patch.object(dialog, "find_current_product", return_value=PRODUCT),
                  patch.object(dialog, "send_card_text", new=AsyncMock()) as send,
                  patch.object(dialog, "remember_product_message")):
                await dialog.product_details(callback)
            self.assertEqual("Опт цена" in send.call_args.args[1], visible)
