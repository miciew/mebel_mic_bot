import asyncio
import os
import logging
import sqlite3
from contextlib import suppress

from aiogram import Bot, Dispatcher, BaseMiddleware
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import TelegramObject

from config import BOT_TOKEN
from config import (ADMIN_IDS, DOC_SHEETS_URL, GOOGLE_SERVICE_ACCOUNT_FILE,
                    PUBLICATION_DATA_SHEET, PUBLICATION_DB_PATH, PUBLICATION_BATCH_SIZE)
from handlers.publications import router as publications_router
from services.channel_publisher import ChannelPublisher
from services.publication_sheets import PublicationSheets
from services.publication_store import PublicationStore
from handlers.add_product import router as add_product_router
from handlers.add_media import router as add_media_router
from handlers.edit_product import router as edit_product_router
from handlers.product_actions import router as product_actions_router
from handlers.product_similar import router as product_similar_router
from handlers.favorites import router as favorites_router
from handlers.catalog_check import router as catalog_check_router
from services.catalog_check import CatalogCheck
from handlers.diagnostics import router as diagnostics_router, DiagnosticsMiddleware
from services.diagnostics import bot_diagnostics, install_log_capture, remove_log_capture
from services.favorites import configure_favorites
from services.favorite_notifications import FavoriteNotifier
from handlers.favorite_notifications import router as favorite_notifications_router
from handlers.shared_collections import router as shared_collections_router
from handlers.search_refinement import router as search_refinement_router
from services.shared_collections import SharedCollectionStore
from services.product_editing import ProductEditing
from services.product_edit_drafts import ProductEditDrafts
from services.media_addition import MediaAddition
from services.media_drafts import MediaDrafts
from services.product_creation import ProductCreation
from services.product_drafts import ProductDrafts
from services.product_sheets import ProductSheets
from services.crm.journal import OperationJournal
from services.crm.repository import GoogleSheetsCRMRepository
from services.crm.schema import UNAVAILABLE as CRM_UNAVAILABLE
from services.crm.sheets import GoogleSheetsTransport
from services.crm.drafts import CRMDrafts
from services.crm.customers import CustomerService
from services.crm.customer_workflow import CustomerWorkflow
from services.crm.customer_parser import parse_customer
from services.crm.orders import OrderService
from services.crm.order_catalog import OrderCatalog
from services.crm.order_workflow import OrderWorkflow
from handlers.orders import router as orders_router
from handlers.voice import VoiceInputMiddleware, VoiceDispatchGuard
from services.voice_context import VoiceContexts, ScreenObserver
from services.voice_transcription import VoiceTranscriber
from services.waiting import WaitingIndicators, WaitingMiddleware, WaitingRequests
from config import VOICE_MAX_SECONDS, VOICE_QUEUE_SIZE
from handlers.customers import router as customers_router
from services.admin_workflows import AdminWorkflows
from services.telegram_media_cache import configure_media_cache
from config import TELEGRAM_MEDIA_CACHE_PATH
from handlers.admin_mode import router as admin_mode_router
from handlers.admin_middleware import AdminWorkflowMiddleware
from handlers.admin_search import AdminSearchPresentation
from handlers.search_return import router as search_return_router
from handlers.product_gallery import router as product_gallery_router
from handlers.search_explanation import router as search_explanation_router
from handlers.unified_search import router as model_correction_router
from services.dropbox_storage import DropboxStorage
from config import (PRODUCT_DRAFTS_DB_PATH, DROPBOX_APP_KEY, DROPBOX_APP_SECRET,
                    DROPBOX_REFRESH_TOKEN, DROPBOX_ACCESS_TOKEN, FAVORITES_DB_PATH,
                    CRM_SPREADSHEET_ID, CRM_OPERATIONS_DB_PATH, CRM_DRAFTS_DB_PATH)

from handlers.start import router as start_router
from handlers.menu import router as menu_router
from handlers.dialog import router as dialog_router
from handlers.photo_search import router as photo_search_router
from services.photo_search import PhotoSearch

from services.catalog import (catalog_refresh_loop, reload_catalog_async, get_catalog,
                              add_catalog_listener, remove_catalog_listener, restore_catalog_snapshot)
from services.conversation import (
    clear_session,
    create_session,
)

from keyboards.main_menu import main_menu


# ==========================================================
# ГЛОБАЛЬНАЯ ОБРАБОТКА ОШИБОК
# ==========================================================

