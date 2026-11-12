"""Альтернативы товарам: точные границы ±15 см, фильтры, возврат и старые кнопки."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd
from aiogram.types import Message

from handlers import product_similar as handler
from services import catalog, conversation
from services.formatter import format_search_summary
from services.product_similar import dimension_references, similar_query, similar_results
from services.unified_search import execute_search


SOURCE = {"ID": "A", "Категория": "Диван", "Подкатегория": "Прямой", "Название": "Орлеан",
          "Размер": "240*100*80", "Цвет": "хаки", "Материал": "велюр", "Цена": 72000,
          "Фото": "https://example.test/a.jpg", "Показывать": "Да"}


def product(identifier, length, **values):
    return dict(SOURCE, **{"ID": identifier, "Название": "Другая модель", "Размер": f"{length}*100*80", **values})


class SimilarQueryTests(unittest.TestCase):
    def test_cheaper_excludes_equal_unknown_hidden_and_incompatible_prices_before_limit(self):
        original = {"name": "Орлеан", "color": "хаки", "min_price": 40000, "max_price": 71000}
        before = deepcopy(original)
        query = similar_query(SOURCE, original, "cheaper")
        self.assertEqual(original, before)
        frame = pd.DataFrame([SOURCE, product("B", 240, Цена="70 000 ₽"), product("C", 240, Цена=72000),
                              product("D", 240, Цена=""), product("E", 240, Цена=73000),
                              product("F", 240, Цена=50000, Цвет="белый"), product("G", 240, Цена=30000),
                              product("H", 240, Цена=60000, Показывать="Нет"), product("I", 240, Цена=60000)])
        with patch("services.unified_search.get_search_limit", return_value=1):
            self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["I"])
        self.assertIn("Цена строго ниже 72000 ₽", format_search_summary(query, 1))
        for price in (None, "", "по запросу", 0, float("nan")):
            with self.subTest(price=price), self.assertRaises(ValueError):
                similar_query(dict(SOURCE, Цена=price), {}, "cheaper")

    def test_cheaper_strict_boundary_survives_budget_change_and_sort(self):
        query = similar_query(SOURCE, {"sort": "price_desc"}, "cheaper")
        query["max_price"] = 100000
        frame = pd.DataFrame([SOURCE, product("B", 240, Цена=71999.99), product("C", 240, Цена=72000),
                              product("D", 240, Цена=60000), product("E", 240, Цена="по запросу")])
        self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["B", "D"])

    def test_tolerance_uses_request_and_keeps_other_filters_without_price_guessing(self):
        original = {"name": "Орлеан", "ids": ["A"], "length_cm": 240, "color": "хаки",
                    "material": "велюр", "max_price": 100000}
        before = deepcopy(original)
        query = similar_query(dict(SOURCE, Размер="230*100*80"), original, "sizes")
        self.assertEqual((query["min_length_cm"], query["max_length_cm"]), (225, 255))
        self.assertNotIn("max_width_cm", query)
        self.assertNotIn("name", query)
        self.assertNotIn("ids", query)
        self.assertEqual(query["max_price"], 100000)
        self.assertEqual(query["color"], "хаки")
        self.assertEqual(original, before)
        self.assertNotIn("max_price", similar_query(SOURCE, {}, "sizes"))

    def test_both_bounds_included_and_source_hidden_or_incompatible_products_excluded(self):
        frame = pd.DataFrame([SOURCE, product("B", 225), product("C", 255), product("D", 224.9),
                              product("E", 255.1), product("F", 240, Цвет="белый"),
                              product("G", 240, Подкатегория="Угловой"), product("H", 240, Показывать="Нет")])
        query = similar_query(SOURCE, {"length_cm": 240, "color": "хаки"}, "sizes")
        self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["B", "C"])

    def test_missing_request_dimensions_fall_back_to_all_known_source_dimensions(self):
        query = similar_query(SOURCE, {}, "sizes")
        self.assertEqual((query["min_length_cm"], query["max_length_cm"]), (225, 255))
        self.assertEqual((query["min_width_cm"], query["max_width_cm"]), (85, 115))
        self.assertEqual((query["min_height_cm"], query["max_height_cm"]), (65, 95))
        with self.assertRaises(ValueError):
            similar_query(dict(SOURCE, Размер=""), {}, "sizes")

    def test_request_ranges_use_midpoint_and_units_are_centimeters(self):
        self.assertEqual(dimension_references(SOURCE, {"min_length_cm": 230, "max_length_cm": 250}), {"length_cm": 240})
        self.assertEqual(dimension_references(dict(SOURCE, Размер="2,4 м"), {}), {"length_cm": 240})

    def test_corner_sides_can_be_swapped_and_are_both_checked(self):
        source = dict(SOURCE, Подкатегория="Угловой", Размер="300*200")
        query = similar_query(source, {"length_cm": 300, "width_cm": 200,
            "dimension_sides": {"fields": ("length_cm", "width_cm"), "unordered": True}}, "sizes")
        frame = pd.DataFrame([source, product("B", 200, Подкатегория="Угловой", Размер="200*300"),
                              product("C", 300, Подкатегория="Угловой", Размер="300*220")])
        self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["B"])

    def test_closest_sizes_rank_first_before_limit(self):
        query = similar_query(SOURCE, {"length_cm": 240}, "sizes")
        frame = pd.DataFrame([product("B", 225), product("C", 240), product("D", 245)])
        with patch("services.unified_search.get_search_limit", return_value=2):
            self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["C", "D"])

    def test_visual_preserves_existing_dimensions_and_budget(self):
        query = similar_query(SOURCE, {"length_cm": 240, "max_price": 80000, "photo": True}, "visual")
        self.assertEqual(query["length_cm"], 240)
        self.assertEqual(query["max_price"], 80000)
        self.assertNotIn("photo", query)
        with self.assertRaises(ValueError):
            similar_query(dict(SOURCE, Фото="https://example.test/a.mp4"), {}, "visual")

    def test_summary_states_actual_conditions_before_cards(self):
        query = similar_query(SOURCE, {"length_cm": 240, "max_price": 72000}, "sizes")
        text = format_search_summary(query, 2)
        self.assertTrue(text.startswith("Похожие товары для «Орлеан»"))
        self.assertIn("от 225 до 255 см", text)
        self.assertIn("до 72 000 ₽", text)
        self.assertNotIn("дешевле", text)


class SimilarFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = pd.DataFrame([SOURCE, product("B", 225), product("C", 255)])
        for patcher in (patch.object(catalog, "CATALOG_CACHE", self.frame), patch.object(conversation, "SESSIONS", {})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = conversation.create_session(1)
        self.session["query"] = {"name": "орлеан", "length_cm": 240, "color": "хаки"}
        self.session["search_view"] = "models"
        conversation.set_search_results(1, [SOURCE])
        self.session["product_message_ids"] = {10}
        self.message = Mock(spec=Message, message_id=10, chat=SimpleNamespace(id=1, type="private"),
                            answer=AsyncMock(return_value=SimpleNamespace(message_id=20)))
        self.message.bot = SimpleNamespace()

    def event(self, data, **values):
        return SimpleNamespace(data=data, from_user=SimpleNamespace(id=1), message=self.message, answer=AsyncMock(), **values)

    async def open_menu(self):
        await handler.similar_callback(self.event("similar:open:A"))
        return self.session["similar_menu"]["token"]

    async def test_size_selection_preserves_origin_and_return_restores_current_product(self):
        token = await self.open_menu()
        with patch("handlers.dialog.send_product", new=AsyncMock()) as sender:
            await handler.similar_callback(self.event(f"similar:sizes:{token}"))
            self.assertEqual([p["ID"] for p in self.session["search_results"]], ["B", "C"])
            self.assertEqual(self.session["search_view"], "models")
            self.assertTrue(any("Условия подбора" in call.args[0] for call in self.message.answer.call_args_list))
            catalog.CATALOG_CACHE = self.frame.copy()
            catalog.CATALOG_CACHE.loc[0, "Цена"] = 80000
            await handler.similar_callback(self.event(f"similar:back:{token}"))
        self.assertEqual(conversation.get_session(1)["query"]["name"], "орлеан")
        self.assertEqual(sender.call_args.args[1]["ID"], "A")
        self.assertEqual(sender.call_args.args[1]["Цена"], 80000)
        self.assertNotIn("similar_return", conversation.get_session(1))

    async def test_visual_results_are_rechecked_with_live_filters_and_source_excluded(self):
        token = await self.open_menu()
        service = SimpleNamespace(search_product=AsyncMock(return_value=[SOURCE, product("B", 225), product("D", 220)]))
        with patch("handlers.dialog.send_product", new=AsyncMock()):
            await handler.similar_callback(self.event(f"similar:visual:{token}"), service)
        self.assertEqual([p["ID"] for p in self.session["search_results"]], ["B"])
        service.search_product.assert_awaited_once()

    async def test_new_search_during_visual_processing_is_not_overwritten(self):
        token = await self.open_menu()

        async def replace(*args, **kwargs):
            conversation.clear_session(1)
            new = conversation.create_session(1)
            new["query"] = {"ids": ["C"]}
            conversation.set_search_results(1, [product("C", 255)])
            return [product("B", 225)]

        service = SimpleNamespace(search_product=AsyncMock(side_effect=replace))
        with patch("handlers.dialog.send_product", new=AsyncMock()) as send:
            await handler.similar_callback(self.event(f"similar:visual:{token}"), service)
        send.assert_not_awaited()
        self.assertEqual(conversation.get_session(1)["query"], {"ids": ["C"]})

    async def test_stale_menu_and_foreign_chat_do_not_run_search(self):
        token = await self.open_menu()
        self.session["search_revision"] += 1
        with patch.object(handler, "similar_results", new=AsyncMock()) as search:
            event = self.event(f"similar:sizes:{token}")
            await handler.similar_callback(event)
            self.assertTrue(event.answer.call_args.kwargs["show_alert"])
            event = self.event("similar:open:A")
            event.message.chat = SimpleNamespace(type="private", id=2)
            await handler.similar_callback(event)
        search.assert_not_awaited()

    async def test_empty_results_keep_return_button_and_old_origin_buttons_are_invalid(self):
        token = await self.open_menu()
        catalog.CATALOG_CACHE = pd.DataFrame([SOURCE])
        with patch("handlers.search_explanation.offer_empty_search", new=AsyncMock()):
            await handler.similar_callback(self.event(f"similar:sizes:{token}"))
        self.assertEqual(self.session["search_results"], [])
        self.assertNotIn(10, self.session["product_message_ids"])
        buttons = [b.callback_data for call in self.message.answer.call_args_list
                   if call.kwargs.get("reply_markup") and hasattr(call.kwargs["reply_markup"], "inline_keyboard")
                   for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn(f"similar:back:{token}", buttons)

    async def test_favorite_card_does_not_copy_unrelated_search_filters(self):
        self.session["product_message_ids"] = set()
        await self.open_menu()
        self.assertEqual(self.session["similar_menu"]["query"], {})
        self.assertEqual(self.session["similar_menu"]["origin"]["identifiers"], ["A"])
