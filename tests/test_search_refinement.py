"""Кнопки уточнений через реальный aiogram, без Telegram, Google Sheets и LLM."""
from copy import deepcopy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd

from config import ADMIN_ID
from handlers import search_refinement
from keyboards.main_menu import REFINE_SEARCH, LEGACY_REFINE_SEARCH, SHOW_RESULTS, NEW_SEARCH
from services import catalog, conversation, cache
from services.search import filter_for_question, search
from services.search_refinement import changed_query, facet_options, parse_budget, dimensions_description
from services.unified_search import execute_search
import test_product_features as product_features


def products():
    return pd.DataFrame([
        {"ID": identifier, "Название": "Анна", "Категория": category, "Подкатегория": sub,
         "Цвет": color, "Цена": price, "Наличие": stock, "Фото": "", "Показывать": visible}
        for identifier, category, sub, color, price, stock, visible in (
            ("K1", "Кухня", "Прямой", "Белый", 40000, "Да", "Да"),
            ("K2", "Кухня", "Угловой", "Серый", 70000, "Нет", "Да"),
            ("K3", "Кухня", "Прямой", "Серый", 60000, "Да", "Да"),
            ("HIDDEN", "Кухня", "Скрытый тип", "Секретный цвет", 30000, "Да", "Нет"),
            ("S1", "Шкаф", "6 дв", "Белый", 30000, "Да", "Да"),
        )
    ])


