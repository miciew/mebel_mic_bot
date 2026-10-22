"""Механизмы: разбор AI, точные фильтры, диалог и адресная запись Sheets. Без сети."""
import copy
from contextlib import ExitStack
import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pandas as pd

from handlers import dialog
from services import cache, catalog, conversation, query_parser, search
from services.formatter import format_product_details, format_search_summary
from services.mechanisms import (ANY_MECHANISM, NO_MECHANISM, WITH_MECHANISM,
                                 extract_mechanism, normalize_mechanism, product_mechanism)
from services.product_duplicates import find_duplicates
from services.product_edit import parse_product_patch, normalize_product_patch
from services.product_parser import PRODUCT_FIELDS, validate_product, parse_product, format_product_edit, parse_product_edit
from services.product_sheets import ProductSheets


def products():
    return pd.DataFrame([
        {"ID": "lift", "Название": "Мия", "Категория": "спальня", "Механизм": "Подъемный", "Цена": 100},
        {"ID": "none", "Название": "Мия", "Категория": "спальня", "Механизм": "Без механизма", "Цена": 100},
        {"ID": "unknown", "Название": "Мия", "Категория": "спальня", "Механизм": "", "Цена": 100},
        {"ID": "dolphin", "Название": "Милан", "Категория": "диван", "Механизм": "Дельфин / Выкатной", "Цена": 100},
        {"ID": "puma", "Название": "Милан", "Категория": "диван", "Механизм": "Тик-так / Пума", "Цена": 100},
    ])


class MechanismParserTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(query_parser, "get_catalog", return_value=products()))
        self.ai = self.stack.enter_context(patch.object(query_parser, "ask_llm", return_value={"success": False}))

    def test_bed_and_bedroom_with_without_mechanism_are_explicit(self):
        for category in ("спальня", "кровать"):
            for text, expected in (("с механизмом", "Подъемный"), ("без механизма", NO_MECHANISM),
                                   ("с подъёмным механизмом", "Подъемный")):
                with self.subTest(category=category, text=text):
                    parsed = query_parser.parse_query(f"{category} {text} до 100000")
                    self.assertEqual(parsed["mechanism"], expected)
        self.ai.assert_not_called()

    def test_two_word_queries_and_grouped_names_are_normalized_locally(self):
        for text, expected in (("диван дельфин", "Дельфин / Выкатной"), ("диван выкатной", "Дельфин / Выкатной"),
                               ("диван пума", "Тик-так / Пума"), ("диван тик-так", "Тик-так / Пума"),
                               ("диван еврософа", "Еврософа")):
            with self.subTest(text=text):
                self.assertEqual(query_parser.parse_query(text)["mechanism"], expected)
        self.ai.assert_not_called()

    def test_ai_mechanism_is_not_dropped_and_prompt_contains_context_rule(self):
        self.ai.return_value = {"success": True, "content": json.dumps({"category": "диван", "mechanism": "Пума"})}
        parsed = query_parser.parse_query("нужна мебель для гостиной")
        self.assertEqual(parsed["mechanism"], "Тик-так / Пума")
        self.assertIn("mechanism", self.ai.call_args.args[1])
        self.assertIn("спальня", self.ai.call_args.args[1])
        self.assertIn("Подъемный", self.ai.call_args.args[1])

    def test_unknown_mechanism_hint_can_use_ai_with_price_and_dimensions(self):
        self.ai.return_value = {"success": True, "content": json.dumps({"mechanism": "Аккордеон", "width_cm": 1})}
        parsed = query_parser.parse_query("диван с механизмом аккордеон до 100000 ширина до 200 см")
        self.assertEqual(parsed["mechanism"], "Аккордеон")
        self.assertEqual(parsed["max_width_cm"], 200)
        self.assertNotEqual(parsed["width_cm"], 1)
        self.ai.assert_called_once()

    def test_local_negative_wins_over_ai_and_invalid_types_are_ignored(self):
        self.ai.return_value = {"success": True, "content": json.dumps({"mechanism": "Подъемный"})}
        self.assertEqual(query_parser.parse_query("кровать без механизма")["mechanism"], NO_MECHANISM)
        for value in (True, ["Подъемный"], {"тип": "Подъемный"}):
            self.ai.return_value = {"success": True, "content": json.dumps({"mechanism": value})}
            self.assertIsNone(query_parser.parse_query("подберите мебель для дома")["mechanism"])

    def test_unspecified_is_not_no_mechanism_and_folding_is_not_lifting(self):
        self.assertIsNone(query_parser.parse_query("кровать")["mechanism"])
        self.assertIsNone(extract_mechanism("раскладная кровать", "кровать"))
        self.assertEqual(normalize_mechanism("да", "кровать"), "Подъемный")
        self.assertEqual(normalize_mechanism("нет", "кровать"), NO_MECHANISM)
        self.assertEqual(normalize_mechanism("с механизмом", "диван"), WITH_MECHANISM)


