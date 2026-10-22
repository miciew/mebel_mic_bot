"""Consistent color handling with offline Sheets and Telegram transports."""
import unittest
from unittest.mock import patch

import pandas as pd

from handlers.dialog import normalize_answer
from services import catalog, conversation, query_parser, search
from services.colors import normalize_colors
from services.card_settings import CardSettings
from services.formatter import format_product, format_product_details
from services.product_parser import validate_product, parse_product_edit, format_product_edit
from services.product_edit import normalize_product_patch
from services.product_duplicates import colors
from test_add_product import MemorySheets, row, HEADERS
import test_corner_pairs as corner_tests


COMBINATIONS = ["Белый, Дуб вотан, Деревянный", "белый, дуб вотан, деревянный",
                " Белый ,  дуб  вотан, деревянный "]
CANONICAL = "белый, дуб вотан, деревянный"


class ColorNormalizationTests(unittest.TestCase):
    def test_case_spacing_and_duplicate_components_share_one_format(self):
        for value in (*COMBINATIONS, "БЕЛЫЙ, ДУБ ВОТАН, ДЕРЕВЯННЫЙ, белый"):
            with self.subTest(value=value):
                self.assertEqual(normalize_colors(value), CANONICAL)
                self.assertEqual(normalize_colors(normalize_colors(value)), CANONICAL)
        for value in (None, float("nan"), pd.NA, "", " , , "):
            self.assertEqual(normalize_colors(value), "")

    def test_catalog_loading_normalizes_existing_colors_without_changing_source(self):
        source = pd.DataFrame({"Цвет": COMBINATIONS, "Название": ["A", "B", "C"],
                               "search_color": COMBINATIONS})
        result = catalog._normalize(source)
        self.assertEqual(result["Цвет"].tolist(), [CANONICAL] * 3)
        self.assertEqual(result["search_color"].tolist(), [CANONICAL] * 3)
        self.assertEqual(source["Цвет"].tolist(), COMBINATIONS)

    def test_screenshot_buttons_merge_combinations_before_applying_limit(self):
        frame = pd.DataFrame({"Цвет": [*COMBINATIONS, "Белый", "белый", None, "nan"]})
        self.assertEqual(search.get_buttons_from_catalog(frame, "Цвет", limit=2), [CANONICAL, "белый"])
        self.assertEqual(search.get_buttons_from_catalog(frame.rename(columns={"Цвет": "search_color"}),
                                                       "search_color"), [CANONICAL, "белый"])
        self.assertEqual(search.get_buttons_from_catalog(pd.DataFrame({"Материал": ["Букле"]}), "Материал"),
                         ["Букле"])

    def test_both_search_filters_normalize_colors_on_both_sides(self):
        for column in ("Цвет", "search_color"):
            frame = pd.DataFrame({column: [*COMBINATIONS, "Белый", "Дуб вотан", "Серый"],
                                  "ID": ["a", "b", "c", "white", "oak", "grey"]})
            for function in (search.filter_products, search.filter_for_question):
                for query, expected in ((COMBINATIONS[2], ["a", "b", "c"]),
                                        ("ДУБ   ВОТАН", ["a", "b", "c", "oak"]),
                                        ("БЕЛЫЙ", ["a", "b", "c", "white"])):
                    with self.subTest(column=column, function=function.__name__, query=query):
                        self.assertEqual(function(frame, {"color": query})["ID"].tolist(), expected)

    def test_catalog_color_and_llm_color_are_returned_in_lowercase(self):
        frame = pd.DataFrame({"Цвет": COMBINATIONS})
        with patch("services.query_parser.get_catalog", return_value=frame):
            self.assertEqual(query_parser.find_color("БЕЛЫЙ,ДУБ ВОТАН,ДЕРЕВЯННЫЙ"), CANONICAL)
            self.assertEqual(query_parser.find_color("Дуб Вотан"), "дуб вотан")
        with patch("services.query_parser.get_catalog", return_value=pd.DataFrame()), \
                patch("services.query_parser.ask_llm_manager", return_value={"color": "Новый  ЦВЕТ"}):
            self.assertEqual(query_parser.parse_query("нужен диван особого оттенка")["color"], "новый цвет")
        self.assertEqual(normalize_answer("color", COMBINATIONS[2]), CANONICAL)

    def test_creation_manual_edit_and_partial_edit_normalize_colors(self):
        product = validate_product({"Название": "Модель", "Категория": "Кухня", "Цвет": COMBINATIONS[2]})
        self.assertEqual(product["Цвет"], CANONICAL)
        raw = dict(product, Цвет=COMBINATIONS[0])
        self.assertEqual(parse_product_edit(format_product_edit(raw))["Цвет"], CANONICAL)
        self.assertEqual(normalize_product_patch({"Цвет": COMBINATIONS[2]}, product)["Цвет"], CANONICAL)
        self.assertEqual(normalize_product_patch({"Цвет": ""}, product), {"Цвет": ""})
        self.assertNotIn("Цвет", normalize_product_patch({"Название": "Другая"}, product))

    def test_duplicate_color_sets_ignore_register_and_spacing(self):
        for value in COMBINATIONS:
            self.assertEqual(colors(value), {"белый", "дуб вотан", "деревянный"})
        self.assertNotEqual(colors("Белый"), colors("Белый мрамор"))

    def test_sheet_creation_writes_lowercase_and_retries_without_duplicate_write(self):
        sheets = MemorySheets()
        payload = {"Название": "Модель", "Категория": "Кухня", "Цвет": COMBINATIONS[2]}
        sheets.write_product("READY-001", payload)
        self.assertEqual(sheets.existing_target("READY-001")[1]["product"]["Цвет"], CANONICAL)
        self.assertEqual(payload["Цвет"], COMBINATIONS[2])
        self.assertEqual(sheets.state("READY-001", payload)[0], "written")
        sheets.write_product("READY-001", dict(payload, Цвет=COMBINATIONS[0]))
        self.assertEqual(len(sheets.writes), 1)

    def test_sheet_edit_keeps_conflict_detection_and_ignores_case_only_changes(self):
        sheets = MemorySheets([row("125", Категория="Кухня", Название="Модель", Цвет="Серый")])
        original = sheets.existing_target("125")[1]["product"]
        sheets.values[1][HEADERS.index("Цвет")] = "СЕРЫЙ"
        sheets.update_product_fields("125", {"Цвет": COMBINATIONS[2]}, original)
        self.assertEqual(sheets.existing_target("125")[1]["product"]["Цвет"], CANONICAL)
        sheets.update_product_fields("125", {"Цвет": COMBINATIONS[0]}, original)
        self.assertEqual(len(sheets.writes), 1)
        with self.assertRaisesRegex(ValueError, "изменено другим"):
            sheets.update_product_fields("125", {"Цвет": "Чёрный"}, original)

    def test_both_card_types_display_lowercase_without_changing_description(self):
        options = CardSettings(("Цвет", "Описание"), ("Цвет", "Описание"), ())
        product = {"Цвет": COMBINATIONS[0], "Описание": "Белый диван"}
        with patch("services.card_settings._settings", options):
            for renderer in (format_product, format_product_details):
                text = renderer(product)
                self.assertIn(CANONICAL, text)
                self.assertIn("Белый диван", text)

    def test_fallback_question_buttons_are_normalized_and_deduplicated(self):
        frame = pd.DataFrame({"Категория": ["кухня"]})
        questions = pd.DataFrame([{"category": "кухня", "field": "color", "question": "Цвет?",
                                   "buttons": "Белый, белый, Дуб Вотан, дуб вотан", "order": 1}])
        with patch("services.search.get_catalog", return_value=frame), \
                patch("services.search.get_questions", return_value=questions):
            self.assertEqual(search.get_next_question({"category": "кухня"})["buttons"], ["белый", "дуб вотан"])

    def test_cache_uses_same_key_for_case_and_separator_variants(self):
        with patch("services.search.get_cache", return_value=[{"ID": "cached"}]) as get_cache:
            for value in COMBINATIONS:
                search.search("", {"color": value})
        self.assertEqual(len({call.args[0] for call in get_cache.call_args_list}), 1)