class RefinementServiceTests(unittest.TestCase):
    def test_dimensions_replace_all_prior_axes_and_preserve_other_filters(self):
        query = {"category": "кухня", "name": "анна", "sub_category": "островок", "color": "белый",
                 "factory": "казахстан", "min_price": 30000, "photo": True, "ids": ["K1"],
                 "length_cm": 350, "width_cm": 250, "min_height_cm": 60, "max_depth_cm": 80,
                 "dimension_pair": (350, 250, "exact"), "corner_size_mode": "exact"}
        before = deepcopy(query)
        changed = changed_query(query, "dimensions", "длина от 1,5 до 2 м, ширина до 90 см", catalog=products())
        self.assertEqual(changed["min_length_cm"], 150)
        self.assertEqual(changed["max_length_cm"], 200)
        self.assertEqual(changed["max_width_cm"], 90)
        for key in ("length_cm", "width_cm", "min_height_cm", "max_depth_cm", "dimension_pair", "corner_size_mode"):
            self.assertNotIn(key, changed)
        for key in ("category", "name", "sub_category", "color", "factory", "min_price", "photo", "ids"):
            self.assertEqual(changed[key], query[key])
        self.assertEqual(query, before)
        self.assertIn("Длина: от 150 до 200 см", dimensions_description(changed))

    def test_dimensions_recalculate_inferred_form_and_clear_it_without_clearing_explicit_form(self):
        base = {"category": "кухня", "name": "анна"}
        corner = changed_query(base, "dimensions", "до 3,5 на 2,5 метра", catalog=products())
        self.assertEqual(corner["sub_category"], "угловой")
        self.assertEqual(corner["corner_size_mode"], "max")
        self.assertIn("Стороны угла: до 350 × до 250 см", dimensions_description(corner))
        straight = changed_query(corner, "dimensions", "длина до 2 м", catalog=products())
        self.assertEqual(straight["sub_category"], "прямой")
        self.assertNotIn("width_cm", straight)
        self.assertEqual(changed_query(corner, "dimensions"), base)
        explicit = {**corner, "sub_category": "Угловой"}
        explicit.pop("inferred_subcategory")
        self.assertEqual(changed_query(explicit, "dimensions"), {**base, "sub_category": "Угловой"})
        self.assertEqual(dimensions_description(base), "не заданы")

    def test_dimensions_reject_invalid_ambiguous_or_partially_parsed_values(self):
        query = {"category": "кухня", "min_length_cm": 100}
        for text in ("...", "", "до 350", "длина -3 м", "ширина 0 см", "длина от 4 до 3 м",
                     "длина 2 м длина 3 м", "от 200 до 300 см от 250 см", "длина 200 см ширина неизвестна 42"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                changed_query(query, "dimensions", text)
        self.assertEqual(query, {"category": "кухня", "min_length_cm": 100})

    def test_corner_dimension_refinement_uses_same_exact_range_and_rotated_side_rules(self):
        frame = products().iloc[:3].copy()
        frame["Подкатегория"] = "Угловой"
        frame["Размер"] = ["350x250", "230x320", "360x240"]
        base = {"category": "кухня", "name": "анна", "sub_category": "угловой"}
        for text, expected in (("3,5 на 2,5 метра", {"K1"}),
                               ("до 3,5 на 2,5 метра", {"K1", "K2"}),
                               ("длина от 3 до 3,5 м, ширина до 2,5 м", {"K1"}),
                               ("3-3,5 на 2-2,4 метра", {"K2"})):
            with self.subTest(text=text):
                changed = changed_query(base, "dimensions", text, catalog=frame)
                self.assertEqual({p["ID"] for p in execute_search(frame, changed).products}, expected)

    def test_model_change_is_local_and_preserves_filters_but_replaces_other_selectors(self):
        query = {"name": "свет", "category": "диван", "sub_category": "прямой", "color": "бежевый",
                 "min_price": 30000, "max_price": 50000, "min_length_cm": 150,
                 "ids": ["MIC1"], "photo": True}
        original = deepcopy(query)
        changed = changed_query(query, "name", "Модель: Марсель")
        self.assertEqual(changed["name"], "марсель")
        self.assertNotIn("ids", changed)
        self.assertNotIn("photo", changed)
        for key in ("category", "sub_category", "color", "min_price", "max_price", "min_length_cm"):
            self.assertEqual(changed[key], query[key])
        cleared = changed_query(changed, "name")
        self.assertNotIn("name", cleared)
        self.assertEqual(cleared, {key: value for key, value in changed.items() if key != "name"})
        self.assertEqual(query, original)
        for value in ("", "...", "я" * 201):
            with self.assertRaises(ValueError):
                changed_query(query, "name", value)

    def test_facets_ignore_own_value_and_search_limit_but_keep_other_filters(self):
        frame = products()
        query = {"category": "Кухня", "sub_category": "Прямой", "color": "белый"}
        with patch("services.card_settings._search_limit", 1):
            self.assertEqual(facet_options(frame, query, "color"), ["белый", "серый"])
            self.assertEqual(facet_options(frame, query, "sub_category"), ["Прямой"])
            query.pop("color")
            self.assertEqual(facet_options(frame, query, "sub_category"), ["Прямой", "Угловой"])
        self.assertNotIn("Скрытый тип", facet_options(frame, {"category": "Кухня"}, "sub_category"))

    def test_changes_remove_old_bounds_and_preserve_model_ids_dimensions_and_material(self):
        query = {"category": "Кухня", "name": "Анна", "ids": ["K1", "K3"], "material": "МДФ",
                 "min_length_cm": 200, "max_length_cm": 260, "color": "серый", "min_price": 50000,
                 "max_price": 100000, "availability": "Нет", "sub_category": "Прямой"}
        before = deepcopy(query)
        updated = changed_query(query, "budget", (None, 60000))
        self.assertNotIn("min_price", updated)
        self.assertEqual(updated["max_price"], 60000)
        reset = changed_query(query, "reset")
        for key in ("category", "name", "ids", "material", "min_length_cm", "max_length_cm"):
            self.assertEqual(reset[key], before[key])
        for key in ("color", "min_price", "max_price", "sub_category", "availability"):
            self.assertNotIn(key, reset)
        self.assertEqual(query, before)

    def test_stock_unknowns_missing_column_and_cached_search_are_distinct(self):
        frame = products()
        query = {"category": "Кухня", "availability": "Да"}
        self.assertEqual({p["ID"] for p in execute_search(frame, query).products}, {"K1", "K3"})
        self.assertEqual(execute_search(frame.drop(columns="Наличие"), query).products, [])
        self.assertEqual(set(filter_for_question(frame, query)["ID"]), {"K1", "K3", "HIDDEN"})
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)
        with patch.object(catalog, "CATALOG_CACHE", frame), patch("services.search.log_search"):
            yes = {p["ID"] for p in search("кухня", query)}
            no = {p["ID"] for p in search("кухня", {**query, "availability": "Нет"})}
        self.assertEqual(no, {"K2"})
        self.assertTrue(yes.isdisjoint(no))

    def test_strict_budget_parsing(self):
        for text, expected in (("до 60 тыс", (None, 60000)), ("от 30000 до 60000", (30000, 60000)),
                               ("30 000–60 000", (30000, 60000)), ("от 50к", (50000, None)),
                               ("0", (None, 0))):
            self.assertEqual(parse_budget(text), expected)
        for text in ("от 60000 до 30000", "-5", "1e309", "всё равно", "", None):
            with self.assertRaises((ValueError, TypeError)):
                parse_budget(text)

    def test_removing_corner_type_keeps_exact_dimension_constraints(self):
        frame = products().iloc[:2].copy()
        frame["Подкатегория"] = "Угловой"
        frame["Размер"] = ["250x150", "240x140"]
        query = {"category": "Кухня", "sub_category": "Угловой", "length_cm": 250, "width_cm": 150,
                 "corner_size_mode": "exact", "dimension_pair": (250, 150, "exact"),
                 "dimension_sides": {"fields": ("length_cm", "width_cm"), "unordered": True}}
        self.assertEqual([p["ID"] for p in execute_search(frame, query).products], ["K1"])
        cleared = changed_query(query, "sub_category")
        self.assertEqual([p["ID"] for p in execute_search(frame, cleared).products], ["K1"])