class MechanismFilterTests(unittest.TestCase):
    def setUp(self):
        cache.clear_cache()
        self.addCleanup(cache.clear_cache)
        self.data = products()

    def test_final_and_question_filters_exclude_unknown_values_and_respect_category(self):
        for filter_fn in (search.filter_products, search.filter_for_question):
            for value, expected in (("с механизмом", ["lift"]), ("без механизма", ["none"]),
                                     (ANY_MECHANISM, ["lift", "none", "unknown"])):
                with self.subTest(filter=filter_fn.__name__, value=value):
                    found = filter_fn(self.data, {"category": "спальня", "mechanism": value})
                    self.assertEqual(found["ID"].tolist(), expected)
            self.assertTrue(filter_fn(self.data.drop(columns="Механизм"), {"mechanism": "Подъемный"}).empty)

    def test_exact_group_matching_and_no_mechanism_is_not_positive(self):
        for value, expected in (("выкатной", ["dolphin"]), ("Пума", ["puma"]),
                                (WITH_MECHANISM, ["dolphin", "puma"])):
            self.assertEqual(search.filter_products(self.data, {"category": "диван", "mechanism": value})["ID"].tolist(), expected)
        self.assertTrue(search.filter_products(self.data, {"mechanism": "Под"}).empty)

    def test_cache_is_separate_for_different_mechanisms(self):
        with patch("services.search.get_catalog", return_value=self.data), patch("services.search.log_search"), patch("services.search.ask_llm", side_effect=AssertionError("Network forbidden")):
            first = search.search("спальня", {"category": "спальня", "mechanism": "Подъемный"})
            second = search.search("спальня", {"category": "спальня", "mechanism": NO_MECHANISM})
        self.assertEqual([p["ID"] for p in first], ["lift"])
        self.assertEqual([p["ID"] for p in second], ["none"])

    def test_question_buttons_use_filtered_catalog_and_answer_is_not_asked_again(self):
        questions = pd.DataFrame([{"category": "спальня", "field": "mechanism", "question": "Какой механизм?",
                                   "order": 1, "column": "Механизм"}])
        with patch("services.search.get_catalog", return_value=self.data), patch("services.search.get_questions", return_value=questions):
            question = search.get_next_question({"category": "спальня"})
            self.assertEqual(question["buttons"], ["Подъемный", NO_MECHANISM, ANY_MECHANISM])
            self.assertIsNone(search.get_next_question({"category": "спальня", "mechanism": "Подъемный"}))
            self.assertIsNone(search.get_next_question({"category": "спальня", "mechanism": ANY_MECHANISM}))


class MechanismProductTests(unittest.TestCase):
    def test_ai_product_prompt_and_response_include_russian_field(self):
        raw = {"Категория": "Спальня", "Название": "Мия", "Механизм": "с механизмом"}
        with patch("services.llm.ask_llm", return_value={"success": True, "content": json.dumps(raw)}) as ai:
            parsed = parse_product("Спальня Мия с механизмом")
        self.assertEqual(parsed["Механизм"], "Подъемный")
        self.assertIn('"Механизм": ""', ai.call_args.args[0])
        self.assertNotIn("[MECHANISM_RULES]", ai.call_args.args[0])
        self.assertEqual(parse_product_edit(format_product_edit(parsed)), parsed)

    def test_partial_edit_canonicalizes_and_distinguishes_absence_from_clear(self):
        original = {"Категория": "Кровать", "Механизм": "Подъемный"}
        self.assertNotIn("Механизм", normalize_product_patch(parse_product_patch("Цена: 100"), original))
        self.assertEqual(normalize_product_patch(parse_product_patch("Механизм:"), original), {"Механизм": ""})
        self.assertEqual(normalize_product_patch(parse_product_patch("Механизм: без механизма"), original), {"Механизм": NO_MECHANISM})
        self.assertEqual(normalize_product_patch({"Механизм": "с механизмом"}, original), {"Механизм": "Подъемный"})
        self.assertEqual(normalize_product_patch({"Категория": "Спальня", "Механизм": "да"}, {}),
                         {"Категория": "спальня", "Механизм": "Подъемный"})

    def test_empty_optional_field_and_no_invention_of_type(self):
        self.assertNotIn("Механизм", validate_product({"Категория": "Кровать", "Название": "Мия", "Механизм": ""}))
        for value in (ANY_MECHANISM, WITH_MECHANISM):
            with self.assertRaises(ValueError):
                product_mechanism(value, "диван")
        self.assertEqual(product_mechanism("подъёмный", "кровать"), "Подъемный")

    def test_details_and_summary_include_mechanism_once(self):
        text = format_product_details({"Название": "Мия", "Механизм": "Подъемный"})
        self.assertEqual(text.count("Механизм:"), 1)
        self.assertIn("Механизм: Подъемный", format_search_summary({"mechanism": "Подъемный"}, 1))

    def test_different_known_mechanisms_are_different_product_variants(self):
        item = {"Категория": "Диван", "Название": "Милан", "Механизм": "Дельфин"}
        self.assertEqual(find_duplicates(item, [dict(item, Механизм="Пума")]), [])
        self.assertEqual(len(find_duplicates(item, [dict(item, Механизм="Выкатной")])), 1)


