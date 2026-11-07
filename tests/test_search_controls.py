"""Настраиваемые фильтры и сортировка: Sheets/Telegram/LLM заменены fake-объектами."""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from services import card_settings, search_settings, conversation, catalog, cache
from services.search_settings import parse_filter_settings, FILTER_SETTINGS_HEADER
from services.search_refinement import changed_query, facet_options
from services.search_sorting import sort_search_products
from services.unified_search import execute_search
from services.search import search
from services.formatter import format_search_summary
from keyboards.main_menu import REFINE_SEARCH
import test_search_refinement as refinement_tests


class FilterSettingsTests(unittest.TestCase):
    def test_multiselect_order_aliases_and_private_unknown_fields(self):
        values = [["Другое", FILTER_SETTINGS_HEADER],
                  ["x", "Категория, Подкатегория; Название\nЦена, Цвет, Производитель, Фабрика, Размер, Механизм, Материал, Стиль, Комната, Опт цена, ID"]]
        with self.assertLogs("services.search_settings", level="WARNING"):
            fields = parse_filter_settings(values)
        self.assertEqual(fields, ("category", "sub_category", "name", "budget", "color", "factory",
                                  "dimensions", "mechanism", "material", "style", "room"))

    def test_empty_selection_is_valid_but_invalid_structure_is_rejected(self):
        self.assertEqual(parse_filter_settings([[FILTER_SETTINGS_HEADER], [""]]), ())
        for values in ([], [[FILTER_SETTINGS_HEADER]], [["missing"], ["Цена"]],
                       [[FILTER_SETTINGS_HEADER, FILTER_SETTINGS_HEADER], ["Цена", "Цвет"]],
                       [[FILTER_SETTINGS_HEADER], ["Опт цена"]]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                parse_filter_settings(values)

    def test_settings_are_installed_only_after_successful_refresh_and_retained_after_failure(self):
        previous = card_settings.CardSettings((), (), (), search_fields=("name", "factory"))
        with patch.object(card_settings, "_settings", None), patch.object(search_settings, "_fields", None):
            card_settings._install_settings(previous)
            self.assertEqual(search_settings.get_search_fields(), ("name", "factory"))
            with patch.object(card_settings, "fetch_card_settings", side_effect=ValueError("offline")):
                with self.assertLogs("services.card_settings", level="WARNING"):
                    card_settings.refresh_card_settings()
            self.assertEqual(search_settings.get_search_fields(), ("name", "factory"))
            card_settings._install_settings(card_settings.CardSettings((), (), ()))
            self.assertEqual(search_settings.get_search_fields(), ("name", "factory"))
            card_settings._install_settings(card_settings.CardSettings((), (), (), search_fields=()))
            self.assertEqual(search_settings.get_search_fields(), ())

    def test_filter_fetch_failure_does_not_discard_card_settings(self):
        client = Mock(data_sheet="Данные")
        client._values.side_effect = [[card_settings.HEADERS, ["Название", "Описание", "Опт цена"]], TimeoutError()]
        with patch.object(card_settings, "PublicationSheets", return_value=client), self.assertLogs("services.card_settings", level="WARNING"):
            fetched = card_settings.fetch_card_settings()
        self.assertEqual(fetched.summary, ("Название",))
        self.assertIsNone(fetched.search_fields)
        client.close.assert_called_once()


class PriceSortTests(unittest.TestCase):
    def test_numeric_prices_missing_last_stable_ties_and_no_mutation(self):
        products = [{"ID": identifier, "Цена": price} for identifier, price in
                    (("a", "30 000 ₽"), ("b", "9к"), ("c", "30000"), ("missing", ""),
                     ("nan", float("nan")), ("zero", 0), ("bad", "неизвестно"))]
        before = [product.copy() for product in products]
        self.assertEqual([p["ID"] for p in sort_search_products(products, "price_asc")],
                         ["zero", "b", "a", "c", "missing", "nan", "bad"])
        self.assertEqual([p["ID"] for p in sort_search_products(products, "price_desc")],
                         ["a", "c", "b", "zero", "missing", "nan", "bad"])
        self.assertEqual(products, before)

    def test_sort_runs_before_limit_ignores_priority_and_keeps_selectors(self):
        frame = refinement_tests.products()
        frame["Приоритет"] = [1, 999, 2, 1, 1]
        with patch("services.card_settings._search_limit", 1):
            for order, expected in (("price_asc", "K1"), ("price_desc", "K2")):
                query = {"category": "кухня", "sort": order}
                self.assertEqual([p["ID"] for p in execute_search(frame, query).products], [expected])
            query = {"category": "кухня", "color": "серый", "name": "анна", "sort": "price_asc"}
            self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["K3", "K2"])
        self.assertIn("Сортировка: сначала дешевле", format_search_summary(query, 2))
        self.assertEqual(changed_query(query, "sort", "price_desc"), {**query, "sort": "price_desc"})
        with self.assertRaises(ValueError):
            changed_query(query, "sort", "forged")

    def test_legacy_search_cache_separates_sort_directions(self):
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)
        frame = refinement_tests.products()
        # Обычный поиск получает уже нормализованный каталог без скрытых строк.
        frame = frame[frame["Показывать"] == "Да"]
        with patch.object(catalog, "CATALOG_CACHE", frame), patch("services.search.log_search"):
            for order, expected in (("price_asc", ["K1", "K3", "K2"]), ("price_desc", ["K2", "K3", "K1"])):
                self.assertEqual([p["ID"] for p in search("кухня", {"category": "кухня", "sort": order})], expected)

    def test_price_sort_handles_mixed_price_representations_in_catalog(self):
        frame = refinement_tests.products()
        frame["Цена"] = ["40 000 ₽", "70к", "60000", "30000", "30000"]
        self.assertEqual([p["ID"] for p in execute_search(frame, {"category": "кухня", "sort": "price_desc"}).products],
                         ["K2", "K3", "K1"])