class RefinementRoutingTests(unittest.IsolatedAsyncioTestCase):
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.products = products()
        catalog.CATALOG_CACHE = self.products
        self.dp.include_router(search_refinement.router)
        self.dp.sub_routers.remove(search_refinement.router)
        self.dp.sub_routers.insert(0, search_refinement.router)
        self.routers = (search_refinement.router, *self.routers)
        self.stack.enter_context(patch("services.query_parser.ask_llm_manager", return_value={"success": False}))
        self.stack.enter_context(patch("services.search.log_search"))
        self.stack.enter_context(patch("handlers.dialog.log_search"))
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)

    async def tap(self, prefix, user=1):
        message = self.messages[-1]
        matches = [button for button in self.buttons(message) if button.text.startswith(prefix)]
        self.assertEqual(len(matches), 1, prefix)
        await self.press(matches[0].callback_data, user=user, message=message)

    async def choose(self, field, option, user=1):
        await self.send(REFINE_SEARCH, user=user)
        await self.tap(field, user)
        await self.tap(option, user)

    def identifiers(self, user=1):
        return [p["ID"] for p in conversation.get_search_results(user)]

    async def test_dimensions_next_message_changes_results_and_clear_preserves_other_conditions(self):
        self.products["Размер"] = ["200x60", "350x250", "240x60", "150x60", "160x60"]
        query = {"category": "кухня", "name": "анна", "sub_category": "Прямой", "color": "серый",
                 "max_price": 65000, "max_length_cm": 150, "max_height_cm": 200}
        conversation.create_session(1)["query"] = deepcopy(query)
        with patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No AI")):
            await self.send(REFINE_SEARCH)
            await self.tap("📐 Размеры")
            self.assertIn("Длина: до 150 см", self.messages[-1].text)
            await self.send("длина от 2,2 до 2,5 м")
            self.assertEqual(self.identifiers(), ["K3"])
            current = conversation.get_session(1)["query"]
            self.assertNotIn("max_height_cm", current)
            self.assertEqual(current["min_length_cm"], 220)
            self.assertEqual(current["max_length_cm"], 250)
            for key in ("category", "name", "sub_category", "color", "max_price"):
                self.assertEqual(current[key], query[key])
            await self.send(REFINE_SEARCH)
            await self.tap("📐 Размеры")
            await self.tap("Убрать размеры")
        self.assertEqual(conversation.get_session(1)["query"],
                         {key: value for key, value in query.items() if key not in ("max_length_cm", "max_height_cm")})
        self.assertEqual(self.identifiers(), ["K3"])

    async def test_dimension_invalid_foreign_stale_and_cancelled_input_keeps_query(self):
        before = {"category": "кухня", "name": "анна", "max_length_cm": 150}
        conversation.create_session(1)["query"] = deepcopy(before)
        await self.send(REFINE_SEARCH)
        await self.tap("📐 Размеры")
        prompt = self.messages[-1]
        await self.send("длина 2 м", user=2, reply_to_message=prompt)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send("длина от 4 до 3 м")
        self.assertIn("граница", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(REFINE_SEARCH)
        await self.tap("📐 Размеры")
        await self.send("длина 2 м", reply_to_message=prompt)
        self.assertIn("устарел", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(REFINE_SEARCH)
        await self.send("длина 2 м", reply_to_message=prompt)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(REFINE_SEARCH)
        await self.tap("📐 Размеры")
        await self.tap("↩️ К условиям поиска")
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.tap("📐 Размеры")
        await self.send(NEW_SEARCH)
        self.assertEqual(conversation.get_session(1)["query"], {})

    async def test_subcategory_and_color_can_be_changed_without_stock_control(self):
        await self.send("кухня Анна")
        self.assertFalse(any((message.text or "").startswith("⚙️ Изменение поиска") for message in self.messages))
        await self.choose("Подкатегория", "Прямой")
        self.assertEqual(set(self.identifiers()), {"K1", "K3"})
        await self.choose("Цвет", "белый")
        self.assertEqual(self.identifiers(), ["K1"])
        await self.choose("Цвет", "серый")
        self.assertEqual(self.identifiers(), ["K3"])
        await self.choose("Подкатегория", "Любая")
        self.assertEqual(set(self.identifiers()), {"K2", "K3"})
        await self.send(REFINE_SEARCH)
        self.assertFalse(any(button.text.startswith("Наличие") for button in self.buttons()))
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["name"], "анна")
        self.assertEqual(query["category"], "кухня")
        self.assertEqual(set(self.identifiers()), {"K2", "K3"})

    async def test_panel_order_new_label_and_old_keyboard_compatibility(self):
        conversation.create_session(1)["query"] = {"category": "кухня", "name": "свет"}
        self.assertEqual(REFINE_SEARCH, "⚙️ Изменить поиск")
        for label in (REFINE_SEARCH, LEGACY_REFINE_SEARCH, "⚙️ Изменить поиска"):
            await self.send(label)
            labels = [button.text.split(":", 1)[0] for row in self.messages[-1].reply_markup.inline_keyboard[:2]
                      for button in row]
            self.assertEqual(labels, ["Модель", "Подкатегория", "Бюджет", "Цвет"])
            self.assertNotIn("Наличие", labels)
        state = conversation.get_session(1)["refinement"]
        await self.press(f"rf:{state['token']}:open:availability")
        self.assertIn("Неизвестный фильтр", self.messages[-1].text)

    async def test_model_can_be_set_by_next_message_and_cleared_without_ai(self):
        query = {"category": "кухня", "name": "свет", "sub_category": "Прямой", "color": "серый",
                 "min_price": 30000, "max_price": 75000}
        conversation.create_session(1)["query"] = deepcopy(query)
        with patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No AI")):
            await self.send(REFINE_SEARCH)
            await self.tap("Модель")
            self.assertTrue(self.messages[-1].text.startswith(search_refinement.MODEL_PROMPT))
            await self.send("Анна")
            self.assertEqual(conversation.get_session(1)["query"], {**query, "name": "анна"})
            self.assertEqual(self.identifiers(), ["K3"])
            await self.send(REFINE_SEARCH)
            await self.tap("Модель")
            await self.tap("Любая модель")
        self.assertEqual(conversation.get_session(1)["query"], {key: value for key, value in query.items() if key != "name"})
        self.assertEqual(self.identifiers(), ["K3"])

    async def test_model_reply_rejects_foreign_old_and_cancelled_prompts(self):
        conversation.create_session(1)["query"] = {"category": "кухня"}
        await self.send(REFINE_SEARCH)
        await self.tap("Модель")
        prompt = self.messages[-1]
        before = deepcopy(conversation.get_session(1)["query"])
        await self.send("Анна", user=2, reply_to_message=prompt)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(REFINE_SEARCH)
        await self.tap("Модель")
        await self.send("Другая", reply_to_message=prompt)
        self.assertIn("устарел", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(REFINE_SEARCH)
        await self.send("Анна", reply_to_message=prompt)
        self.assertEqual(conversation.get_session(1)["query"], before)

    async def test_empty_model_keeps_prompt_and_menu_buttons_are_not_model_names(self):
        conversation.create_session(1)["query"] = {"category": "кухня", "name": "свет"}
        await self.send(REFINE_SEARCH)
        await self.tap("Модель")
        await self.send("...")
        self.assertIn("Укажите название модели", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"]["name"], "свет")
        await self.send(REFINE_SEARCH)
        self.assertTrue(self.messages[-1].text.startswith("⚙️ Изменение поиска"))
        await self.tap("Модель")
        await self.send(NEW_SEARCH)
        self.assertEqual(conversation.get_session(1)["query"], {})

    async def test_budget_presets_replace_prior_range_and_custom_reply_is_bound_to_prompt(self):
        await self.send("кухня Анна от 50000 до 100000")
        await self.choose("Бюджет", "До 50 000")
        query = conversation.get_session(1)["query"]
        self.assertNotIn("min_price", query)
        self.assertEqual(self.identifiers(), ["K1"])
        await self.send(REFINE_SEARCH)
        await self.tap("Бюджет")
        await self.tap("✏️ Свой бюджет")
        prompt = self.messages[-1]
        await self.send("от 55000 до 75000", reply_to_message=prompt)
        self.assertEqual(set(self.identifiers()), {"K2", "K3"})
        before = deepcopy(conversation.get_session(1)["query"])
        await self.send("до 10", reply_to_message=prompt)
        self.assertEqual(conversation.get_session(1)["query"], before)

    async def test_zero_results_keep_controls_and_reset_recovers_original_selector(self):
        await self.send("кухня Анна")
        await self.choose("Бюджет", "До 30 000")
        self.assertEqual(self.identifiers(), [])
        await self.send(REFINE_SEARCH)
        await self.tap("🧹 Снять фильтры")
        self.assertEqual(set(self.identifiers()), {"K1", "K2", "K3"})
        self.assertEqual(conversation.get_session(1)["query"]["name"], "анна")

    async def test_private_chat_foreign_owner_stale_buttons_and_forged_indices_are_rejected(self):
        await self.send("кухня Анна")
        await self.send(REFINE_SEARCH)
        panel = self.messages[-1]
        data = self.buttons()[0].callback_data
        before = deepcopy(conversation.get_session(1)["query"])
        for kwargs in ({"user": 2, "message": panel}, {"chat_type": "group"}, {"chat_id": 9999}):
            await self.press(data, **kwargs)
            self.assertTrue(self.calls[-1].show_alert)
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.tap("Цвет")
        option = self.buttons()[1].callback_data
        await self.press(option.rsplit(":", 1)[0] + ":9999")
        self.assertEqual(conversation.get_session(1)["query"], before)
        await self.send(NEW_SEARCH)
        await self.press(option)
        self.assertEqual(conversation.get_session(1)["query"], {})
        conversation.clear_session(1)
        await self.press(data)
        self.assertIsNone(conversation.get_session(1))

    async def test_long_color_values_are_paged_and_callback_data_stays_short(self):
        frame = self.products.iloc[[0]].copy()
        self.products = pd.concat([frame.assign(ID=f"P{i}", Цвет=f"цвет {i:02} " + "я" * 90) for i in range(20)])
        catalog.CATALOG_CACHE = self.products
        await self.send("кухня Анна")
        await self.send(REFINE_SEARCH)
        await self.tap("Цвет")
        old = self.buttons()[1].callback_data
        await self.tap("Далее ➡️")
        for button in self.buttons():
            if button.callback_data:
                self.assertLessEqual(len(button.callback_data.encode()), 64)
        await self.press(old)
        self.assertTrue(self.calls[-1].show_alert)

    async def test_catalog_failure_and_removed_option_preserve_current_query(self):
        await self.send("кухня Анна")
        await self.send(REFINE_SEARCH)
        await self.tap("Подкатегория")
        choice = next(button.callback_data for button in self.buttons() if button.text == "Угловой")
        before = deepcopy(conversation.get_session(1)["query"])
        catalog.CATALOG_CACHE = self.products[self.products["ID"] != "K2"].copy()
        await self.press(choice)
        self.assertIn("Ассортимент изменился", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], before)
        catalog.CATALOG_CACHE = pd.DataFrame()
        await self.press(choice)
        self.assertIn("временно недоступен", self.messages[-1].text)
        self.assertEqual(conversation.get_session(1)["query"], before)

    async def test_budget_invalid_cancelled_reply_and_admin_draft_are_preserved(self):
        await self.send("кухня Анна", user=ADMIN_ID)
        await self.send("/add_product", user=ADMIN_ID)
        draft = self.creator.store.get(ADMIN_ID)
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        await self.tap("Бюджет", ADMIN_ID)
        await self.tap("✏️ Свой бюджет", ADMIN_ID)
        prompt = self.messages[-1]
        await self.send("от 80 тыс до 40 тыс", user=ADMIN_ID, reply_to_message=prompt)
        prompt = self.messages[-1]
        self.assertTrue(prompt.text.startswith(search_refinement.BUDGET_PROMPT))
        await self.send("до 50000", user=ADMIN_ID, reply_to_message=prompt)
        self.assertEqual(self.identifiers(ADMIN_ID), ["K1"])
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        await self.tap("Бюджет", ADMIN_ID)
        await self.tap("✏️ Свой бюджет", ADMIN_ID)
        old = self.messages[-1]
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        before = deepcopy(conversation.get_session(ADMIN_ID)["query"])
        await self.send("до 1", user=ADMIN_ID, reply_to_message=old)
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"], before)
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)

    async def test_limit_is_applied_after_refinement_and_options_include_items_beyond_it(self):
        await self.send("кухня")
        with patch("services.card_settings._search_limit", 1):
            await self.choose("Подкатегория", "Угловой")
            self.assertEqual(self.identifiers(), ["K2"])
            await self.choose("Подкатегория", "Любая")
            self.assertEqual(self.identifiers(), ["K1"])
        self.assertEqual(conversation.get_session(1)["query"]["category"], "кухня")

    async def test_photo_refinement_reuses_original_image_and_keeps_real_owner(self):
        session = conversation.create_session(1)
        session["query"] = {"photo": True, "category": "Кухня"}
        session["photo_file_id"] = "original-photo"
        service = SimpleNamespace(search=AsyncMock(return_value=self.products.to_dict("records")))
        self.dp["photo_search"] = service
        async def download(file_id, destination):
            self.assertEqual(file_id, "original-photo")
            destination.write(b"image")
        self.stack.enter_context(patch.object(self.bot, "download", new=AsyncMock(side_effect=download)))
        await self.choose("Цвет", "серый")
        self.assertEqual(set(self.identifiers()), {"K2", "K3"})
        self.assertEqual(service.search.call_args.kwargs["params"]["color"], "серый")
        self.assertTrue(session["query"]["photo"])
        self.assertIsNone(conversation.get_session(self.bot.id))

    async def test_photo_dimensions_reuse_original_image(self):
        self.products["Размер"] = ["200x60", "350x250", "240x60", "150x60", "160x60"]
        session = conversation.create_session(1)
        session["query"] = {"photo": True, "category": "Кухня", "color": "белый"}
        session["photo_file_id"] = "original-photo"
        service = SimpleNamespace(search=AsyncMock(return_value=self.products.to_dict("records")))
        self.dp["photo_search"] = service
        async def download(file_id, destination):
            self.assertEqual(file_id, "original-photo")
            destination.write(b"image")
        self.stack.enter_context(patch.object(self.bot, "download", new=AsyncMock(side_effect=download)))
        await self.send(REFINE_SEARCH)
        await self.tap("📐 Размеры")
        await self.send("длина до 2,1 м")
        self.assertEqual(self.identifiers(), ["K1"])
        self.assertEqual(service.search.call_args.kwargs["params"]["max_length_cm"], 210)
        self.assertEqual(service.search.call_args.kwargs["params"]["color"], "белый")
        self.assertTrue(session["query"]["photo"])

    async def test_query_changed_during_callback_ack_is_not_overwritten(self):
        await self.send("кухня Анна")
        await self.send(REFINE_SEARCH)
        await self.tap("Цвет")
        message = self.messages[-1]
        choice = self.buttons()[1].callback_data
        original_transport = self.transport
        async def transport(bot, method, **kwargs):
            if method.__api_method__ == "answerCallbackQuery":
                conversation.clear_session(1)
                conversation.create_session(1)["query"] = {"ids": ["S1"]}
            return await original_transport(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = transport
        await self.press(choice, message=message)
        self.assertEqual(conversation.get_session(1)["query"], {"ids": ["S1"]})

    async def test_facet_loading_does_not_replace_panel_for_new_query(self):
        await self.send("кухня Анна")
        await self.send(REFINE_SEARCH)
        panel = self.messages[-1]
        choice = next(button.callback_data for button in self.buttons() if button.text.startswith("Цвет"))
        def changing_catalog(*args):
            session = conversation.get_session(1)
            session["query"] = {"ids": ["S1"]}
            session["search_revision"] += 1
            return ["белый"]
        with patch.object(search_refinement, "facet_options", side_effect=changing_catalog):
            await self.press(choice, message=panel)
        self.assertEqual(conversation.get_session(1)["query"], {"ids": ["S1"]})
        self.assertEqual(self.messages[-1], panel)


if __name__ == "__main__":
    unittest.main(buffer=True)
