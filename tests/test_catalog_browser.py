"""Каталог кнопками: реальные маршруты, счётчики и сохранение поисковой сессии."""
import unittest
from unittest.mock import patch

import pandas as pd

from config import ADMIN_ID, ITEM_MENU_CATALOG
from handlers import bot_catalog
from services import catalog, conversation
from services.catalog_browser import ALL, OTHER, CatalogBrowser, token
import test_product_features as product_features


def products():
    return pd.DataFrame([
        {"ID": identifier, "Название": name, "Категория": category, "Подкатегория": subcategory,
         "Цена": price, "Фото": "", "Показывать": "Да"}
        for identifier, name, category, subcategory, price in (
            ("125", "Милан", "Шкаф", "6 дв", 40000),
            ("MIC00002", "Анна", "Шкаф", "6 дв", 50000),
            ("MIC00003", "Спутник", "Шкаф", "3 дв", 30000),
            ("MIC00004", "Ника", "Тумба", "", 18000),
        )
    ])


class CatalogBrowserTests(unittest.TestCase):
    def test_counts_exclude_hidden_missing_and_ambiguous_ids(self):
        frame = products()
        hidden = frame.iloc[0].to_dict() | {"ID": "hidden", "Показывать": "Нет"}
        missing = frame.iloc[0].to_dict() | {"ID": ""}
        duplicate = frame.iloc[0].to_dict() | {"ID": "mic00003"}
        browser = CatalogBrowser(pd.concat([frame, pd.DataFrame([hidden, missing, duplicate])], ignore_index=True))
        self.assertEqual({choice.label: choice.count for choice in browser.categories()}, {"Тумба": 1, "Шкаф": 2})
        self.assertEqual([(choice.label, choice.count) for choice in browser.subcategories(token("шкаф"))], [("6 дв", 2)])

    def test_empty_subcategory_has_its_own_section_and_categories_without_subcategories_skip_step(self):
        frame = products()
        frame.loc[2, "Подкатегория"] = ""
        browser = CatalogBrowser(frame)
        self.assertEqual({choice.label: choice.count for choice in browser.subcategories(token("шкаф"))},
                         {"Прочие": 1, "6 дв": 2})
        _, found, count = browser.products(token("шкаф"), OTHER, limit=40)
        self.assertEqual(count, 1)
        self.assertEqual(found[0]["ID"], "MIC00003")
        self.assertEqual(browser.subcategories(token("тумба")), [])

    def test_case_spaces_and_yo_do_not_split_categories_or_subcategories(self):
        frame = products()
        frame.loc[1, "Категория"] = "  ШКАФ  "
        frame.loc[1, "Подкатегория"] = "  6   ДВ  "
        browser = CatalogBrowser(frame)
        self.assertEqual(browser.category(token("шкаф")).count, 3)
        self.assertEqual(browser.subcategories(token("шкаф"))[-1].count, 2)

    def test_forty_limit_is_applied_after_count_and_sorting(self):
        frame = pd.concat([products().iloc[:1]] * 55, ignore_index=True)
        frame["ID"] = [f"id-{i}" for i in range(55)]
        frame["Цена"] = list(reversed(range(55)))
        browser = CatalogBrowser(frame)
        _, found, count = browser.products(token("шкаф"), token("6 дв"), limit=40)
        self.assertEqual((count, len(found)), (55, 40))
        self.assertEqual([product["Цена"] for product in found], list(range(40)))

    def test_invalid_sections_do_not_fall_back_to_other_products(self):
        browser = CatalogBrowser(products())
        for category, subcategory in (("missing", ALL), (token("шкаф"), "missing"), (token("тумба"), token("6 дв"))):
            with self.subTest(category=category, subcategory=subcategory), self.assertRaises(ValueError):
                browser.products(category, subcategory, limit=40)
        self.assertEqual(CatalogBrowser(None).categories(), [])


class CatalogRoutingTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = product_features.ProductFeaturesRoutingTests.asyncTearDown
    transport = product_features.ProductFeaturesRoutingTests.transport
    send = product_features.ProductFeaturesRoutingTests.send
    press = product_features.ProductFeaturesRoutingTests.press
    buttons = product_features.ProductFeaturesRoutingTests.buttons

    async def asyncSetUp(self):
        await product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.products = products()
        catalog.CATALOG_CACHE = self.products

    async def tap(self, label, user=1):
        matches = [button for button in self.buttons() if button.text.startswith(label)]
        self.assertEqual(len(matches), 1, label)
        await self.press(matches[0].callback_data, user=user, message=self.messages[-1])

    async def open_six_doors(self, user=1):
        await self.send(ITEM_MENU_CATALOG, user=user)
        await self.tap("🪑 Смотреть", user)
        await self.tap("Шкаф", user)
        await self.tap("6 дв", user)

    async def test_catalog_entry_channels_and_return_keep_all_existing_links(self):
        await self.send(ITEM_MENU_CATALOG)
        self.assertIn("🪑 Смотреть товары в боте", [button.text for button in self.buttons()])
        with patch.object(bot_catalog.catalog_source, "get_catalog", side_effect=AssertionError("Channels need no catalog")):
            await self.tap("📢 Каталоги")
            self.assertEqual([(button.text, button.url) for button in self.buttons() if button.url], list(bot_catalog.CHANNELS))
            await self.tap("⬅️ Назад в каталог")
        self.assertIn("Как хотите", self.messages[-1].text)

    async def test_category_subcategory_cards_and_back_navigation(self):
        await self.send(ITEM_MENU_CATALOG)
        await self.tap("🪑 Смотреть")
        self.assertIn("Шкаф (3)", [button.text for button in self.buttons()])
        await self.tap("Шкаф")
        self.assertIn("6 дв (2)", [button.text for button in self.buttons()])
        await self.tap("6 дв")
        self.assertIn("Милан", self.messages[-1].text)
        self.assertEqual(self.messages[-1].reply_markup.inline_keyboard[1][1].text, "1/2")
        await self.tap("➡️ Следующий")
        self.assertIn("Анна", self.messages[-1].text)
        await self.tap("➡️ Следующий")
        self.assertIn("Милан", self.messages[-1].text)
        await self.tap("⬅️ Подкатегории")
        await self.tap("3 дв")
        self.assertIn("Спутник", self.messages[-1].text)
        await self.tap("📚 Категории")
        await self.tap("Тумба")
        self.assertIn("Ника", self.messages[-1].text)
        self.assertFalse(any(button.text == "⬅️ Подкатегории" for button in self.buttons()))

    async def test_catalog_preserves_text_search_and_works_after_session_expiry(self):
        session = conversation.create_session(1)
        session["query"] = {"category": "диван", "max_price": 60000}
        conversation.set_search_results(1, [self.products.iloc[3].to_dict()])
        await self.open_six_doors()
        self.assertEqual(session["query"], {"category": "диван", "max_price": 60000})
        self.assertEqual(conversation.get_search_results(1)[0]["ID"], "MIC00004")
        self.assertEqual(session["product_message_ids"], set())
        next_button = next(button.callback_data for button in self.buttons() if button.text == "➡️ Следующий")
        conversation.SESSIONS.clear()
        await self.press(next_button)
        self.assertIn("Анна", self.messages[-1].text)

    async def test_summary_counts_all_results_but_cards_obey_limit(self):
        with patch.object(bot_catalog, "get_search_limit", return_value=1):
            await self.open_six_doors()
            self.assertIn("Найдено: 2. Показан первый товар.", self.messages[-2].text)
            await self.tap("➡️ Следующий")
            self.assertIn("Милан", self.messages[-1].text)
            self.assertEqual(self.messages[-1].reply_markup.inline_keyboard[1][1].text, "1/1")
            await self.tap("⬅️ Подкатегории")
            await self.tap("Все подкатегории")
            self.assertIn("Найдено: 3.", self.messages[-2].text)

    async def test_details_follow_stable_id_after_sort_order_changes_and_return(self):
        await self.open_six_doors()
        details = next(button.callback_data for button in self.buttons() if button.text == "ℹ️ Подробнее")
        self.products.loc[0, "Цена"] = 70000
        self.products.loc[1, "Цена"] = 1000
        await self.press(details)
        self.assertIn("Милан", self.messages[-1].text)
        self.assertIn("70 000", self.messages[-1].text)
        await self.tap("↩️ Вернуться к товарам")
        self.assertIn("Милан", self.messages[-1].text)
        self.assertEqual(self.messages[-1].reply_markup.inline_keyboard[1][1].text, "2/2")

    async def test_hidden_product_is_not_disclosed_by_old_detail_button(self):
        await self.open_six_doors()
        details = next(button.callback_data for button in self.buttons() if button.text == "ℹ️ Подробнее")
        self.products.loc[0, "Показывать"] = "Нет"
        offset = len(self.messages)
        await self.press(details)
        self.assertTrue(any("больше недоступен" in (message.text or "") for message in self.messages[offset:]))
        self.assertFalse(any("Милан" in (message.text or "") for message in self.messages[offset:]))

    async def test_catalog_cards_keep_favorites_and_admin_actions(self):
        await self.open_six_doors()
        self.assertIn("🤍 В избранное", [button.text for button in self.buttons()])
        self.assertFalse(any((button.callback_data or "").startswith("adm:") for button in self.buttons()))
        await self.tap("🤍 В избранное")
        self.assertTrue(self.store.contains(1, "125"))
        await self.open_six_doors(ADMIN_ID)
        self.assertIn("📷 Добавить фото", [button.text for button in self.buttons()])
        await self.tap("📷 Добавить фото", ADMIN_ID)
        self.assertEqual(self.media.store.get(ADMIN_ID)["identifier"], "125")

    async def test_stale_sections_unavailable_catalog_and_private_access(self):
        await self.press("bc:category:missing")
        self.assertIn("Выберите категорию", self.messages[-1].text)
        await self.press(f"bc:page:{token('шкаф')}:{ALL}:bad")
        self.assertIn("Кнопка устарела", self.messages[-2].text)
        with patch.object(bot_catalog.catalog_source, "get_catalog", return_value=None):
            await self.press("bc:categories")
        self.assertIn("временно недоступен", self.messages[-1].text)
        offset = len(self.messages)
        for kwargs in ({"chat_type": "group"}, {"chat_id": 98765}):
            await self.press("bc:categories", **kwargs)
        self.assertEqual(len(self.messages), offset)

    async def test_long_category_subcategory_and_product_ids_fit_telegram_buttons(self):
        category = "Категория " + "я" * 100
        subcategory = "Подкатегория " + "ю" * 100
        self.products.loc[0, ["Категория", "Подкатегория", "ID"]] = [category, subcategory, "ID" + "я" * 100]
        for data in (f"bc:category:{token(category)}", f"bc:items:{token(category)}:{token(subcategory)}"):
            await self.press(data)
            self.assertTrue(all(len(button.callback_data.encode("utf-8")) <= 64 for button in self.buttons() if button.callback_data))
        await self.tap("ℹ️ Подробнее")
        self.assertIn("Милан", self.messages[-1].text)


if __name__ == "__main__":
    unittest.main(buffer=True)
