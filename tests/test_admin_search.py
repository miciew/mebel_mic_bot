"""Общий поиск в админке: маршрутизация, меню, фото и защита черновиков."""
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from config import ADMIN_ID, ITEM_MENU_SEARCH
from handlers import admin_mode, photo_search, search_refinement, search_return, search_explanation
from handlers.admin_middleware import AdminWorkflowMiddleware
from handlers.admin_search import AdminSearchPresentation
from keyboards.admin_menu import ADMIN_TITLE, CUSTOMERS, UNAVAILABLE
from keyboards.main_menu import ADMIN, FAVORITES, REFINE_SEARCH
from services import conversation
from services.admin_workflows import AdminWorkflows
from services.crm.drafts import CRMDrafts
from services.product_edit_drafts import ProductEditDrafts
import test_admin_mode as admin_tests


class AdminSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_correction_preserves_admin_mode_and_blocks_active_draft(self):
        from handlers import unified_search
        self.routers = (*self.routers, unified_search.router)
        self.dp.include_router(unified_search.router)
        await self.open_search()
        await self.send("модель: Милон", user=ADMIN_ID)
        session = conversation.get_session(ADMIN_ID)
        self.assertEqual(session["query"]["name"], "милон")
        correction = next(b.callback_data for b in self.buttons() if (b.callback_data or "").startswith("mc:"))
        await self.press(correction, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(session["query"]["name"], "милан")
        self.assertEqual(session["search_results"][0]["ID"], "125")
        self.assertEqual(self.mode(), "admin")
        self.assertIn("adm:edit:125", [b.callback_data for b in self.buttons()])
        await self.send("модель: Милон", user=ADMIN_ID)
        correction = next(b.callback_data for b in self.buttons() if (b.callback_data or "").startswith("mc:"))
        await self.editor.begin(ADMIN_ID, ADMIN_ID, "125")
        await self.press(correction, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["name"], "милон")

    async def test_cheaper_flow_preserves_admin_and_returns_to_source(self):
        import pandas as pd
        from handlers import product_similar
        from services import catalog
        source = self.products.iloc[0].to_dict()
        alternative = dict(source, ID="ALT", Название="Другой диван", Цена=source["Цена"] - 1)
        catalog.CATALOG_CACHE = pd.concat([self.products, pd.DataFrame([alternative])], ignore_index=True)
        self.routers = (*self.routers, product_similar.router)
        self.dp.include_router(product_similar.router)
        await self.open_search()
        await self.send("125", user=ADMIN_ID)
        await self.press("similar:open:125", user=ADMIN_ID, message=self.messages[-1])
        action = next(b.callback_data for b in self.buttons() if (b.callback_data or "").startswith("similar:cheaper:"))
        await self.press(action, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual([p["ID"] for p in conversation.get_search_results(ADMIN_ID)], ["ALT"])
        back = next(b.callback_data for b in self.buttons() if (b.callback_data or "").startswith("similar:back:"))
        await self.press(back, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["ids"], ["125"])
        self.assertEqual(self.mode(), "admin")

    async def test_similar_size_flow_and_return_preserve_admin_mode(self):
        import pandas as pd
        from handlers import product_similar
        from services import catalog

        self.products["Размер"] = ["240", "300"]
        alternative = dict(self.products.iloc[0].to_dict(), ID="ALT", Название="Другой диван", Размер="225")
        catalog.CATALOG_CACHE = pd.concat([self.products, pd.DataFrame([alternative])], ignore_index=True)
        self.routers = (*self.routers, product_similar.router)
        self.dp.include_router(product_similar.router)
        await self.open_search()
        await self.send("125", user=ADMIN_ID)
        await self.press("similar:open:125", user=ADMIN_ID, message=self.messages[-1])
        mode = next(b.callback_data for b in self.buttons() if (b.callback_data or "").startswith("similar:sizes:"))
        await self.press(mode, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual([p["ID"] for p in conversation.get_search_results(ADMIN_ID)], ["ALT"])
        callbacks = [b.callback_data or "" for b in self.buttons()]
        self.assertIn("adm:edit:ALT", callbacks)
        self.assertNotIn("fav:add:ALT", callbacks)
        back = next(data for data in callbacks if data.startswith("similar:back:"))
        await self.press(back, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["ids"], ["125"])
        self.assertEqual(conversation.get_search_results(ADMIN_ID)[0]["ID"], "125")
        self.assertEqual(self.mode(), "admin")
        await self.editor.begin(ADMIN_ID, ADMIN_ID, "125")
        await self.press("similar:open:125", user=ADMIN_ID, message=self.messages[-1])
        self.assertNotIn("similar_menu", conversation.get_session(ADMIN_ID))

    async def test_model_groups_preserve_admin_search_and_product_actions(self):
        await self.open_search()
        await self.send("125 MIC00002", user=ADMIN_ID)
        original_transport = self.bot.session.make_request.side_effect

        async def transport(bot, method, **kwargs):
            if method.__api_method__ == "editMessageText":
                self.calls.append(method)
                for index, message in enumerate(self.messages):
                    if message.message_id == method.message_id:
                        updated = message.model_copy(update={"text": method.text, "reply_markup": method.reply_markup}).as_(bot)
                        self.messages[index] = updated
                        return updated
            return await original_transport(bot, method, **kwargs)

        self.bot.session.make_request.side_effect = transport
        session = conversation.get_session(ADMIN_ID)
        query = dict(session["query"])
        await self.press("models:page:0", user=ADMIN_ID, message=self.messages[-1])
        self.assertIn("Моделей: 2", self.messages[-1].text)
        await self.press("models:group:0:0", user=ADMIN_ID, message=self.messages[-1])
        self.assertIn("models:card:0", [b.callback_data for b in self.buttons()])
        await self.press("models:card:0", user=ADMIN_ID, message=self.messages[-1])
        callbacks = [b.callback_data or "" for b in self.buttons()]
        self.assertIn("adm:edit:125", callbacks)
        self.assertIn("models:group:0:0", callbacks)
        self.assertNotIn("fav:add:125", callbacks)
        self.assertEqual(session["search_view"], "models")
        self.assertEqual(session["query"], query)
        self.assertEqual(self.mode(), "admin")

    async def test_publication_links_work_in_admin_search_and_respect_active_draft(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from handlers import publications
        from services.channel_publisher import ChannelPublisher
        from services.publication_store import PublicationStore
        from services.publication_sheets import PUBLICATION_LINK

        await self.open_search()
        await self.send("125", user=ADMIN_ID)
        search = conversation.get_session(ADMIN_ID)
        product = {"ID": "125", PUBLICATION_LINK: "https://t.me/c/123/10\nhttps://t.me/c/123/20"}

        def remove(identifier, link):
            product[PUBLICATION_LINK] = "\n".join(x for x in product[PUBLICATION_LINK].splitlines() if x != link)

        sheets = SimpleNamespace(all_products=Mock(return_value=[product]), current=Mock(return_value=product),
                                 remove_publication_link=Mock(side_effect=remove))
        publisher = ChannelPublisher(sheets, PublicationStore(Path(self.temp) / "publications.db"), ADMIN_ID)
        self.dp["channel_publisher"] = publisher
        self.routers = (*self.routers, publications.router)
        self.dp.include_router(publications.router)
        await self.press("pl:open:125", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.buttons()[0].url, "https://t.me/c/123/10")
        removal = self.buttons()[1].callback_data
        await self.press(removal, user=ADMIN_ID, message=self.messages[-1])
        sheets.remove_publication_link.assert_called_once_with("125", "https://t.me/c/123/10")
        self.assertIs(conversation.get_session(ADMIN_ID), search)
        self.assertEqual(self.mode(), "admin")
        sheets.remove_publication_link.reset_mock()
        await self.editor.begin(ADMIN_ID, ADMIN_ID, "125")
        await self.press(removal, user=ADMIN_ID, message=self.messages[-1])
        sheets.remove_publication_link.assert_not_called()

    send = admin_tests.AdminModeRoutingTests.send
    press = admin_tests.AdminModeRoutingTests.press
    transport = admin_tests.AdminModeRoutingTests.transport
    buttons = admin_tests.AdminModeRoutingTests.buttons
    mode = admin_tests.AdminModeRoutingTests.mode
    reply_keyboard = admin_tests.AdminModeRoutingTests.reply_keyboard
    prompt_data = admin_tests.AdminModeRoutingTests.prompt_data
    asyncTearDown = admin_tests.AdminModeRoutingTests.asyncTearDown

    async def asyncSetUp(self):
        await admin_tests.product_features.ProductFeaturesRoutingTests.asyncSetUp(self)
        self.drafts = CRMDrafts(Path(self.temp) / "order_drafts.db")
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator,
                                    product_editor=self.editor, media_addition=self.media)
        self.dp["admin_workflows"] = self.admin
        self.bot.session.middleware(AdminSearchPresentation())
        self.guard = AdminWorkflowMiddleware(self.admin)
        self.dp.message.outer_middleware(self.guard)
        self.dp.callback_query.outer_middleware(self.guard)
        self.stack.enter_context(patch("handlers.dialog.log_search"))
        self.stack.enter_context(patch("services.search.log_search"))
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        self.routers = (search_return.router, search_explanation.router, search_refinement.router,
                        admin_mode.router, photo_search.router, *self.routers)
        self.dp.include_routers(*self.routers)

    async def open_search(self):
        await self.send(ADMIN, user=ADMIN_ID)
        await self.send(ITEM_MENU_SEARCH, user=ADMIN_ID)

    def assert_admin_search_menu(self):
        labels = sum(self.reply_keyboard(), [])
        self.assertIn(ADMIN, labels)
        self.assertNotIn(FAVORITES, labels)
        self.assertNotIn("🏠 Главное меню", labels)
        self.assertEqual(self.mode(), "admin")

    async def test_search_by_model_and_id_preserves_admin_mode_and_actions(self):
        await self.open_search()
        self.assert_admin_search_menu()
        for query, identifier in (("Милан", "125"), ("MIC00002", "MIC00002")):
            with self.subTest(query=query):
                await self.send("🔄 Новый поиск", user=ADMIN_ID)
                await self.send(query, user=ADMIN_ID)
                self.assertEqual(conversation.get_search_results(ADMIN_ID)[0]["ID"], identifier)
                buttons = self.buttons()
                callbacks = [b.callback_data or "" for b in buttons]
                self.assertIn(f"adm:edit:{identifier}", callbacks)
                self.assertIn(f"adm:price:{identifier}", callbacks)
                self.assertIn("am:home", callbacks)
                self.assertFalse(any(c.startswith("fav:") for c in callbacks))
                self.assert_admin_search_menu()

    async def test_cards_navigation_refinement_new_search_and_return_to_admin(self):
        await self.open_search()
        await self.send("125 MIC00002", user=ADMIN_ID)
        self.assertEqual(len(conversation.get_search_results(ADMIN_ID)), 2)
        await self.press("product:next:0", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_search_index(ADMIN_ID), 1)
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        self.assertTrue(any((b.callback_data or "").startswith("rf:") for b in self.buttons()))
        self.assertIn("am:home", [b.callback_data for b in self.buttons()])
        show = next(b.callback_data for b in self.buttons() if b.text == "📋 Показать варианты")
        await self.press(show, user=ADMIN_ID, message=self.messages[-1])
        self.assertIn("adm:price:125", [b.callback_data for b in self.buttons()])
        await self.press("product:new_search", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"], {})
        self.assert_admin_search_menu()
        await self.send(ADMIN, user=ADMIN_ID)
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)
        self.assertIsNone(conversation.get_session(ADMIN_ID))
        self.assertIsNone(self.drafts.input(ADMIN_ID, ADMIN_ID))

    async def test_old_product_menu_callback_returns_to_admin(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        await self.press("product:menu", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)
        self.assertEqual(self.mode(), "admin")
        self.assertNotIn(FAVORITES, sum(self.reply_keyboard(), []))

    async def test_dimension_refinement_preserves_admin_search_mode(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        choice = next(b.callback_data for b in self.buttons() if b.text.startswith("📐 Размеры"))
        await self.press(choice, user=ADMIN_ID, message=self.messages[-1])
        await self.send("длина до 3,5 м", user=ADMIN_ID)
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["max_length_cm"], 350)
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["name"], "милан")
        self.assert_admin_search_menu()

    async def test_price_sort_in_admin_search_preserves_mode_and_catalog_filters(self):
        await self.open_search()
        await self.send("125 MIC00002", user=ADMIN_ID)
        await self.send(REFINE_SEARCH, user=ADMIN_ID)
        order = next(b.callback_data for b in self.buttons() if b.text == "📈 Сначала дороже")
        await self.press(order, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual([p["ID"] for p in conversation.get_search_results(ADMIN_ID)], ["MIC00002", "125"])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["ids"], ["125", "MIC00002"])
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["sort"], "price_desc")
        self.assert_admin_search_menu()

    async def test_photo_search_uses_existing_service_and_admin_card(self):
        await self.open_search()
        service = AsyncMock()
        service.search.return_value = self.products.iloc[:1].to_dict("records")
        self.dp["photo_search"] = service

        async def download(file_id, destination, **kwargs):
            destination.write(b"photo bytes for fake service")

        self.bot.download = AsyncMock(side_effect=download)
        await self.send(user=ADMIN_ID, photo=[{"file_id": "picture", "file_unique_id": "unique",
                                              "width": 100, "height": 100}])
        service.search.assert_awaited_once_with(b"photo bytes for fake service")
        self.assertIn("adm:edit:125", [b.callback_data for b in self.buttons()])
        self.assert_admin_search_menu()

    async def test_search_does_not_change_persistent_or_legacy_drafts(self):
        await self.send(ADMIN, user=ADMIN_ID)
        for kind in ("create_customer", "create_order"):
            with self.subTest(kind=kind):
                draft = self.drafts.create(ADMIN_ID, ADMIN_ID, kind, {"text": "Сохранить"})
                await self.send(ITEM_MENU_SEARCH, user=ADMIN_ID)
                await self.press("product:new_search", user=ADMIN_ID)
                self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
                self.assertTrue(self.prompt_data("continue"))
                self.assertTrue(self.prompt_data("cancel"))
                self.assertIsNone(conversation.get_session(ADMIN_ID))
                self.drafts.cancel(ADMIN_ID, ADMIN_ID, draft["token"], draft["revision"])
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        await self.send(ITEM_MENU_SEARCH, user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_admin_section_stops_search_from_intercepting_messages(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        await self.send(CUSTOMERS, user=ADMIN_ID)
        self.assertIsNone(self.drafts.input(ADMIN_ID, ADMIN_ID))
        self.assertIsNone(conversation.get_session(ADMIN_ID))
        await self.send("Анна", user=ADMIN_ID)
        self.assertIsNone(conversation.get_session(ADMIN_ID))
        self.assertIn("Выберите действие", self.messages[-1].text)

    async def test_search_input_survives_restart_without_turning_into_customer_input(self):
        await self.open_search()
        self.drafts = CRMDrafts(self.drafts.path)
        self.admin.store = self.drafts
        conversation.clear_session(ADMIN_ID)
        await self.send("MIC00002", user=ADMIN_ID)
        self.assertEqual(conversation.get_search_results(ADMIN_ID)[0]["ID"], "MIC00002")
        self.assert_admin_search_menu()

    async def test_revoked_admin_cannot_use_existing_search(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        session = conversation.get_session(ADMIN_ID)
        with patch("config.ADMIN_IDS", []):
            await self.send("MIC00002", user=ADMIN_ID)
            await self.press("product:next:0", user=ADMIN_ID, message=self.messages[-1])
        self.assertIs(conversation.get_session(ADMIN_ID), session)
        self.assertEqual(session["search_results"][0]["ID"], "125")

    async def test_client_search_keeps_client_keyboard(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("Милан")
        self.assertIn(FAVORITES, sum(self.reply_keyboard(), []))
        self.assertIn("fav:add:125", [b.callback_data for b in self.buttons()])
        self.assertEqual(self.mode(1), "client")

    async def test_search_context_does_not_modify_other_users_or_later_messages(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        await self.send(ITEM_MENU_SEARCH)
        self.assertIn(FAVORITES, sum(self.reply_keyboard(), []))
        await self.send(ADMIN, user=ADMIN_ID)
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)
        self.assertIn(ITEM_MENU_SEARCH, sum(self.reply_keyboard(), []))

    async def test_price_edit_return_restores_index_filters_and_latest_product_after_restart(self):
        from test_edit_product import sheets
        self.editor.sheets = sheets()
        await self.open_search()
        await self.send("MIC00002 125", user=ADMIN_ID)
        await self.press("product:next:0", user=ADMIN_ID, message=self.messages[-1])
        session = conversation.get_session(ADMIN_ID)
        session["query"]["max_price"] = 100000
        query = dict(session["query"])
        await self.press("adm:price:125", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.editor.store.get(ADMIN_ID)["search_return"]["index"], 1)
        await self.send("30к", user=ADMIN_ID)
        back = self.buttons()[0].callback_data
        self.assertTrue(back.startswith("sr:"))
        self.products.loc[0, "Цена"] = 30000
        self.editor.store = ProductEditDrafts(self.editor.store.path)
        conversation.clear_session(ADMIN_ID)
        await self.press(back, user=ADMIN_ID, message=self.messages[-1])
        restored = conversation.get_session(ADMIN_ID)
        self.assertEqual(restored["query"], query)
        self.assertEqual(conversation.get_search_index(ADMIN_ID), 1)
        self.assertEqual([p["ID"] for p in restored["search_results"]], ["MIC00002", "125"])
        self.assertIn("30 000", self.messages[-1].text)
        self.assert_admin_search_menu()

    async def test_cancel_edit_and_media_offer_return_to_same_search(self):
        for action in ("edit", "media", "main"):
            with self.subTest(action=action):
                await self.open_search()
                await self.send("Милан", user=ADMIN_ID)
                await self.press(f"adm:{action}:125", user=ADMIN_ID, message=self.messages[-1])
                await self.send("/cancel", user=ADMIN_ID)
                back = self.buttons()[0].callback_data
                self.assertTrue(back.startswith("sr:"))
                await self.press(back, user=ADMIN_ID, message=self.messages[-1])
                self.assertEqual(conversation.get_session(ADMIN_ID)["query"]["name"], "милан")
                self.assertIn("Милан", self.messages[-1].text)
                self.assert_admin_search_menu()

    async def test_return_from_client_search_restores_client_mode(self):
        await self.send(ITEM_MENU_SEARCH, user=ADMIN_ID)
        await self.send("Милан", user=ADMIN_ID)
        await self.press("adm:edit:125", user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.editor.store.get(ADMIN_ID)["search_return"]["mode"], "client")
        await self.send("/cancel", user=ADMIN_ID)
        await self.press(self.buttons()[0].callback_data, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(self.mode(), "client")
        self.assertIn(FAVORITES, sum(self.reply_keyboard(), []))
        self.assertIn("Милан", self.messages[-1].text)

    async def test_return_cannot_replace_active_order_or_be_used_by_other_owner(self):
        await self.open_search()
        await self.send("Милан", user=ADMIN_ID)
        await self.press("adm:edit:125", user=ADMIN_ID, message=self.messages[-1])
        await self.send("/cancel", user=ADMIN_ID)
        back, message = self.buttons()[0].callback_data, self.messages[-1]
        await self.press(back, user=1)
        self.assertIsNone(conversation.get_session(1))
        draft = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_order", {"items": ["125"]})
        await self.press(back, user=ADMIN_ID, message=message)
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
        self.assertIn("незавершённая", self.messages[-1].text)

    async def test_return_handles_removed_product_without_losing_original_context(self):
        await self.open_search()
        await self.send("125 MIC00002", user=ADMIN_ID)
        await self.press("adm:edit:125", user=ADMIN_ID, message=self.messages[-1])
        await self.send("/cancel", user=ADMIN_ID)
        self.products.loc[0, "Показывать"] = "Нет"
        await self.press(self.buttons()[0].callback_data, user=ADMIN_ID, message=self.messages[-1])
        self.assertEqual(conversation.get_session(ADMIN_ID)["search_results"][0]["ID"], "MIC00002")
        self.assertEqual(conversation.get_search_index(ADMIN_ID), 0)

    async def test_empty_search_explains_budget_and_relaxes_only_after_click(self):
        self.products.loc[0, "Цвет"] = "серый"
        await self.open_search()
        await self.send("Милан серый до 10000", user=ADMIN_ID)
        session = conversation.get_session(ADMIN_ID)
        self.assertEqual(session["query"]["max_price"], 10000)
        self.assertEqual(session["search_results"], [])
        self.assertIn("есть в каталоге", self.messages[-1].text)
        back = next(b.callback_data for b in self.buttons() if "бюджета" in b.text)
        await self.press(back, user=ADMIN_ID, message=self.messages[-1])
        self.assertNotIn("max_price", session["query"])
        self.assertEqual(session["query"]["color"], "серый")
        self.assertEqual(session["query"]["name"], "милан")
        self.assertEqual(session["search_results"][0]["ID"], "125")
        self.assert_admin_search_menu()

    async def test_empty_search_stale_button_does_not_change_new_query(self):
        await self.open_search()
        await self.send("Милан до 10000", user=ADMIN_ID)
        back, message = self.buttons()[0].callback_data, self.messages[-1]
        await self.send("🔄 Новый поиск", user=ADMIN_ID)
        await self.send("MIC00002", user=ADMIN_ID)
        query = dict(conversation.get_session(ADMIN_ID)["query"])
        await self.press(back, user=ADMIN_ID, message=message)
        self.assertEqual(conversation.get_session(ADMIN_ID)["query"], query)

    async def test_empty_search_buttons_work_for_client_without_admin_ui(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("Милан до 10000")
        self.assertTrue(self.buttons()[0].callback_data.startswith("nx:"))
        await self.press(self.buttons()[0].callback_data, message=self.messages[-1])
        self.assertEqual(conversation.get_session(1)["search_results"][0]["ID"], "125")
        self.assertIn(FAVORITES, sum(self.reply_keyboard(), []))

    async def test_unavailable_sections_remain_visible_and_explain_status(self):
        await self.send(ADMIN, user=ADMIN_ID)
        labels = sum(self.reply_keyboard(), [])
        for label in UNAVAILABLE.values():
            self.assertIn(label, labels)
            await self.send(label, user=ADMIN_ID)
            self.assertIn("пока недоступен", self.messages[-1].text)
            self.assertEqual(self.mode(), "admin")

    async def test_empty_search_does_not_overwrite_new_search_during_callback_acknowledgement(self):
        await self.send(ITEM_MENU_SEARCH)
        await self.send("Милан до 10000")
        back, message = self.buttons()[0].callback_data, self.messages[-1]
        original = self.bot.session.make_request.side_effect
        changed = False

        async def transport(bot, method, **kwargs):
            nonlocal changed
            if method.__api_method__ == "answerCallbackQuery" and not changed:
                changed = True
                await self.send("🔄 Новый поиск")
                await self.send("MIC00002")
            return await original(bot, method, **kwargs)

        self.bot.session.make_request.side_effect = transport
        await self.press(back, message=message)
        self.assertEqual(conversation.get_session(1)["query"]["ids"], ["MIC00002"])
        self.assertEqual(conversation.get_session(1)["search_results"][0]["ID"], "MIC00002")