class ConfiguredRefinementTests(unittest.IsolatedAsyncioTestCase):
    transport = refinement_tests.RefinementRoutingTests.transport
    send = refinement_tests.RefinementRoutingTests.send
    press = refinement_tests.RefinementRoutingTests.press
    buttons = refinement_tests.RefinementRoutingTests.buttons
    tap = refinement_tests.RefinementRoutingTests.tap
    choose = refinement_tests.RefinementRoutingTests.choose
    identifiers = refinement_tests.RefinementRoutingTests.identifiers
    asyncTearDown = refinement_tests.RefinementRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await refinement_tests.RefinementRoutingTests.asyncSetUp(self)
        self.stack.enter_context(patch.object(search_settings, "_fields", (
            "category", "sub_category", "name", "budget", "color", "factory", "dimensions", "mechanism", "material", "style", "room")))
        self.products["Фабрика"] = ["Grand Miks", "Фабрика Вега", "Grand Miks", "Секрет", "Вега"]
        self.products["Производитель"] = ["Казахстан", "Россия", "Россия", "Секрет", "Россия"]
        self.products["Материал"] = ["МДФ", "МДФ", "ЛДСП", "Секрет", "МДФ"]
        self.products["Механизм"] = ["пума", "дельфин", "Без механизма", "", "Подъемный"]
        self.products["Стиль"] = ["Лофт", "Классика", "Лофт", "Секрет", "Классика"]
        self.products["Комната"] = ["Кухня", "Столовая", "Кухня", "Секрет", "Спальня"]

    async def test_panel_reflects_settings_order_without_duplicate_origin_or_private_fields(self):
        conversation.create_session(1)["query"] = {"category": "кухня"}
        await self.send(REFINE_SEARCH)
        actions = [b.callback_data.rsplit(":", 1)[-1] for b in self.buttons() if ":open:" in (b.callback_data or "")]
        self.assertEqual(tuple(actions), search_settings.get_search_fields())
        self.assertEqual(actions.count("factory"), 1)
        self.assertNotIn("availability", actions)
        search_settings._fields = ("name",)
        old = self.buttons()[0].callback_data
        await self.press(old)
        self.assertTrue(self.calls[-1].show_alert)
        await self.send(REFINE_SEARCH)
        self.assertEqual([b.text.split(":")[0] for b in self.buttons() if ":open:" in (b.callback_data or "")], ["Модель"])

    async def test_origin_uses_both_columns_and_prefix_values_are_selectable(self):
        conversation.create_session(1)["query"] = {"name": "анна", "category": "кухня"}
        await self.choose("Фабрика / производитель", "Казахстан")
        self.assertEqual(self.identifiers(), ["K1"])
        await self.choose("Фабрика / производитель", "Вега")
        self.assertEqual(self.identifiers(), ["K2"])
        await self.choose("Фабрика / производитель", "Без ограничения")
        self.assertEqual(set(self.identifiers()), {"K1", "K2", "K3"})

    async def test_material_mechanism_style_and_room_use_existing_filters(self):
        for label, value, expected in (("Материал", "ЛДСП", {"K3"}), ("Механизм", "Дельфин / Выкатной", {"K2"}),
                                       ("Стиль", "Лофт", {"K1", "K3"}), ("Комната", "Столовая", {"K2"})):
            with self.subTest(label=label):
                conversation.create_session(1)["query"] = {"name": "анна", "category": "кухня"}
                await self.choose(label, value)
                self.assertEqual(set(self.identifiers()), expected)

    async def test_category_switch_removes_old_subcategory_and_preserves_model(self):
        conversation.create_session(1)["query"] = {"name": "анна", "category": "кухня", "sub_category": "Прямой"}
        await self.choose("Категория", "Шкаф")
        self.assertEqual(self.identifiers(), ["S1"])
        self.assertEqual(conversation.get_session(1)["query"], {"name": "анна", "category": "Шкаф"})

    async def test_sort_buttons_requery_all_candidates_and_stale_or_foreign_clicks_are_rejected(self):
        conversation.create_session(1)["query"] = {"category": "кухня"}
        with patch("services.card_settings._search_limit", 1):
            await self.send(REFINE_SEARCH)
            old = next(b.callback_data for b in self.buttons() if b.text == "📈 Сначала дороже")
            await self.tap("📈 Сначала дороже")
            self.assertEqual(self.identifiers(), ["K2"])
            await self.send(REFINE_SEARCH)
            await self.tap("📉 Сначала дешевле")
            self.assertEqual(self.identifiers(), ["K1"])
        before = deepcopy(conversation.get_session(1)["query"])
        await self.press(old)
        self.assertTrue(self.calls[-1].show_alert)
        await self.press(old, user=2)
        self.assertTrue(self.calls[-1].show_alert)
        self.assertEqual(conversation.get_session(1)["query"], before)

    async def test_photo_sort_reuses_original_image_and_preserves_photo_candidates(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        session = conversation.create_session(1)
        session["query"] = {"photo": True, "category": "кухня"}
        session["photo_file_id"] = "original-photo"
        service = SimpleNamespace(search=AsyncMock(return_value=self.products.iloc[:3].to_dict("records")))
        self.dp["photo_search"] = service
        async def download(file_id, destination):
            self.assertEqual(file_id, "original-photo")
            destination.write(b"image")
        self.stack.enter_context(patch.object(self.bot, "download", new=AsyncMock(side_effect=download)))
        await self.send(REFINE_SEARCH)
        await self.tap("📈 Сначала дороже")
        self.assertEqual(self.identifiers(), ["K2", "K3", "K1"])
        self.assertTrue(session["query"]["photo"])
        self.assertEqual(service.search.call_args.kwargs["params"]["sort"], "price_desc")


if __name__ == "__main__":
    unittest.main()
