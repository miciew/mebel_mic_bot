"""Группировка не меняет выборку, индексы товаров и ограничения поиска."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from handlers import dialog
from services import conversation
from services.model_groups import group_models, models_page, variants_page
import test_search_results_view as results_view_tests

PRODUCT = results_view_tests.PRODUCT


class ModelGroupingTests(unittest.TestCase):
    def test_model_variants_normalize_case_quotes_spaces_and_yo(self):
        products = [dict(PRODUCT, ID="A", Название='«Орлёан»', Цена="72 000 ₽"),
                    dict(PRODUCT, ID="B", Название=" ОРЛЕАН ", Цвет="белый", Размер="200", Цена="68к"),
                    dict(PRODUCT, ID="C", Название="Орлеан", Цена="")]
        before = [item.copy() for item in products]
        groups = group_models(products)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].indices, [0, 1, 2])
        text, _ = models_page(products)
        self.assertIn("3 варианта · от 68 000 ₽", text)
        self.assertEqual(products, before)

    def test_same_name_in_different_categories_or_factories_is_separate(self):
        products = [dict(PRODUCT, Категория="Диван", Фабрика="Первая"),
                    dict(PRODUCT, Категория="Диваны", Фабрика="ПЕРВАЯ"),
                    dict(PRODUCT, Категория="Кровать", Фабрика="Первая"),
                    dict(PRODUCT, Фабрика="Другая"), dict(PRODUCT)]
        self.assertEqual([g.indices for g in group_models(products)], [[0, 1], [2], [3], [4]])

    def test_missing_names_are_never_combined(self):
        products = [{"ID": "A", "Категория": "диван"}, {"ID": "B", "Категория": "диван", "Название": float("nan")}]
        self.assertEqual([g.indices for g in group_models(products)], [[0], [1]])

    def test_unknown_prices_are_ignored_and_zero_is_valid(self):
        products = [dict(PRODUCT, Цена=value) for value in (float("nan"), "неизвестно", -1, True)]
        self.assertIn("цена уточняется", models_page(products)[0])
        self.assertIn("от 0 ₽", models_page([*products, dict(PRODUCT, Цена=0)])[0])

    def test_group_order_follows_search_order_without_fetching_more_products(self):
        products = [dict(PRODUCT, Название=name) for name in ("Вторая", "Первая", "Вторая", "Третья")]
        self.assertEqual([g.indices for g in group_models(products)], [[0, 2], [1], [3]])
        self.assertEqual(sum(len(g.indices) for g in group_models(products)), len(products))

    def test_pages_count_models_and_variant_buttons_keep_global_indices(self):
        products = [dict(PRODUCT, Название=f"Модель {i}") for i in range(12)]
        text, keyboard = models_page(products, 1)
        self.assertIn("11]", text)
        self.assertIn("Страница 2/2", text)
        callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        self.assertIn("models:group:10:0", callbacks)
        products = [dict(PRODUCT, Название="Орлеан" if i % 2 == 0 else "Другая") for i in range(25)]
        text, keyboard = variants_page(products, 0, 1)
        self.assertIn("11]", text)
        self.assertEqual([b.callback_data for b in keyboard.inline_keyboard[0]],
                         ["models:card:20", "models:card:22", "models:card:24"])

    def test_large_labels_respect_telegram_length(self):
        products = [dict(PRODUCT, Название="😀" * 1000 + str(i), Фабрика="🪑" * 1000) for i in range(10)]
        for text in (models_page(products)[0], variants_page(products, 0)[0]):
            self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 4096)


class ModelNavigationTests(unittest.IsolatedAsyncioTestCase):
    setUp = results_view_tests.ResultsViewTests.setUp
    event = results_view_tests.ResultsViewTests.event

    async def test_group_and_variants_pages_edit_one_message_without_media(self):
        with patch.object(dialog, "send_card_media", new=AsyncMock()) as media:
            await dialog.models_callback(self.event("models:page:0"))
            self.message.message_id = 20
            await dialog.models_callback(self.event("models:group:0:0"))
            await dialog.models_callback(self.event("models:group:0:1"))
        self.assertEqual(self.session["search_view"], "models")
        self.message.answer.assert_awaited_once()
        self.assertEqual(self.message.bot.edit_message_text.await_count, 2)
        self.assertIn("11]", self.message.bot.edit_message_text.call_args.kwargs["text"])
        media.assert_not_awaited()

    async def test_variant_opens_live_product_and_paging_is_within_its_model(self):
        products = [dict(PRODUCT, ID=str(i), Название="Орлеан" if i % 2 == 0 else "Другая") for i in range(5)]
        conversation.set_search_results(1, products)
        self.session["product_message_ids"] = {10}
        updated = dict(products[2], Цена=80000)
        with patch.object(dialog, "find_current_product", return_value=updated), \
                patch.object(dialog, "typing", new=AsyncMock()), \
                patch.object(dialog, "product_options", return_value={}), \
                patch.object(dialog, "product_whatsapp_url", return_value="https://wa.me/79990000000"), \
                patch.object(dialog, "send_card_media", new=AsyncMock(return_value=[SimpleNamespace(message_id=30)])) as media:
            await dialog.models_callback(self.event("models:card:2"))
        self.assertEqual(media.call_args.args[1]["Цена"], 80000)
        markup = media.call_args.args[3]
        self.assertEqual([b.callback_data for b in markup.inline_keyboard[1]],
                         ["models:card:0", "ignore", "models:card:4"])
        self.assertEqual(markup.inline_keyboard[1][1].text, "2/3")
        self.assertIn("models:group:0:0", [b.callback_data for row in markup.inline_keyboard for b in row])

    async def test_stale_or_out_of_range_model_buttons_do_not_open_products(self):
        with patch.object(dialog, "send_current_product", new=AsyncMock()) as send:
            for data in ("models:card:-1", "models:card:999", "models:group:9:0", "models:group:0:-1"):
                await dialog.models_callback(self.event(data))
            conversation.set_search_results(1, list(reversed(self.products)))
            await dialog.models_callback(self.event("models:card:0"))
        send.assert_not_awaited()

    async def test_new_search_during_acknowledgement_does_not_open_model(self):
        event = self.event("models:group:0:0")

        async def replace(**kwargs):
            conversation.set_search_results(1, list(reversed(self.products)))

        event.answer.side_effect = replace
        with patch.object(dialog, "send_models", new=AsyncMock()) as send:
            await dialog.models_callback(event)
        send.assert_not_awaited()

    async def test_model_page_sent_during_new_search_is_not_registered_for_new_results(self):
        async def replace(*args, **kwargs):
            conversation.set_search_results(1, list(reversed(self.products)))
            return SimpleNamespace(message_id=30)

        self.message.answer.side_effect = replace
        await dialog.models_callback(self.event("models:page:0"))
        self.assertNotIn(30, self.session["product_message_ids"])
        self.assertNotIn("models_message_id", self.session)

    async def test_refinement_keeps_model_mode_and_resets_previous_page_message(self):
        self.session["search_view"] = "models"
        self.session["models_message_id"] = 20
        conversation.set_search_results(1, self.products[:2])
        self.assertNotIn("models_message_id", self.session)
        with patch.object(dialog, "typing", new=AsyncMock()), \
                patch.object(dialog, "send_card_media", new=AsyncMock()) as media:
            await dialog.send_product(self.message, self.products[0], total=2, user_id=1)
        self.assertIn("Моделей: 1", self.message.answer.call_args.args[0])
        self.assertIn("2 варианта", self.message.answer.call_args.args[0])
        media.assert_not_awaited()
