"""Color parsing against local catalog snapshots, without network calls."""
import ast
from pathlib import Path
import unittest
from unittest.mock import Mock
from services.dimensions import parse_dimension_constraints, extract_dimension_values

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


class CatalogColorTests(unittest.TestCase):
    def setUp(self):
        self.ns = {"print": lambda *args: None, "parse_dimension_constraints": parse_dimension_constraints,
                   "extract_dimension_values": extract_dimension_values}
        exec((ROOT / "services/dictionaries.py").read_text(encoding="utf-8"), self.ns)
        tree = ast.parse((ROOT / "services/query_parser.py").read_text(encoding="utf-8"))
        tree.body = [node for node in tree.body if not (
            isinstance(node, ast.ImportFrom) and node.module.startswith("services.")
            and node.module not in ("services.mechanisms", "services.dimensions", "services.colors")
        )]
        exec(compile(tree, "services/query_parser.py", "exec"), self.ns)
        self.catalog = Mock(return_value=pd.DataFrame({
            "Цвет": ["Оливковый", "Серый", "Светло-серый", "Бежевый, Пепельный", "Зелёный", None, ""],
        }))
        self.ns["get_catalog"] = self.catalog
        self.ns["ask_llm"] = Mock(side_effect=AssertionError("Unexpected LLM call"))

    def test_new_catalog_color_is_used_by_parser(self):
        self.assertNotIn("оливковый", self.ns["COLOR_ALIASES"])
        result = self.ns["parse_query"]("хочу оливковый диван")
        self.assertEqual(result["color"], "оливковый")
        self.assertEqual(result["category"], "диван")

    def test_longest_color_and_full_combination_take_priority(self):
        for text, expected in [
            ("светло-серый диван", "светло-серый"),
            ("БЕЖЕВЫЙ,ПЕПЕЛЬНЫЙ", "бежевый, пепельный"),
            ("бежевый,   пепельный", "бежевый, пепельный"),
            ("пепельный диван", "пепельный"),
            ("зеленый диван", "зелёный"),
            ("серенький диван", "серый"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.ns["find_color"](text), expected)

    def test_no_matching_inside_words(self):
        self.assertIsNone(self.ns["find_color"]("оливковыйцвет"))
        self.assertIsNone(self.ns["find_color"]("неизвестный цвет"))

    def test_catalog_refresh_is_visible_without_dictionary_changes(self):
        self.assertIsNone(self.ns["find_color"]("терракотовый"))
        self.catalog.return_value = pd.DataFrame({"Цвет": ["Терракотовый"]})
        self.assertEqual(self.ns["find_color"]("терракотовый"), "терракотовый")

    def test_aliases_work_when_catalog_unavailable(self):
        for catalog in (None, pd.DataFrame(), pd.DataFrame({"Название": ["Диван"]})):
            self.catalog.return_value = catalog
            self.assertEqual(self.ns["find_color"]("серенький"), "серый")
            self.assertIsNone(self.ns["find_color"]("оливковый"))


if __name__ == "__main__":
    unittest.main()
