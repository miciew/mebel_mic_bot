"""Общий поиск: составные условия, продолжение диалога и реальные маршруты aiogram."""
import asyncio
import re
from unittest.mock import patch
import unittest

import pandas as pd

import test_customer_behavior_audit as audit
import test_photo_search as photos
from keyboards.main_menu import SHOW_RESULTS, NEW_SEARCH, main_menu
from config import ITEM_MENU_SEARCH
from services import catalog, conversation
from services.unified_search import parse_search_request, execute_search


def kitchens():
    return pd.DataFrame([
        {"ID": "MIC00001", "Название": "Анна", "Категория": "Кухня", "Подкатегория": "Прямой", "Цвет": "Белый", "Цена": 70000, "Размер": "220x60x90", "Фото": ""},
        {"ID": "MIC00002", "Название": "Анна", "Категория": "Кухня", "Подкатегория": "Прямой", "Цвет": "Серый", "Цена": 65000, "Размер": "240x60x90", "Фото": ""},
        {"ID": "MIC00003", "Название": "Анна", "Категория": "Кухня", "Подкатегория": "Прямой", "Цвет": "Белый", "Цена": 90000, "Размер": "260x60x90", "Фото": ""},
        {"ID": "MIC00004", "Название": "Другая", "Категория": "Кухня", "Подкатегория": "Прямой", "Цвет": "Белый", "Цена": 60000, "Размер": "220x60x90", "Фото": ""},
    ])


def wardrobes():
    return pd.DataFrame([
        {"ID": identifier, "Название": name, "Категория": "Шкаф", "Подкатегория": subcategory,
         "Цвет": color, "Цена": 40000 + index * 1000, "Фото": ""}
        for index, (identifier, name, subcategory, color) in enumerate([
            ("MIC00011", "Шкаф 6 дв", "6 дв", "Серый"),
            ("MIC00012", "Анна 2", "6 дв", "Белый"),
            ("MIC00013", "Мария", "6 дв", "Белый"),
            ("MIC00014", "Шкаф 3 дв", "3 дв", "Белый"),
            ("MIC00015", "Анна 2", "3 дв", "Белый"),
        ])
    ])