class ColorNormalizationJourneys(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(corner_tests.CornerPairJourneys.setUpClass.__func__)
    tearDownClass = classmethod(corner_tests.CornerPairJourneys.tearDownClass.__func__)
    setUp = corner_tests.CornerPairJourneys.setUp
    asyncTearDown = corner_tests.CornerPairJourneys.asyncTearDown
    transport = corner_tests.CornerPairJourneys.transport
    send = corner_tests.CornerPairJourneys.send
    click = corner_tests.CornerPairJourneys.click
    replies = corner_tests.CornerPairJourneys.replies

    async def test_one_combination_button_returns_all_case_variants(self):
        self.products = pd.DataFrame([
            {"ID": str(index), "Название": f"Модель {index}", "Категория": "Кухня", "Подкатегория": "Прямой",
             "Цвет": color, "Цена": 30000, "Фото": ""}
            for index, color in enumerate([*COMBINATIONS, "Белый"])
        ])
        catalog.CATALOG_CACHE = self.products
        catalog.QUESTIONS_CACHE = pd.DataFrame([
            {"category": "*", "field": "color", "question": "Цвет?", "column": "Цвет", "order": 0},
        ])
        await self.send("кухня")
        self.assertEqual(conversation.get_session(1)["current_question_data"]["buttons"],
                         ["Любой цвет", CANONICAL, "белый"])
        await self.send(CANONICAL)
        self.assertEqual(conversation.get_session(1)["query"]["color"], CANONICAL)
        self.assertEqual([p["ID"] for p in conversation.get_search_results(1)], ["0", "1", "2"])
        self.assertIn(CANONICAL, self.replies()[-1].text)


if __name__ == "__main__":
    unittest.main()
