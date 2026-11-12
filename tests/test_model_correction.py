"""Опечатки предлагаются локально и применяются только свежей личной кнопкой."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd

from handlers import unified_search as handler
from services import catalog, conversation
from services.unified_search import execute_search, model_suggestions, parse_search_request


PRODUCT = {"ID": "A", "Название": "Орлеан", "Категория": "Диван", "Цвет": "белый",
           "Цена": 50000, "Показывать": "Да"}


class CorrectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = pd.DataFrame([PRODUCT, dict(PRODUCT, ID="B", Название="Луна")])
        for p in (patch.object(catalog, "CATALOG_CACHE", self.frame), patch.object(conversation, "SESSIONS", {})):
            p.start()
            self.addCleanup(p.stop)
        self.session = conversation.create_session(1)
        self.session["query"] = {"name": "орлиан", "category": "диван", "color": "белый", "max_price": 60000}
        self.message = SimpleNamespace(chat=SimpleNamespace(type="private", id=1), answer=AsyncMock())

    def event(self, data):
        return SimpleNamespace(data=data, from_user=SimpleNamespace(id=1), message=self.message, answer=AsyncMock())

    def test_candidates_do_not_change_query_or_guess_numbers_or_hidden_models(self):
        query = deepcopy(self.session["query"])
        self.assertEqual(model_suggestions(self.frame, query), ["орлеан"])
        self.assertEqual(query, self.session["query"])
        for name in ("орлеан", "лу", "несуществующая модель"):
            self.assertEqual(model_suggestions(self.frame, {"name": name}), [])
        hidden = self.frame.assign(Показывать="Нет")
        self.assertEqual(model_suggestions(hidden, query), [])
        self.assertEqual(model_suggestions(self.frame, dict(query, category="кухня")), [])
        numbered = self.frame.assign(Название="Орлеан 2")
        self.assertEqual(model_suggestions(numbered, {"name": "Орлеан 3"}), [])
        self.assertEqual(model_suggestions(self.frame, {"name": "орелан"}), ["орлеан"])

    def test_typo_is_retained_until_confirmation(self):
        request = parse_search_request(self.frame, "диван Орлиан белый до 60000", allow_llm=False)
        self.assertEqual(request.params["name"], "орлиан")
        result = execute_search(self.frame, request.params)
        self.assertEqual(result.products, [])
        self.assertEqual(result.missing_model, "орлиан")
        self.assertEqual(model_suggestions(self.frame, request.params), ["орлеан"])

    async def offer(self):
        before = deepcopy(self.session["query"])
        await handler.offer_model_correction(self.message, 1)
        self.assertEqual(before, self.session["query"])
        return "mc:" + self.session["model_correction"]["token"] + ":0"

    async def test_confirmation_preserves_filters_and_runs_once(self):
        data = await self.offer()
        expected = dict(self.session["query"], name="орлеан")
        with patch("handlers.search_refinement.apply_refinement", new=AsyncMock()) as apply:
            await handler.correct_model(self.event(data))
            apply.assert_awaited_once_with(self.message, 1, expected, None)
            await handler.correct_model(self.event(data))
            self.assertEqual(apply.await_count, 1)

    async def test_stale_foreign_malformed_and_changed_catalog_do_not_apply(self):
        data = await self.offer()
        with patch("handlers.search_refinement.apply_refinement", new=AsyncMock()) as apply:
            self.message.chat.id = 2
            await handler.correct_model(self.event(data))
            self.message.chat.id = 1
            await handler.correct_model(self.event(data.rsplit(":", 1)[0] + ":-1"))
            self.session["search_revision"] += 1
            await handler.correct_model(self.event(data))
            self.session["search_revision"] -= 1
            catalog.CATALOG_CACHE = self.frame.assign(Показывать="Нет")
            await handler.correct_model(self.event(data))
            apply.assert_not_awaited()

    async def test_results_offer_correction_without_sending_products(self):
        with patch("handlers.dialog.send_product", new=AsyncMock()) as send:
            await handler.present_results(self.message, execute_search(self.frame, self.session["query"]), user_id=1)
            send.assert_not_awaited()
        self.assertIn("model_correction", self.session)
