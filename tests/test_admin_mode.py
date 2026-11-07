"""Админка и workflow guard: настоящий Dispatcher, дисковые черновики, без сети."""
import asyncio
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram.types import Message, ReplyKeyboardMarkup, Update, User

from config import ADMIN_ID
from handlers import admin_mode, catalog_check, diagnostics
from handlers.admin_middleware import AdminWorkflowMiddleware
from handlers.admin_search import AdminSearchPresentation
from keyboards.admin_menu import ADMIN_TITLE, EXIT_ADMIN, CUSTOMERS, DELIVERY, admin_menu
from keyboards.main_menu import ADMIN, FAVORITES, CHECK_CATALOG, DIAGNOSTICS, main_menu_for
from services.admin_workflows import AdminWorkflows
from services.crm.drafts import CRMDrafts, DraftError, WorkflowBusy
from services.catalog_check import CatalogCheck
import test_product_features as product_features


class PersistentDraftTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "order_drafts.db"
        self.now = 10000.0
        self.store = CRMDrafts(self.path, clock=lambda: self.now)

    def test_draft_payload_stage_revision_and_identity_survive_restart(self):
        draft = self.store.create(100, 100, "create_order", {"name": "Клиент", "date": date(2026, 10, 28)})
        changed = self.store.save(100, 100, draft["token"], 0, {"items": ["MIC1"]}, stage="items")
        self.assertEqual(changed["revision"], 1)
        restarted = CRMDrafts(self.path)
        self.assertEqual(restarted.active(100, 100), changed)
        self.assertEqual(changed["created_at"], 10000.0)

    def test_owner_isolation_and_private_chat_identity(self):
        draft = self.store.create(100, 100, "create_customer")
        self.assertIsNone(self.store.active(200, 200))
        for args in ((200, 200, draft["token"]), (100, 200, draft["token"])):
            with self.subTest(args=args), self.assertRaises(DraftError):
                self.store.get(*args)
        with self.assertRaises(DraftError):
            self.store.create(100, -100, "create_customer")

    def test_one_active_workflow_per_owner_and_archived_draft_retained(self):
        draft = self.store.create(100, 100, "create_customer")
        with self.assertRaises(DraftError):
            self.store.create(100, 100, "create_order")
        self.store.cancel(100, 100, draft["token"], 0)
        new = self.store.create(100, 100, "create_order")
        self.assertNotEqual(new["token"], draft["token"])
        self.assertEqual(self.store.get(100, 100, draft["token"])["stage"], "cancelled")

    def test_stale_revision_and_terminal_draft_cannot_be_changed(self):
        draft = self.store.create(100, 100, "create_customer")
        self.store.save(100, 100, draft["token"], 0, {"name": "Имя"}, stage="review")
        with self.assertRaises(DraftError):
            self.store.save(100, 100, draft["token"], 0, {}, stage="editing")
        self.store.cancel(100, 100, draft["token"], 1)
        with self.assertRaises(DraftError):
            self.store.save(100, 100, draft["token"], 2, {}, stage="editing")

    def test_saving_draft_cannot_be_silently_cancelled(self):
        draft = self.store.create(100, 100, "add_payment", stage="saving")
        with self.assertRaises(DraftError):
            self.store.cancel(100, 100, draft["token"], 0)
        self.assertEqual(self.store.active(100, 100)["stage"], "saving")

    def test_mode_and_prompt_survive_restart_but_prompt_is_owner_bound(self):
        self.store.set_mode(100, 100, "admin")
        token = self.store.prompt(100, 100, "exit", {"token": "draft"})
        restarted = CRMDrafts(self.path, clock=lambda: self.now)
        self.assertEqual(restarted.session(100, 100)["mode"], "admin")
        self.assertEqual(restarted.get_prompt(100, 100, token)["purpose"], "exit")
        with self.assertRaises(DraftError):
            restarted.get_prompt(200, 200, token)
        restarted.consume_prompt(100, 100, token)
        with self.assertRaises(DraftError):
            restarted.get_prompt(100, 100, token)

    def test_prompt_expires_and_old_session_confirmation_cannot_be_reused(self):
        self.store.set_mode(100, 100, "admin")
        token = self.store.prompt(100, 100, "guard", {})
        self.now += 901
        with self.assertRaises(DraftError):
            self.store.get_prompt(100, 100, token)
        token = self.store.prompt(100, 100, "exit", {})
        self.store.set_mode(100, 100, "client")
        self.store.set_mode(100, 100, "admin")
        with self.assertRaises(DraftError):
            self.store.get_prompt(100, 100, token)

    def test_os_owner_lock_blocks_another_store_and_releases(self):
        other = CRMDrafts(self.path)
        with self.store.owner_lock(100):
            with self.assertRaises(WorkflowBusy), other.owner_lock(100):
                self.fail("Owner lock was not exclusive")
            with other.owner_lock(200):
                pass
        with other.owner_lock(100):
            pass

    def test_corrupt_draft_chat_binding_is_not_silently_ignored(self):
        self.store.create(100, 100, "create_order")
        with self.store.connect() as db:
            db.execute("UPDATE crm_drafts SET chat_id=200 WHERE owner=100")
        with self.assertRaises(DraftError):
            self.store.active(100, 100)


