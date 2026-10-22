import unittest

import pandas as pd

from services.id_search import search_by_id, search_by_ids


class IdSearchTests(unittest.TestCase):
    def test_exact_id_case_and_whitespace_preserve_original_identifier(self):
        catalog = pd.DataFrame([
            {"ID": "MIC00069", "Название": "Милан"},
            {"ID": "MIC000690", "Название": "Милан 2"},
            {"ID": "X-MIC00069", "Название": "Другой"},
        ])
        for query in ("MIC00069", "mic00069", "  Mic00069  "):
            with self.subTest(query=query):
                self.assertEqual([p["ID"] for p in search_by_id(catalog, query)], ["MIC00069"])
        for query in ("MIC0006", "Милан", "69", "", "   "):
            with self.subTest(query=query):
                self.assertEqual(search_by_id(catalog, query), [])

    def test_leading_zeros_and_punctuation_are_significant(self):
        catalog = pd.DataFrame([{"ID": value} for value in ("00125", "125", "MIC-125", "MIC125")])
        for query in ("00125", "125", "MIC-125", "MIC125"):
            with self.subTest(query=query):
                self.assertEqual([p["ID"] for p in search_by_id(catalog, query)], [query])

    def test_hidden_products_and_empty_identifiers_are_excluded(self):
        catalog = pd.DataFrame([
            {"ID": "125", "Показывать": "Нет"},
            {"ID": "126", "Показывать": "Да"},
            {"ID": None, "Показывать": "Да"},
        ])
        self.assertEqual(search_by_id(catalog, "125"), [])
        self.assertEqual([p["ID"] for p in search_by_id(catalog, "126")], ["126"])
        self.assertEqual(search_by_id(catalog, "nan"), [])

    def test_unavailable_catalog_and_duplicate_identifiers(self):
        for catalog in (None, pd.DataFrame(), pd.DataFrame([{"Название": "Милан"}])):
            self.assertEqual(search_by_id(catalog, "125"), [])
        catalog = pd.DataFrame([{"ID": "MIC125"}, {"ID": "mic125"}])
        self.assertEqual(len(search_by_id(catalog, "MIC125")), 2)

    def test_multiple_ids_mixed_separators_order_and_repeated_ids(self):
        catalog = pd.DataFrame([{"ID": value} for value in ("MIC001", "MIC002", "MIC003")])
        result = search_by_ids(catalog, " , mic003  MIC001,\nMIC002\tMIC003, mic001,, ")
        self.assertEqual([p["ID"] for p in result.products], ["MIC003", "MIC001", "MIC002"])
        self.assertEqual(result.missing, [])
        self.assertEqual(result.ambiguous, [])

    def test_missing_hidden_and_ambiguous_ids_do_not_hide_good_results(self):
        catalog = pd.DataFrame([
            {"ID": "MIC001", "Показывать": "Да"},
            {"ID": "MIC002", "Показывать": "Да"},
            {"ID": "mic002", "Показывать": "Да"},
            {"ID": "MIC003", "Показывать": "Нет"},
        ])
        result = search_by_ids(catalog, "missing, MIC002 MIC001, MIC003 MISSING mic002")
        self.assertEqual([p["ID"] for p in result.products], ["MIC001"])
        self.assertEqual(result.missing, ["missing", "MIC003"])
        self.assertEqual(result.ambiguous, ["MIC002"])

    def test_empty_list_and_unavailable_catalog(self):
        catalog = pd.DataFrame([{"ID": "125"}])
        for text in ("", " , , \n\t", "  "):
            result = search_by_ids(catalog, text)
            self.assertEqual((result.products, result.missing, result.ambiguous), ([], [], []))
        for catalog in (None, pd.DataFrame(), pd.DataFrame([{"Название": "Милан"}])):
            result = search_by_ids(catalog, "MIC001, MIC002")
            self.assertEqual(result.products, [])
            self.assertEqual(result.missing, ["MIC001", "MIC002"])

    def test_all_results_above_ten_and_id_punctuation_are_preserved(self):
        ids = ["00125", "125", "MIC-125", "MIC125", *[f"MIC{i:05}" for i in range(12)]]
        catalog = pd.DataFrame([{"ID": value} for value in reversed(ids)])
        result = search_by_ids(catalog, ", ".join(ids))
        self.assertEqual([p["ID"] for p in result.products], ids)
        self.assertEqual(result.missing, [])
        self.assertEqual(result.ambiguous, [])