class UnifiedServiceTests(unittest.TestCase):
    def setUp(self):
        self.products = kitchens()
        self.patch = patch.object(catalog, "CATALOG_CACHE", self.products)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_unique_subcategory_without_category_keeps_model_and_filters(self):
        products = kitchens()
        products.loc[0, "Подкатегория"] = "Островок"
        products.loc[1, "Подкатегория"] = "Угловой"
        with patch.object(catalog, "CATALOG_CACHE", products):
            for text in ("островок Анна", "островки Анна", "остров Анна", "кухня островок Анна",
                         "подкатегория=островок модель=Анна", "островок Анна белая до 80000"):
                with self.subTest(text=text), patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No AI")):
                    request = parse_search_request(products, text)
                    self.assertEqual(request.params["category"], "кухня")
                    self.assertEqual(request.params["sub_category"], "островок")
                    self.assertEqual(request.params["name"], "анна")
                    self.assertEqual([p["ID"] for p in execute_search(products, request.params).products], ["MIC00001"])
            for text in ("островок", "подкатегория островок", "островки до 80000"):
                with self.subTest(text=text), patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No AI")):
                    request = parse_search_request(products, text)
                    self.assertEqual(request.params["category"], "кухня")
                    self.assertEqual(request.params["sub_category"], "островок")
                    self.assertNotIn("name", request.params)

    def test_subcategory_does_not_override_category_or_guess_ambiguous_category(self):
        products = kitchens()
        products.loc[0, "Подкатегория"] = "Островок"
        extra = products.iloc[[0]].assign(ID="S1", Категория="Шкаф")
        with patch.object(catalog, "CATALOG_CACHE", products):
            request = parse_search_request(products, "шкаф островок Анна", allow_llm=False)
            self.assertEqual(request.params["category"], "шкаф")
            self.assertEqual(request.params["sub_category"], "островок")
            self.assertEqual(execute_search(products, request.params).products, [])
            for text, form in (("угловой Анна", "угловой"), ("прямой Анна", "прямой")):
                request = parse_search_request(products, text, allow_llm=False)
                self.assertEqual(request.params["sub_category"], form)
                self.assertNotIn("category", request.params)
        ambiguous = pd.concat([products, extra], ignore_index=True)
        with patch.object(catalog, "CATALOG_CACHE", ambiguous):
            request = parse_search_request(ambiguous, "островок Анна", allow_llm=False)
            self.assertNotIn("category", request.params)
            self.assertEqual(request.params["sub_category"], "островок")
            self.assertEqual({p["ID"] for p in execute_search(ambiguous, request.params).products}, {"S1", "MIC00001"})
            with patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No guessing")):
                request = parse_search_request(ambiguous, "островок до 80000")
                self.assertNotIn("category", request.params)
                self.assertEqual(request.params["sub_category"], "островок")

    def test_catalog_subcategory_is_inferred_but_model_words_are_not_subcategories(self):
        products = kitchens()
        products.loc[0, "Подкатегория"] = "Полуостров"
        with patch.object(catalog, "CATALOG_CACHE", products):
            request = parse_search_request(products, "полуостров Анна", allow_llm=False)
            self.assertEqual(request.params, {"category": "кухня", "sub_category": "полуостров", "name": "анна"})
        products.loc[0, "Название"] = "Островок Люкс"
        products.loc[0, "Подкатегория"] = "Прямой"
        with patch.object(catalog, "CATALOG_CACHE", products):
            request = parse_search_request(products, "Островок Люкс", allow_llm=False)
            self.assertEqual(request.params, {"name": "островок люкс"})

    def test_short_names_find_whole_words_in_full_model_names(self):
        products = self.products.copy()
        products["Название"] = ["Ясмин 160/200", "Габриэлла Люкс", "Линда без ПМ", "ARMONIYA (Армония)"]
        with patch.object(catalog, "CATALOG_CACHE", products):
            for text, expected in (("Ясмин", "MIC00001"), ("Ясмин 160", "MIC00001"),
                                   ("Габриэлла", "MIC00002"), ("Линда", "MIC00003"),
                                   ("Армония", "MIC00004"), ("ARMONIYA", "MIC00004")):
                with self.subTest(text=text), patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("Known model")):
                    request = parse_search_request(products, text)
                    self.assertEqual(request.params["name"], text.lower())
                    self.assertEqual([p["ID"] for p in execute_search(products, request.params).products], [expected])
            request = parse_search_request(products, "Яс", allow_llm=False, allow_unknown_name=True)
            result = execute_search(products, request.params)
            self.assertEqual(result.products, [])
            self.assertEqual(result.missing_model, "яс")

    def test_short_model_preserves_category_color_budget_dimensions_and_factory(self):
        products = self.products.copy()
        products["Название"] = ["Ясмин 160/200", "Ясмин 180/200", "Ясмин 160/200", "Ясминка"]
        products["Категория"] = "Кровать"
        products["Размер"] = ["200x160x90", "200x180x90", "200x160x90", "200x160x90"]
        products["Цвет"] = ["Белый", "Белый", "Серый", "Белый"]
        products["Фабрика"] = ["Вега", "Вега", "Другая", "Вега"]
        products["Механизм"] = ["Подъемный", "Без механизма", "Подъемный", "Подъемный"]
        with patch.object(catalog, "CATALOG_CACHE", products):
            request = parse_search_request(products,
                "кровать Ясмин белая до 80000 длина от 190 до 210 см ширина от 150 до 170 см", allow_llm=False)
            self.assertEqual(request.params["name"], "ясмин")
            self.assertEqual(request.params["category"], "кровать")
            self.assertEqual(request.params["max_price"], 80000)
            self.assertEqual(request.params["min_length_cm"], 190)
            self.assertEqual(request.params["max_width_cm"], 170)
            self.assertEqual([p["ID"] for p in execute_search(products, request.params).products], ["MIC00001"])
            request = parse_search_request(products, "Ясмин фабрика Вега", allow_llm=False)
            self.assertEqual(request.params["name"], "ясмин")
            self.assertEqual(request.params["factory"], "вега")
            self.assertEqual({p["ID"] for p in execute_search(products, request.params).products}, {"MIC00001", "MIC00002"})
            request = parse_search_request(products, "кровать Ясмин с подъемным механизмом белая", allow_llm=False)
            self.assertEqual(request.params["name"], "ясмин")
            self.assertEqual(request.params["mechanism"], "Подъемный")
            self.assertEqual([p["ID"] for p in execute_search(products, request.params).products], ["MIC00001"])

    def test_unknown_name_is_optional_and_distinct_from_incompatible_filters(self):
        self.assertEqual(parse_search_request(self.products, "Сандра", allow_llm=False).params, {})
        request = parse_search_request(self.products, "Сандра", allow_llm=False, allow_unknown_name=True)
        self.assertEqual(request.params, {"name": "сандра"})
        result = execute_search(self.products, request.params)
        self.assertEqual(result.products, [])
        self.assertEqual(result.missing_model, "сандра")
        request = parse_search_request(self.products, "кухня Анна белая до 60000", allow_llm=False)
        result = execute_search(self.products, request.params)
        self.assertEqual(result.products, [])
        self.assertIsNone(result.missing_model)
        for text in ("60000", "???", "белая", "до 3,5 на 2,5 метра"):
            with self.subTest(text=text):
                request = parse_search_request(self.products, text, allow_llm=False, allow_unknown_name=True)
                self.assertNotIn("name", request.params)

    def test_maximum_corner_pair_does_not_become_model_for_any_corner_category(self):
        for category in ("кухня", "диван", "шкаф", "стол"):
            products = pd.DataFrame([
                {"ID": identifier, "Название": "Анна", "Категория": category,
                 "Подкатегория": subcategory, "Размер": size, "Цена": 70000, "Фото": ""}
                for identifier, size, subcategory in (
                    ("exact", "350x250", "Угловой"),
                    ("smaller", "320x230", "Угловой"),
                    ("rotated", "230x320", "Угловой"),
                    ("long", "360x240", "Угловой"),
                    ("wide", "340x260", "Угловой"),
                    ("straight", "320x230", "Прямой"),
                    ("missing", "", "Угловой"),
                )
            ])
            with patch.object(catalog, "CATALOG_CACHE", products):
                for dimensions in ("3,5 на 2,5 метра", "2,5 на 3,5 метра", "350x250 см", "3500*2500 мм"):
                    with self.subTest(category=category, dimensions=dimensions):
                        request = parse_search_request(products, f"угловой {category} до {dimensions}", allow_llm=False)
                        self.assertEqual(request.issues, [])
                        self.assertNotIn("name", request.params)
                        self.assertEqual(request.params["corner_size_mode"], "max")
                        self.assertEqual(request.params["dimension_pair"], (350, 250, "max"))
                        self.assertEqual({p["ID"] for p in execute_search(products, request.params).products},
                                         {"exact", "smaller", "rotated"})
                for model, expected in (("Анна", {"exact", "smaller", "rotated"}), ("Несуществующая", set())):
                    with self.subTest(category=category, model=model):
                        request = parse_search_request(products, f"угловой {category} {model} до 3,5 на 2,5 метра до 80000 руб",
                                                       allow_llm=False)
                        self.assertEqual(request.params["name"], model.lower())
                        self.assertEqual(request.params["max_price"], 80000)
                        self.assertEqual({p["ID"] for p in execute_search(products, request.params).products}, expected)

    def test_model_color_and_inclusive_size_range(self):
        for text in ("кухня анна от 2 до  2.5 метров белая",
                     "кухня Анна белая длиной от 2 до 2,5 метров"):
            with self.subTest(text=text):
                request = parse_search_request(self.products, text, allow_llm=False)
                self.assertEqual(request.params["name"], "анна")
                self.assertEqual(request.params["min_length_cm"], 200)
                self.assertEqual(request.params["max_length_cm"], 250)
                self.assertNotIn("min_price", request.params)
                self.assertEqual([p["ID"] for p in execute_search(self.products, request.params).products], ["MIC00001"])

    def test_compact_corner_ranges_do_not_become_model_or_price(self):
        products = kitchens()
        products["Подкатегория"] = "Угловой"
        products["Размер"] = ["400x150", "450x200", "425x175", "425x201"]
        with (patch.object(catalog, "CATALOG_CACHE", products),
              patch("services.query_parser.ask_llm_manager", side_effect=AssertionError("No LLM needed"))):
            for text in ("кухня размер 1.5-2 на 4-4.5 метра", "кухня 4-4.5 на 1.5-2 м"):
                with self.subTest(text=text):
                    request = parse_search_request(products, text)
                    self.assertEqual(request.issues, [])
                    self.assertNotIn("name", request.params)
                    self.assertNotIn("min_price", request.params)
                    self.assertNotIn("max_price", request.params)
                    self.assertEqual(request.params["sub_category"], "угловой")
                    self.assertEqual(request.params["min_width_cm"], 150)
                    self.assertEqual(request.params["max_length_cm"], 450)
                    self.assertEqual({p["ID"] for p in execute_search(products, request.params).products},
                                     {"MIC00001", "MIC00002", "MIC00003"})
            request = parse_search_request(products, "кухня Анна размер 1.5-2 на 4-4.5 метра белая до 80000")
            self.assertEqual(request.issues, [])
            self.assertEqual(request.params["name"], "анна")
            self.assertEqual(request.params["max_price"], 80000)
            self.assertNotIn("min_price", request.params)
            self.assertEqual([p["ID"] for p in execute_search(products, request.params).products], ["MIC00001"])

    def test_model_color_price_all_must_match(self):
        request = parse_search_request(self.products, "кухня Анна белая до 60000", allow_llm=False)
        self.assertEqual(execute_search(self.products, request.params).products, [])

    def test_unknown_model_is_not_silently_dropped(self):
        request = parse_search_request(self.products, "кухня Несуществующая белая", allow_llm=False)
        self.assertEqual(request.params["name"], "несуществующая")
        self.assertEqual(execute_search(self.products, request.params).products, [])

    def test_ids_keep_order_and_unknowns(self):
        request = parse_search_request(self.products, "MIC00002, MIC99999, MIC00001", allow_llm=False)
        result = execute_search(self.products, request.params)
        self.assertEqual([p["ID"] for p in result.products], ["MIC00002", "MIC00001"])
        self.assertEqual(result.missing, ["MIC99999"])

    def test_bare_numbers_are_not_identifiers(self):
        self.assertNotIn("ids", parse_search_request(self.products, "60000", allow_llm=False).params)

    def test_model_with_number_is_not_mistaken_for_identifier(self):
        self.products.loc[0, "Название"] = "Анна2"
        request = parse_search_request(self.products, "Анна2", allow_llm=False)
        self.assertEqual(request.params["name"], "анна2")
        self.assertNotIn("ids", request.params)

    def test_category_and_subcategory_named_product_does_not_become_model(self):
        products = wardrobes()
        with patch.object(catalog, "CATALOG_CACHE", products):
            for text in ("шкаф 6 дв", "шкаф 6дв", "шкафы 6 дв", "6 дв шкаф"):
                with self.subTest(text=text):
                    request = parse_search_request(products, text, allow_llm=False)
                    self.assertFalse(request.ambiguous_name)
                    self.assertNotIn("name", request.params)
                    self.assertEqual(request.params["category"], "шкаф")
                    self.assertEqual(request.params["sub_category"], "6 дв")
                    self.assertEqual({p["ID"] for p in execute_search(products, request.params).products},
                                     {"MIC00011", "MIC00012", "MIC00013"})

    def test_category_subcategory_keeps_color_price_and_real_numbered_model(self):
        products = wardrobes()
        with patch.object(catalog, "CATALOG_CACHE", products):
            cases = [
                ("шкаф 6 дв белый до 41500", None, {"MIC00012"}),
                ("шкаф 6 дв Анна 2", "анна 2", {"MIC00012"}),
                ("шкаф 3 дв", None, {"MIC00014", "MIC00015"}),
            ]
            for text, model, expected in cases:
                with self.subTest(text=text):
                    request = parse_search_request(products, text, allow_llm=False)
                    self.assertEqual(request.params.get("name"), model)
                    self.assertEqual(request.params["category"], "шкаф")
                    self.assertEqual({p["ID"] for p in execute_search(products, request.params).products}, expected)

    def test_category_subcategory_still_obeys_configured_limit(self):
        products = wardrobes()
        with (patch.object(catalog, "CATALOG_CACHE", products),
              patch("services.card_settings._search_limit", 2)):
            request = parse_search_request(products, "шкаф 6 дв", allow_llm=False)
            self.assertEqual([p["ID"] for p in execute_search(products, request.params).products],
                             ["MIC00011", "MIC00012"])

    def test_other_category_subcategory_names_also_select_attributes(self):
        self.products.loc[0, "Название"] = "Кухня прямая"
        for text in ("кухня прямая", "прямая кухня"):
            with self.subTest(text=text):
                request = parse_search_request(self.products, text, allow_llm=False)
                self.assertNotIn("name", request.params)
                self.assertEqual(request.params["category"], "кухня")
                self.assertEqual(request.params["sub_category"], "прямой")

    def test_missing_column_cannot_satisfy_explicit_color(self):
        result = execute_search(self.products.drop(columns="Цвет"), {"name": "анна", "color": "белый"})
        self.assertEqual(result.products, [])

    def test_category_named_model_needs_clarification(self):
        self.products.loc[0, "Название"] = "Кухня"
        for text in ("кухня", "белая кухня"):
            with self.subTest(text=text):
                request = parse_search_request(self.products, text, allow_llm=False)
                self.assertTrue(request.ambiguous_name)

    def test_catalog_color_and_conversational_words_are_not_model_names(self):
        self.products.loc[0, "Цвет"] = "Дуб сонома"
        request = parse_search_request(self.products, "лучше кухня дуб сонома до 80000", allow_llm=False)
        self.assertNotIn("name", request.params)
        self.assertEqual([p["ID"] for p in execute_search(self.products, request.params).products], ["MIC00001"])

    def test_unknown_explicit_factory_does_not_get_ignored(self):
        request = parse_search_request(self.products, "Анна фабрика Несуществующая", allow_llm=False)
        self.assertEqual(request.params["factory"], "несуществующая")
        self.assertEqual(execute_search(self.products, request.params).products, [])
        self.assertEqual(execute_search(self.products, {"name": "нет", "factory": "нет"}).products, [])

    def test_model_mechanism_and_price_are_combined(self):
        self.products["Механизм"] = ["Еврокнижка", "Дельфин", "Еврокнижка", "Еврокнижка"]
        request = parse_search_request(self.products, "Анна с механизмом еврокнижка до 80000", allow_llm=False)
        self.assertEqual(request.params["mechanism"], "Еврокнижка")
        self.assertEqual([p["ID"] for p in execute_search(self.products, request.params).products], ["MIC00001"])


class UnifiedJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = audit.CustomerJourneys.__dict__["setUpClass"]
    tearDownClass = audit.CustomerJourneys.__dict__["tearDownClass"]
    setUp = audit.CustomerJourneys.setUp
    asyncTearDown = audit.CustomerJourneys.asyncTearDown
    transport = audit.CustomerJourneys.transport
    send = audit.CustomerJourneys.send
    click = audit.CustomerJourneys.click
    replies = audit.CustomerJourneys.replies

    async def test_island_model_without_category_reaches_only_island_cards(self):
        products = kitchens()
        products.loc[0, "Подкатегория"] = "Островок"
        catalog.CATALOG_CACHE = products
        await self.send("островок Анна")
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["category"], "кухня")
        self.assertEqual(query["sub_category"], "островок")
        self.assertEqual(query["name"], "анна")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])

    async def test_short_model_from_main_menu_and_category_question_reaches_cards(self):
        products = kitchens()
        products["Название"] = ["Ясмин 160/200", "Габриэлла Люкс", "Линда без ПМ", "Сканди с теснением"]
        catalog.CATALOG_CACHE = products
        for text, expected in (("Ясмин", "MIC00001"), ("Габриэлла", "MIC00002"),
                               ("Линда", "MIC00003"), ("Сканди", "MIC00004")):
            with self.subTest(text=text):
                conversation.clear_session(1)
                if text == "Линда":
                    await self.send(ITEM_MENU_SEARCH)
                await self.send(text)
                self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], [expected])
                self.assertEqual(conversation.get_session(1)["query"]["name"], text.lower())

    async def test_unknown_model_has_specific_message_and_no_products(self):
        catalog.CATALOG_CACHE = kitchens()
        await self.send("Сандра")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertTrue(any("Модель «сандра» не найдена в каталоге" in (reply.text or "") for reply in self.replies()))
        self.assertFalse(any("Не удалось распознать запрос" in (reply.text or "") for reply in self.replies()))

    async def test_unrecognized_budget_answer_does_not_start_unknown_model_search(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван")
        self.assertEqual(conversation.get_current_question(1), "max_price")
        await self.send("Не знаю")
        self.assertNotIn("name", conversation.get_session(1)["query"])
        self.assertEqual(conversation.get_current_question(1), "max_price")

    async def test_maximum_pair_before_category_preserves_both_bounds_after_answer(self):
        for category in ("кухня", "диван"):
            with self.subTest(category=category):
                conversation.clear_session(1)
                products = kitchens()
                products["Категория"] = category
                products["Подкатегория"] = "Угловой"
                products["Размер"] = ["350x250", "320x230", "230x320", "340x260"]
                catalog.CATALOG_CACHE = products
                catalog.QUESTIONS_CACHE = pd.DataFrame([
                    {"category": "*", "field": "category", "question": "Какая мебель?",
                     "column": "Категория", "order": 1},
                ])
                await self.send("до 3,5 на 2,5 метра")
                self.assertEqual(conversation.get_current_question(1), "category")
                await self.send(category)
                query = conversation.get_session(1)["query"]
                self.assertNotIn("name", query)
                self.assertEqual(query["corner_size_mode"], "max")
                self.assertEqual(query["dimension_pair"], (350, 250, "max"))
                self.assertEqual({p["ID"] for p in conversation.get_search_results(1)},
                                 {"MIC00001", "MIC00002", "MIC00003"})

    async def test_wardrobe_subcategory_reaches_dialog_and_results(self):
        catalog.CATALOG_CACHE = wardrobes()
        await self.send("шкаф 6 дв")
        query = conversation.get_session(1)["query"]
        self.assertNotIn("name", query)
        self.assertEqual(query["category"], "шкаф")
        self.assertEqual(query["sub_category"], "6 дв")
        await self.send(SHOW_RESULTS)
        self.assertEqual({p["ID"] for p in conversation.get_search_results(1)},
                         {"MIC00011", "MIC00012", "MIC00013"})

    async def test_compact_corner_ranges_reach_the_real_dialog_and_results(self):
        products = kitchens()
        products["Подкатегория"] = "Угловой"
        products["Размер"] = ["400x150", "450x200", "425x175", "425x201"]
        catalog.CATALOG_CACHE = products
        await self.send("кухня размер 1.5-2 на 4-4.5 метра")
        session = conversation.get_session(1)
        self.assertNotIn("pending_dimensions", session)
        self.assertNotIn("pending_unified_dimensions", session)
        self.assertEqual(session["query"]["sub_category"], "угловой")
        self.assertEqual(session["query"]["min_width_cm"], 150)
        self.assertEqual(session["query"]["max_width_cm"], 200)
        self.assertEqual(session["query"]["min_length_cm"], 400)
        self.assertEqual(session["query"]["max_length_cm"], 450)
        await self.send(SHOW_RESULTS)
        self.assertEqual({p["ID"] for p in conversation.get_search_results(1)},
                         {"MIC00001", "MIC00002", "MIC00003"})

    async def test_compact_range_repair_keeps_second_side_and_price(self):
        catalog.CATALOG_CACHE = kitchens()
        await self.send("кухня размер 2-1.5 на 4-4.5 метра до 100000")
        self.assertIn("pending_dimensions", conversation.get_session(1))
        await self.send("от 1.5 до 2 м")
        session = conversation.get_session(1)
        self.assertNotIn("pending_dimensions", session)
        query = session["query"]
        self.assertEqual(query["min_width_cm"], 150)
        self.assertEqual(query["max_width_cm"], 200)
        self.assertEqual(query["min_length_cm"], 400)
        self.assertEqual(query["max_length_cm"], 450)
        self.assertEqual(query["max_price"], 100000)

    async def test_search_intro_quotes_start_on_new_lines_in_markdown_v2(self):
        for entry in (ITEM_MENU_SEARCH, "product:new_search"):
            with self.subTest(entry=entry):
                self.calls.clear()
                if entry == "product:new_search":
                    await self.click(entry)
                else:
                    await self.send(entry)
                reply = self.replies()[-1]
                self.assertEqual(reply.parse_mode, "MarkdownV2")
                markers = list(re.finditer(r"(?<!\\)>", reply.text))
                self.assertTrue(markers, "Примеры должны оставаться цитатами")
                for marker in markers:
                    self.assertTrue(marker.start() == 0 or reply.text[marker.start() - 1] == "\n",
                                    f"Маркер цитаты внутри строки: {reply.text!r}")
                self.assertIn("\n>➖ диван", reply.text)

    async def test_mixed_model_search_and_refinements(self):
        catalog.CATALOG_CACHE = kitchens()
        await self.send(ITEM_MENU_SEARCH)
        await self.send("кухня Анна белая длиной от 2 до 2,5 метров")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])
        await self.send("до 80000")
        await self.send("лучше серая")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00002"])
        query = conversation.get_session(1)["query"]
        self.assertEqual(query["name"], "анна")
        self.assertEqual(query["max_price"], 80000)
        self.assertEqual(query["min_length_cm"], 200)

    async def test_model_and_ids_do_not_require_mode_buttons(self):
        await self.send("Адмирал")
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "sofa-grey")
        await self.send("wardrobe, sofa-grey")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["wardrobe", "sofa-grey"])
        self.assertNotIn("name", conversation.get_session(1)["query"])

    async def test_parameter_wizard_can_show_current_candidates(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван")
        self.assertEqual(conversation.get_current_question(1), "max_price")
        await self.send(SHOW_RESULTS)
        self.assertEqual(len(conversation.get_search_results(1)), 2)
        await self.send("до 60000")
        await self.send(SHOW_RESULTS)
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["sofa-grey"])

    async def test_new_model_and_new_search_clear_old_constraints(self):
        await self.send("белый шкаф Береза до 50000")
        await self.send("Адмирал")
        self.assertNotIn("max_price", conversation.get_session(1)["query"])
        self.assertNotIn("color", conversation.get_session(1)["query"])
        await self.send(NEW_SEARCH)
        self.assertEqual(conversation.get_session(1)["query"], {})

    async def test_unknown_model_does_not_reuse_previous_model(self):
        catalog.CATALOG_CACHE = kitchens()
        await self.send("кухня Анна белая")
        await self.send("кухня Несуществующая белая")
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertEqual(conversation.get_session(1)["query"]["name"], "несуществующая")

    async def test_same_name_in_multiple_categories_asks_before_showing(self):
        self.products.loc[2, "Название"] = "Адмирал"
        await self.send("Адмирал")
        self.assertEqual(conversation.get_current_question(1), "category")
        await self.send("шкаф")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["wardrobe"])

    async def test_category_model_collision_can_be_resolved(self):
        self.products.loc[2, "Название"] = "Диван"
        await self.send("диван")
        self.assertIn("категория", self.replies()[-1].text)
        await self.send("Искать модель: диван")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["wardrobe"])

    async def test_corner_model_with_one_side_asks_for_second_side(self):
        catalog.CATALOG_CACHE = kitchens().iloc[:1].copy()
        catalog.CATALOG_CACHE.loc[0, "Подкатегория"] = "Угловой"
        catalog.CATALOG_CACHE.loc[0, "Размер"] = "250x150"
        await self.send("угловая кухня Анна длина до 260 см")
        self.assertEqual(conversation.get_current_question(1), "width_cm")
        await self.send("до 160 см")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])
        self.assertEqual(conversation.get_session(1)["query"]["max_length_cm"], 260)

    async def test_currency_shorthand_and_invalid_scientific_number_are_not_ids(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("диван")
        await self.send("60к")
        self.assertEqual(conversation.get_session(1)["query"]["max_price"], 60000)
        await self.send(NEW_SEARCH)
        await self.send("диван")
        await self.send("1e309")
        self.assertEqual(conversation.get_current_question(1), "max_price")
        self.assertNotIn("ids", conversation.get_session(1)["query"])

    async def test_model_at_start_keeps_dimension_clarification_positions(self):
        catalog.CATALOG_CACHE = kitchens()
        await self.send("Анна длина от 3 до 2 метров белая")
        await self.send("длина от 2 до 2,5 метров")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])

    def test_main_menu_has_only_one_search_entry(self):
        labels = [button.text for row in main_menu.keyboard for button in row]
        self.assertIn(ITEM_MENU_SEARCH, labels)
        self.assertFalse(any("по названию" in label or "по ID" in label or "по фото" in label for label in labels))


class UnifiedPhotoJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = photos.PhotoJourneys.__dict__["setUpClass"]
    tearDownClass = photos.PhotoJourneys.__dict__["tearDownClass"]
    setUp = photos.PhotoJourneys.setUp
    asyncTearDown = photos.PhotoJourneys.asyncTearDown
    transport = photos.PhotoJourneys.transport
    send = photos.PhotoJourneys.send
    send_photo = photos.PhotoJourneys.send_photo
    texts = photos.PhotoJourneys.texts

    async def test_island_model_caption_infers_category_and_keeps_photo(self):
        products = kitchens()
        products.loc[0, "Подкатегория"] = "Островок"
        catalog.CATALOG_CACHE = products
        self.service.search.return_value = products.to_dict("records")
        await self.send_photo(caption="островок Анна")
        query = conversation.get_session(1)["query"]
        self.assertTrue(query["photo"])
        self.assertEqual(query["category"], "кухня")
        self.assertEqual(query["sub_category"], "островок")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])

    async def test_photo_without_mode_and_caption_constraints(self):
        catalog.CATALOG_CACHE = kitchens()
        self.service.search.return_value = kitchens().to_dict("records")
        await self.send_photo(caption="белая кухня до 80000")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001", "MIC00004"])
        params = self.service.search.call_args.kwargs["params"]
        self.assertEqual(params["max_price"], 80000)
        await self.send("до 65000")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00004"])

    async def test_text_query_invalidates_running_photo(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def search(data):
            entered.set()
            await release.wait()
            return self.products.to_dict("records")
        self.service.search.side_effect = search
        task = asyncio.create_task(self.send_photo())
        await entered.wait()
        await self.send("MIC99999")
        release.set()
        await task
        self.assertEqual(conversation.get_search_results(1), [])
        self.assertEqual(conversation.get_session(1)["query"]["ids"], ["MIC99999"])

    async def test_caption_with_model_keeps_photo_and_all_filters(self):
        catalog.CATALOG_CACHE = kitchens()
        self.service.search.return_value = kitchens().to_dict("records")
        await self.send_photo(caption="кухня Анна белая длиной от 2 до 2,5 метров")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])
        self.assertTrue(conversation.get_session(1)["query"]["photo"])

    async def test_ambiguous_caption_size_retains_photo_after_answer(self):
        catalog.CATALOG_CACHE = kitchens()
        self.service.search.return_value = kitchens().to_dict("records")
        await self.send_photo(caption="кухня Анна длина от 3 до 2 метров белая")
        self.service.search.assert_not_awaited()
        await self.send("длина от 2 до 2,5 метров")
        self.assertTrue(conversation.get_session(1)["query"]["photo"])
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00001"])

    async def test_refinement_during_photo_search_ignores_old_result(self):
        catalog.CATALOG_CACHE = kitchens()
        entered, release = asyncio.Event(), asyncio.Event()
        async def search(data, **kwargs):
            if not kwargs:
                entered.set()
                await release.wait()
            return kitchens().to_dict("records")
        self.service.search.side_effect = search
        task = asyncio.create_task(self.send_photo())
        await entered.wait()
        await self.send("белая кухня до 65000")
        release.set()
        await task
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["MIC00004"])


class UnifiedPhotoServiceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = photos.PhotoServiceTests.asyncSetUp
    asyncTearDown = photos.PhotoServiceTests.asyncTearDown

    async def test_filters_apply_before_relative_similarity_cutoff(self):
        self.data = pd.DataFrame([
            photos.product("A", Цвет="Черный", Цена=100000),
            photos.product("B", Цвет="Белый", Цена=50000),
        ])
        self.index.replace([photos.record("A", vector=(1, 0)), photos.record("B", vector=(0.8, 0.6))], 123)
        found = await self.service.search(b"image", params={"color": "белый", "max_price": 60000})
        self.assertEqual([p["ID"] for p in found], ["B"])