# class ErrorResetMiddleware(BaseMiddleware):
#
#     async def __call__(
#         self,
#         handler,
#         event: TelegramObject,
#         data: dict
#     ):
#         try:
#             return await handler(event, data)
#
#         except Exception as error:
#
#             print("=" * 60)
#             print("ОШИБКА БОТА")
#             print(type(error).__name__)
#             print(error)
#             print("=" * 60)
#
#             user = getattr(event, "from_user", None)
#
#             if user:
#
#                 clear_session(user.id)
#                 create_session(user.id)
#
#                 message = getattr(event, "message", None)
#
#                 if message:
#
#                     await message.answer(
#                         "⚠️ Произошёл сбой в работе бота.\n\n"
#                         "Поиск был сброшен. Попробуйте ещё раз.",
#                         reply_markup=main_menu
#                     )
#
#                 elif hasattr(event, "message") and event.message:
#
#                     await event.message.answer(
#                         "⚠️ Произошёл сбой в работе бота.\n\n"
#                         "Поиск был сброшен. Попробуйте ещё раз.",
#                         reply_markup=main_menu
#                     )
#
#             return None
#

# ==========================================================
# ЗАПУСК БОТА
# ==========================================================

async def main():

    # Диагностика фотоиска видна в консоли, без включения подробных логов библиотек.
    photo_logger = logging.getLogger("services.photo_index")
    photo_logger.setLevel(logging.INFO)
    photo_logger.propagate = False
    if not photo_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        photo_logger.addHandler(handler)

    logging.basicConfig()
    diagnostic_log_handler = install_log_capture()
    bot = Bot(BOT_TOKEN)

    dp = Dispatcher()
    dp.update.outer_middleware(DiagnosticsMiddleware())
    waiting = WaitingIndicators()
    bot.session.middleware(WaitingRequests(waiting))
    dp.message.outer_middleware(WaitingMiddleware(waiting))
    dp.callback_query.outer_middleware(WaitingMiddleware(waiting))
    crm_repository = None
    try:
        crm_repository = GoogleSheetsCRMRepository(
            GoogleSheetsTransport(CRM_SPREADSHEET_ID, GOOGLE_SERVICE_ACCOUNT_FILE),
            OperationJournal(CRM_OPERATIONS_DB_PATH, CRM_SPREADSHEET_ID),
        )
        # Только чтение: структуру меняет отдельная служебная команда.
        crm_available = await asyncio.to_thread(crm_repository.check)
    except Exception as error:
        crm_available = False
        bot_diagnostics.record_error("CRM", error, level="WARNING")
    dp["crm_repository"] = crm_repository
    if not crm_available:
        print(CRM_UNAVAILABLE)
        if crm_repository is not None:
            bot_diagnostics.record_kind("CRM", crm_repository.health.last_error or "Unavailable", level="WARNING")
    favorites_store = configure_favorites(FAVORITES_DB_PATH)
    dp["shared_collections"] = SharedCollectionStore(favorites_store)
    favorite_notifier = FavoriteNotifier(favorites_store)
    dp["favorite_notifier"] = favorite_notifier
    photo_search = PhotoSearch.from_config(get_catalog)
    dp["photo_search"] = photo_search
    publisher = ChannelPublisher(
        PublicationSheets(DOC_SHEETS_URL, GOOGLE_SERVICE_ACCOUNT_FILE, PUBLICATION_DATA_SHEET),
        PublicationStore(PUBLICATION_DB_PATH), ADMIN_IDS, PUBLICATION_BATCH_SIZE,
    )
    dp["channel_publisher"] = publisher
    creator = ProductCreation(
        ProductSheets(DOC_SHEETS_URL, GOOGLE_SERVICE_ACCOUNT_FILE),
        DropboxStorage(DROPBOX_APP_KEY, DROPBOX_APP_SECRET, DROPBOX_REFRESH_TOKEN, DROPBOX_ACCESS_TOKEN),
        ProductDrafts(PRODUCT_DRAFTS_DB_PATH),
        refresh=reload_catalog_async,
    )
    dp["product_creator"] = creator
    dp["catalog_check"] = CatalogCheck(creator.sheets)
    dp["media_addition"] = MediaAddition(
        creator.sheets, creator.storage, MediaDrafts(PRODUCT_DRAFTS_DB_PATH), lock=creator.lock,
    )
    dp["product_editor"] = ProductEditing(
        creator.sheets, ProductEditDrafts(PRODUCT_DRAFTS_DB_PATH), lock=creator.lock,
        publisher=publisher,
    )
    admin_workflows = AdminWorkflows(
        CRMDrafts(CRM_DRAFTS_DB_PATH), product_creator=creator,
        product_editor=dp["product_editor"], media_addition=dp["media_addition"],
    )
    dp["admin_workflows"] = admin_workflows
    dp["customer_workflow"] = CustomerWorkflow(
        CustomerService(crm_repository), admin_workflows, parser=parse_customer,
    ) if crm_repository else None
    dp["order_workflow"] = OrderWorkflow(
        OrderService(dp["customer_workflow"].customers, OrderCatalog(get_catalog)), admin_workflows,
    ) if crm_repository else None
    admin_guard = AdminWorkflowMiddleware(admin_workflows, publication_store=publisher.store)
    voice_transcriber = VoiceTranscriber.from_config()
    dp["voice_transcriber"] = voice_transcriber
    voice_contexts = VoiceContexts()
    voice_input = VoiceInputMiddleware(voice_contexts, max_seconds=VOICE_MAX_SECONDS, max_pending=VOICE_QUEUE_SIZE)
    bot.session.middleware(AdminSearchPresentation())
    try:
        configure_media_cache(TELEGRAM_MEDIA_CACHE_PATH)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Кеш медиа Telegram недоступен; используется обычная отправка")
    bot.session.middleware(ScreenObserver(voice_contexts))
    dp.message.outer_middleware(voice_input)
    dp.callback_query.outer_middleware(voice_input)
    dp.message.outer_middleware(admin_guard)
    dp.callback_query.outer_middleware(admin_guard)
    dp.message.outer_middleware(VoiceDispatchGuard(voice_contexts))
    dp.callback_query.outer_middleware(VoiceDispatchGuard(voice_contexts))

    # Подключаем глобальный обработчик ошибок
    # dp.update.middleware(ErrorResetMiddleware())

    # Порядок подключения важен
    dp.include_router(customers_router)
    dp.include_router(orders_router)
    dp.include_router(admin_mode_router)
    dp.include_router(product_actions_router)
    dp.include_router(product_similar_router)
    dp.include_router(product_gallery_router)
    dp.include_router(search_return_router)
    dp.include_router(search_explanation_router)
    dp.include_router(model_correction_router)
    dp.include_router(catalog_check_router)
    dp.include_router(diagnostics_router)
    dp.include_router(edit_product_router)
    dp.include_router(add_media_router)
    dp.include_router(add_product_router)
    dp.include_router(publications_router)
    dp.include_router(shared_collections_router)
    dp.include_router(search_refinement_router)
    dp.include_router(favorites_router)
    dp.include_router(favorite_notifications_router)
    dp.include_router(start_router)
    dp.include_router(menu_router)
    dp.include_router(photo_search_router)
    dp.include_router(dialog_router)

    async with bot:
        retry_delay = 5
        while True:
            try:
                # Проверяем и кэшируем данные бота для запуска polling.
                await bot.me()
                await bot.delete_webhook(drop_pending_updates=False)
                break
            except TelegramNetworkError as error:
                bot_diagnostics.record_error("Подключение к Telegram", error)
                print(
                    "Нет соединения с api.telegram.org:443. "
                    "Проверьте интернет, VPN/прокси и брандмауэр. "
                    f"Повтор через {retry_delay} сек."
                )
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 60)

        # Автообновление каталога
        # TODO: Настроить webhook Google Sheets: устанавливаемые триггеры Apps Script
        # для редактирования ячеек и изменения структуры отправляют POST на публичный
        # HTTPS-обработчик в процессе бота; проверять секрет и вызывать reload_catalog_async().
        # После записи через API обновлять каталог напрямую, периодический опрос оставить резервным.
        initial_refresh_task = None
        if restore_catalog_snapshot():
            # С сохранённой копией начинаем принимать сообщения, пока сеть обновляет каталог.
            initial_refresh_task = asyncio.create_task(reload_catalog_async())
        else:
            await reload_catalog_async()
        add_catalog_listener(photo_search.request_sync)
        photo_search.start()
        catalog_task = asyncio.create_task(catalog_refresh_loop(150))
        notifications_task = asyncio.create_task(publisher.retry_notifications(bot))
        favorite_notifications_task = asyncio.create_task(favorite_notifier.run(bot))
        try:
            print("Подключение к Telegram установлено. Запускаем polling.")
            await dp.start_polling(bot, close_bot_session=False)
        finally:
            await voice_transcriber.close()
            await waiting.close()
            if initial_refresh_task is not None:
                initial_refresh_task.cancel()
                with suppress(asyncio.CancelledError):
                    await initial_refresh_task
            favorite_notifications_task.cancel()
            with suppress(asyncio.CancelledError):
                await favorite_notifications_task
            remove_catalog_listener(photo_search.request_sync)
            await photo_search.close()
            notifications_task.cancel()
            with suppress(asyncio.CancelledError):
                await notifications_task
            catalog_task.cancel()
            with suppress(asyncio.CancelledError):
                await catalog_task
            await asyncio.to_thread(publisher.sheets.close)
            await asyncio.to_thread(creator.sheets.close)
            await asyncio.to_thread(creator.storage.close)
            if crm_repository is not None:
                await asyncio.to_thread(crm_repository.close)
            remove_log_capture(diagnostic_log_handler)


# ==========================================================
# ТОЧКА ВХОДА

# ==========================================================

if __name__ == "__main__":
    from services.bot_runtime import run_bot
    raise SystemExit(run_bot(main, BOT_TOKEN))