class AdminModeRoutingTests(product_features.ProductFeaturesRoutingTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.drafts = CRMDrafts(Path(self.temp) / "order_drafts.db")
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator,
                                    product_editor=self.editor, media_addition=self.media)
        self.dp["admin_workflows"] = self.admin
        self.bot.session.middleware(AdminSearchPresentation())
        self.dp["catalog_check"] = CatalogCheck(self.sheets)
        self.guard = AdminWorkflowMiddleware(self.admin)
        self.dp.message.outer_middleware(self.guard)
        self.dp.callback_query.outer_middleware(self.guard)
        for router in self.routers:
            router._parent_router = None
        self.dp.sub_routers.clear()
        self.routers = (admin_mode.router, catalog_check.router, diagnostics.router, *self.routers)
        self.dp.include_routers(*self.routers)

    def mode(self, owner=ADMIN_ID):
        return self.drafts.session(owner, owner)["mode"]

    def reply_keyboard(self):
        for call in reversed(self.calls):
            markup = getattr(call, "reply_markup", None)
            if isinstance(markup, ReplyKeyboardMarkup):
                return [[b.text for b in row] for row in markup.keyboard]
        return []

    def prompt_data(self, action):
        for message in reversed(self.messages):
            if message.reply_markup:
                for row in message.reply_markup.inline_keyboard:
                    for button in row:
                        data = button.callback_data or ""
                        if data.startswith("ap:") and data.endswith(":" + action):
                            return data
        self.fail("Prompt button not found: " + action)

    async def test_single_admin_entry_in_client_menu_and_separate_admin_keyboard(self):
        await self.send("/start", user=ADMIN_ID)
        labels = sum(self.reply_keyboard(), [])
        self.assertIn(ADMIN, labels)
        self.assertNotIn(CHECK_CATALOG, labels)
        self.assertNotIn(DIAGNOSTICS, labels)
        await self.send(ADMIN, user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.messages[-1].text, ADMIN_TITLE)
        labels = sum(self.reply_keyboard(), [])
        self.assertIn(CUSTOMERS, labels)
        self.assertIn(CHECK_CATALOG, labels)
        self.assertNotIn(FAVORITES, labels)
        self.assertIn("🔎 Поиск мебели", labels)

    async def test_non_admin_groups_and_foreign_private_chat_denied(self):
        await self.send(ADMIN)
        self.assertEqual(self.mode(1), "client")
        await self.send(ADMIN, user=ADMIN_ID, chat_type="group")
        self.assertEqual(self.mode(), "client")
        await self.press("am:home", user=ADMIN_ID, chat_id=ADMIN_ID + 10)
        self.assertEqual(self.mode(), "client")
        await self.press("am:home")
        self.assertEqual(self.mode(1), "client")

    async def test_exit_without_draft_restores_all_client_buttons(self):
        await self.send(ADMIN, user=ADMIN_ID)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        self.assertEqual(self.mode(), "client")
        self.assertEqual(self.reply_keyboard(), [[b.text for b in row] for row in main_menu_for(ADMIN_ID).keyboard])

    async def test_exit_keeps_draft_until_explicit_cancel_then_restores_menu(self):
        await self.send("/add_product", user=ADMIN_ID)
        await self.send("Новое описание", user=ADMIN_ID)
        token = self.creator.store.get(ADMIN_ID)["token"]
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "collecting")
        data = self.prompt_data("cancel")
        await self.press(data, user=ADMIN_ID)
        self.assertEqual(self.mode(), "client")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "cancelled")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["token"], token)
        await self.press(data, user=ADMIN_ID)
        self.assertEqual(self.mode(), "client")
        self.assertEqual(self.sheets.writes, [])

    async def test_continue_exit_prompt_resumes_in_admin_without_changing_draft(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        await self.send("Цена: 47000", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.press(self.prompt_data("continue"), user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertIn("47000", self.messages[-1].text)

    async def test_old_exit_prompt_cannot_cancel_changed_or_new_workflow(self):
        await self.send("/add_product", user=ADMIN_ID)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        data = self.prompt_data("cancel")
        await self.send("Дополнительное описание", user=ADMIN_ID)
        draft = self.creator.store.get(ADMIN_ID)
        await self.press(data, user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)
        self.assertEqual(self.mode(), "admin")

    async def test_conflict_between_legacy_commands_does_not_start_second_draft(self):
        await self.send("/edit_product 125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        await self.send("/add_product", user=ADMIN_ID)
        self.assertIsNone(self.creator.store.get(ADMIN_ID))
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        await self.press(self.prompt_data("cancel"), user=ADMIN_ID)
        await self.send("/add_product", user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "collecting")
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "cancelled")

    async def test_active_legacy_blocks_catalog_callback_to_other_workflow(self):
        await self.send("/add_product", user=ADMIN_ID)
        token = self.creator.store.get(ADMIN_ID)["token"]
        await self.press("adm:edit:125", user=ADMIN_ID)
        self.assertIsNone(self.editor.store.get(ADMIN_ID))
        self.assertEqual(self.creator.store.get(ADMIN_ID)["token"], token)
        self.assertTrue(self.prompt_data("continue"))

    async def test_client_buttons_and_old_callbacks_cannot_replace_admin_menu(self):
        await self.send(ADMIN, user=ADMIN_ID)
        await self.send(FAVORITES, user=ADMIN_ID)
        await self.press("fav:add:125", user=ADMIN_ID)
        await self.press("product:menu", user=ADMIN_ID)
        await self.press("sh:list", user=ADMIN_ID)
        self.assertEqual(self.store.identifiers(ADMIN_ID), [])
        self.assertNotIn(FAVORITES, sum(self.reply_keyboard(), []))
        self.assertEqual(self.mode(), "admin")

    async def test_start_and_main_menu_stay_in_admin_and_preserve_draft(self):
        await self.send("/add_product", user=ADMIN_ID)
        token = self.creator.store.get(ADMIN_ID)["token"]
        for text in ("/start", "🏠 Главное меню", "/start set_fake"):
            await self.send(text, user=ADMIN_ID)
            self.assertEqual(self.mode(), "admin")
            self.assertEqual(self.creator.store.get(ADMIN_ID)["token"], token)

    async def test_revoked_admin_cannot_continue_callback_or_message_workflow(self):
        await self.send("/add_product", user=ADMIN_ID)
        draft = self.creator.store.get(ADMIN_ID)
        data = f"add:{draft['token']}:{draft['revision']}:cancel"
        with patch("config.ADMIN_IDS", []):
            await self.send("Конфиденциальные данные клиента", user=ADMIN_ID)
            await self.press(data, user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)
        self.assertEqual(self.sheets.writes, [])

    async def test_crm_draft_and_mode_survive_restart_and_block_legacy_workflow(self):
        await self.send(ADMIN, user=ADMIN_ID)
        draft = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_order", {"items": ["125"]})
        self.drafts = CRMDrafts(self.drafts.path)
        self.admin = AdminWorkflows(self.drafts, product_creator=self.creator, product_editor=self.editor, media_addition=self.media)
        self.guard.service = self.admin
        self.dp["admin_workflows"] = self.admin
        await self.send("/add_product", user=ADMIN_ID)
        self.assertIsNone(self.creator.store.get(ADMIN_ID))
        self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        await self.press(self.prompt_data("cancel"), user=ADMIN_ID)
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))
        self.assertEqual(self.mode(), "client")

    async def test_quick_prices_respect_crm_workflow_guard(self):
        await self.send(ADMIN, user=ADMIN_ID)
        draft = self.drafts.create(ADMIN_ID, ADMIN_ID, "create_order", {"items": ["125"]})
        for action in ("price", "wholesale"):
            await self.press(f"adm:{action}:125", user=ADMIN_ID)
            self.assertIsNone(self.editor.store.get(ADMIN_ID))
            self.assertEqual(self.drafts.active(ADMIN_ID, ADMIN_ID), draft)
            self.assertIn("незаверш", self.messages[-1].text)

    async def test_revoked_admin_cannot_enter_or_submit_quick_price(self):
        from test_edit_product import sheets
        self.editor.sheets = sheets()
        await self.press("adm:price:125", user=ADMIN_ID)
        draft = self.editor.store.get(ADMIN_ID)
        with patch("config.ADMIN_IDS", []):
            await self.send("30к", user=ADMIN_ID)
            await self.press("adm:wholesale:125", user=ADMIN_ID)
        self.assertEqual(self.editor.store.get(ADMIN_ID), draft)
        self.assertEqual(self.editor.sheets.writes, [])

    async def test_two_admins_keep_separate_drafts_and_cannot_use_foreign_prompt(self):
        other = ADMIN_ID + 1
        with patch("config.ADMIN_IDS", [ADMIN_ID, other]):
            await self.send("/add_product", user=ADMIN_ID)
            await self.send(EXIT_ADMIN, user=ADMIN_ID)
            foreign = self.prompt_data("cancel")
            await self.send("/add_product", user=other)
            await self.press(foreign, user=other)
            self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "collecting")
            self.assertEqual(self.creator.store.get(other)["stage"], "collecting")

    async def test_uncertain_saving_cannot_be_cancelled_and_exited(self):
        await self.send("/add_product", user=ADMIN_ID)
        await self.send(EXIT_ADMIN, user=ADMIN_ID)
        with patch.object(self.creator, "cancel", new=AsyncMock(side_effect=ValueError("Результат записи ещё не подтверждён"))):
            await self.press(self.prompt_data("cancel"), user=ADMIN_ID)
        self.assertEqual(self.mode(), "admin")
        self.assertEqual(self.creator.store.get(ADMIN_ID)["stage"], "collecting")
        self.assertIn("не подтверждён", self.messages[-1].text)

    async def test_multiple_existing_legacy_drafts_are_preserved_and_not_fed_messages(self):
        await self.send("/add_product", user=ADMIN_ID)
        draft = self.creator.store.get(ADMIN_ID)
        self.editor.store.create(ADMIN_ID, ADMIN_ID, "125", self.editor.catalog, {"Название": "Товар"})
        await self.send("Текст не должен попасть в случайный сценарий", user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)
        self.assertEqual(self.editor.store.get(ADMIN_ID)["changes"], {})
        self.assertIn("несколько", self.messages[-1].text)

    async def test_concurrent_entries_only_start_one_workflow(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.editor.begin
        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)
        with patch.object(self.editor, "begin", new=delayed):
            task = asyncio.create_task(self.send("/edit_product 125", user=ADMIN_ID))
            await entered.wait()
            try:
                await self.send("/add_product", user=ADMIN_ID)
                self.assertIsNone(self.creator.store.get(ADMIN_ID))
            finally:
                release.set()
                await task
        self.assertEqual(self.editor.store.get(ADMIN_ID)["stage"], "editing")

    async def test_client_delivery_still_works_outside_admin_mode(self):
        for owner in (1, ADMIN_ID):
            await self.send(DELIVERY, user=owner)
            self.assertIn("Доставка осуществляется", self.messages[-1].text)
            self.assertEqual(self.mode(owner), "client")

    async def test_readonly_diagnostics_and_catalog_keep_active_draft(self):
        await self.send("/add_product", user=ADMIN_ID)
        draft = self.creator.store.get(ADMIN_ID)
        await self.send(DIAGNOSTICS, user=ADMIN_ID)
        await self.send(CHECK_CATALOG, user=ADMIN_ID)
        self.assertEqual(self.creator.store.get(ADMIN_ID), draft)
        self.assertEqual(self.mode(), "admin")
        self.assertNotIn(FAVORITES, sum(self.reply_keyboard(), []))

    async def test_crm_begin_service_checks_legacy_workflow_before_creating_draft(self):
        with self.assertRaises(DraftError):
            self.admin.begin(ADMIN_ID, ADMIN_ID, "create_order")
        await self.send("/add_product", user=ADMIN_ID)
        with self.assertRaises(DraftError):
            self.admin.begin(ADMIN_ID, ADMIN_ID, "create_order")
        self.assertIsNone(self.drafts.active(ADMIN_ID, ADMIN_ID))

    async def test_concurrent_album_messages_are_queued_without_losing_photos(self):
        await self.send("/add_product", user=ADMIN_ID)
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.bot.session.make_request.side_effect
        first_receipt = True
        async def delayed_transport(bot, method, **kwargs):
            nonlocal first_receipt
            if first_receipt and getattr(method, "text", "").startswith("Принято."):
                first_receipt = False
                entered.set()
                await release.wait()
            return await original(bot, method, **kwargs)
        self.bot.session.make_request.side_effect = delayed_transport
        task = asyncio.create_task(self.send(user=ADMIN_ID, media_group_id="album", photo=[{
            "file_id": "photo-1", "file_unique_id": "unique-1", "width": 20, "height": 20}]))
        await entered.wait()
        other = asyncio.create_task(self.send(user=ADMIN_ID, media_group_id="album", photo=[{
            "file_id": "photo-2", "file_unique_id": "unique-2", "width": 20, "height": 20}]))
        try:
            await asyncio.sleep(0)
        finally:
            release.set()
            await asyncio.gather(task, other)
        self.assertEqual(len(self.creator.store.get(ADMIN_ID)["media"]), 2)


if __name__ == "__main__":
    unittest.main()
