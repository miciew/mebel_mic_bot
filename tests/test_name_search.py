import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd

from services.name_search import search_by_name
from services.conversation import create_session, clear_session, get_session
from handlers.menu import start_name_search, start_search
from handlers.dialog import dialog
from handlers.start import start_command


class NameSearchTests(unittest.TestCase):
    def setUp(self):
        self.catalog = pd.DataFrame([
            {"ID": "1", "Название": "Диван Адмирал 2"},
            {"ID": "2", "Название": "Адмирал"},
            {"ID": "3", "Название": "Прима"},
            {"ID": "4", "Название": "Берёза"},
            {"ID": "5", "Название": "Адмирал 20"},
        ])

    def ids(self, text):
        return [p["ID"] for p in search_by_name(self.catalog, text)]

    def test_exact_first_and_partial_words(self):
        self.assertEqual(self.ids(' «АДМИРАЛ» '), ["2", "1", "5"])
        self.assertEqual(self.ids("Адмирал 2"), ["1"])
        self.assertEqual(self.ids("Рим"), [])
        self.assertEqual(self.ids("береза"), ["4"])

    def test_empty_and_missing_catalog(self):
        for text in ("", "   ", ".*"):
            self.assertEqual(self.ids(text), [])
        self.assertEqual(search_by_name(None, "Адмирал"), [])
        self.assertEqual(search_by_name(pd.DataFrame([{"ID": 1}]), "Адмирал"), [])

    def test_factory_filter(self):
        catalog = pd.DataFrame([
            {"ID": "1", "Название": "Аделина", "Категория": "Спальня", "Фабрика": "Фараон"},
            {"ID": "2", "Название": "Аделина", "Категория": "Спальня", "Производитель": "Другая"},
            {"ID": "3", "Название": "Аделина 2", "Категория": "Спальня", "Производитель": "Фабрика «Фараон»"},
            {"ID": "4", "Название": "Фараон"},
        ])
        cases = {
            "Аделина Фараон": ["1", "3"],
            "спальня Аделина фабрика Фараон": ["1", "3"],
            "ФАБРИКИ «ФАРАОН» Аделина": ["1", "3"],
            "Аделина производитель Другая": ["2"],
            "Аделина неизвестная фабрика": [],
            "Аделина": ["1", "2", "3"],
            "Фараон": ["4"],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual([p["ID"] for p in search_by_name(catalog, query)], expected)

    def test_category_and_subcategory(self):
        catalog = pd.DataFrame([
            {"ID": "1", "Название": "Адмирал", "Категория": "Диван", "Подкатегория": "Угловой"},
            {"ID": "2", "Название": "Адмирал", "Категория": "Диван", "Подкатегория": "Тройка"},
            {"ID": "3", "Название": "Адмирал", "Категория": "Кухня", "Подкатегория": "Угловой"},
            {"ID": "4", "Название": "Адмирал 2", "Категория": "Шкаф", "Подкатегория": "Купе"},
        ])
        cases = {
            "угол адмирал": ["1", "3"],
            "тройка адмирал": ["2"],
            "диван угол адмирал": ["1"],
            "кухня угловая адмирал": ["3"],
            "адмирал диван": ["1", "2"],
            "шкаф купе адмирал 2": ["4"],
            "диван 3-ка адмирал": ["2"],
            "шкаф тройка адмирал": [],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual([p["ID"] for p in search_by_name(catalog, query)], expected)


class NameSearchDialogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user_id = 987654321
        clear_session(self.user_id)
        self.message = SimpleNamespace(
            from_user=SimpleNamespace(id=self.user_id),
            chat=SimpleNamespace(id=self.user_id, type="private"),
            text="Адмирал", answer=AsyncMock(),
        )

    def tearDown(self):
        clear_session(self.user_id)

    async def test_entry_resets_filters_and_bypasses_parser(self):
        create_session(self.user_id)["query"] = {"color": "красный"}
        await start_name_search(self.message)
        self.assertEqual(get_session(self.user_id)["query"], {})
        catalog = pd.DataFrame([{"ID": "1", "Название": "Адмирал"}])
        with patch("handlers.dialog.typing", new_callable=AsyncMock), \
             patch("handlers.dialog.get_catalog", return_value=catalog), \
             patch("handlers.dialog.parse_query") as parser, \
             patch("handlers.dialog.send_product", new_callable=AsyncMock) as send:
            await dialog(self.message)
            parser.assert_not_called()
            send.assert_awaited_once()
            self.assertEqual(len(get_session(self.user_id)["search_results"]), 1)
            self.message.text = "Неизвестная модель"
            await dialog(self.message)
            self.assertEqual(get_session(self.user_id)["search_results"], [])

    async def test_exit_to_normal_search_and_start(self):
        await start_name_search(self.message)
        with patch("services.search.get_next_question", return_value=None), \
             patch("handlers.unified_search.get_catalog", return_value=pd.DataFrame([{"ID": "1"}])):
            await start_search(self.message)
        self.assertNotEqual(get_session(self.user_id).get("search_mode"), "name")
        await start_name_search(self.message)
        await start_command(self.message)
        self.assertIsNone(get_session(self.user_id))


if __name__ == "__main__":
    unittest.main()