class ColumnVSheets(ProductSheets):
    def __init__(self):
        super().__init__("https://docs.google.com/spreadsheets/d/offline/export?gid=0", "unused")
        self.title = "Товары"
        headers = ["ID", *[field for field in PRODUCT_FIELDS if field != "Механизм"],
                   "Опт цена", "Фото", "Приоритет", "Хит продаж", "Показывать", "Публиковать в канал", "Механизм"]
        self.values = [headers, ["125", *([""] * (len(headers) - 1))]]
        self.writes = []

    def _request(self, method, suffix="", **kwargs):
        if method == "GET":
            return {"values": copy.deepcopy(self.values)}
        assert method == "POST" and suffix == "/values:batchUpdate"
        payload = kwargs["json"]
        assert payload["valueInputOption"] == "RAW"
        for cell in payload["data"]:
            match = re.search(r"!([A-Z]+)(\d+)$", cell["range"])
            column = 0
            for letter in match[1]:
                column = column * 26 + ord(letter) - 64
            self.values[int(match[2]) - 1][column - 1] = str(cell["values"][0][0])
        self.writes.append(copy.deepcopy(payload))
        return {}


class MechanismSheetTests(unittest.TestCase):
    def test_create_edit_and_clear_write_column_v_only_when_requested(self):
        sheets = ColumnVSheets()
        self.assertEqual(sheets.values[0][21], "Механизм")
        sheets.write_product("125", {"Категория": "Кровать", "Название": "Мия", "Механизм": "Подъемный"})
        self.assertTrue(any(cell["range"].endswith("!V2") for cell in sheets.writes[-1]["data"]))
        original = sheets.existing_target("125")[1]["product"]
        before = sheets.values[1].copy()
        sheets.update_product_fields("125", {"Механизм": NO_MECHANISM}, original)
        self.assertEqual(sheets.writes[-1]["data"], [{"range": "'Товары'!V2", "values": [[NO_MECHANISM]]}])
        self.assertEqual(sheets.values[1][:21], before[:21])
        original = sheets.existing_target("125")[1]["product"]
        sheets.update_product_fields("125", {"Механизм": ""}, original)
        self.assertEqual(sheets.values[1][21], "")

    def test_category_change_blocks_context_dependent_mechanism_edit(self):
        sheets = ColumnVSheets()
        sheets.write_product("125", {"Категория": "Кровать", "Название": "Мия"})
        original = sheets.existing_target("125")[1]["product"]
        sheets.values[1][sheets.values[0].index("Категория")] = "Диван"
        with self.assertRaisesRegex(ValueError, "Категория товара изменена"):
            sheets.update_product_fields("125", {"Механизм": "Подъемный"}, original)


class MechanismDialogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        conversation.SESSIONS.clear()
        cache.clear_cache()
        self.addCleanup(conversation.SESSIONS.clear)
        self.addCleanup(cache.clear_cache)
        data = products()
        self.stack.enter_context(patch.object(catalog, "CATALOG_CACHE", data))
        self.stack.enter_context(patch.object(catalog, "QUESTIONS_CACHE", pd.DataFrame([
            {"category": "спальня", "field": "mechanism", "question": "Какой механизм?", "order": 0, "column": "Механизм"}
        ])))
        self.stack.enter_context(patch.object(dialog, "typing", new=AsyncMock()))
        self.stack.enter_context(patch.object(dialog, "log_search"))
        self.stack.enter_context(patch.object(search, "log_search"))
        self.cards = self.stack.enter_context(patch.object(dialog, "send_product", new=AsyncMock()))
        self.stack.enter_context(patch.object(query_parser, "ask_llm", side_effect=AssertionError("Network forbidden")))
        self.stack.enter_context(patch.object(search, "ask_llm", side_effect=AssertionError("Network forbidden")))

    def message(self, text):
        return SimpleNamespace(text=text, from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=1),
                               bot=SimpleNamespace(send_chat_action=AsyncMock()),
                               answer=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())))

    async def test_question_answer_category_mapping_and_no_preference(self):
        session = conversation.create_session(1)
        session["query"] = {"category": "спальня"}
        await dialog.send_question(self.message(""), search.get_next_question(session["query"]))
        await dialog.dialog(self.message("с механизмом"))
        self.assertEqual(session["query"]["mechanism"], "Подъемный")
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["lift"])
        # Повторный показ вопроса позволяет изменить выбор на «не важно».
        await dialog.send_question(self.message(""), {"field": "mechanism", "text": "Какой механизм?", "buttons": [ANY_MECHANISM]})
        await dialog.dialog(self.message(ANY_MECHANISM))
        self.assertEqual(session["query"]["mechanism"], ANY_MECHANISM)
        self.assertEqual(len(conversation.get_search_results(1)), 3)

    async def test_initial_query_with_explicit_mechanism_skips_question(self):
        await dialog.dialog(self.message("спальня без механизма"))
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["none"])
        self.cards.assert_awaited_once()
