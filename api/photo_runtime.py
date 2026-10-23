"""One photo service per HTTP process, with an isolated copy of the bot's index."""
import asyncio
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
from uuid import uuid4

from api.errors import ApiError
from services import catalog as source
from services.photo_index import PhotoIndex
from services.photo_search import PhotoSearch

logger = logging.getLogger(__name__)


def seed_index(destination, seed):
    destination, seed = Path(destination).resolve(), Path(seed).resolve()
    if destination == seed:
        raise ValueError("HTTP photo index must be separate from Telegram")
    if destination.exists() or not seed.is_file():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + f".{uuid4().hex}.tmp")
    try:
        # backup() provides a consistent snapshot even while Telegram updates SQLite.
        with closing(sqlite3.connect(seed.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(temporary)) as copied:
                original.backup(copied)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


class PhotoRuntime:
    def __init__(self, settings, catalog, *, factory=PhotoSearch.from_config, catalog_source=source):
        self.settings, self.catalog = settings, catalog
        self.factory, self.source = factory, catalog_source
        self.service = None
        self.jobs = set()
        self.closed = False
        self.listening = False

    async def start(self):
        if self.service is not None or self.closed:
            return
        try:
            service = self.factory(self.catalog.frame)
            target = Path(self.settings.photo_index_path).resolve()
            original = Path(service.index.path).resolve()
            if target == original:
                raise ValueError("HTTP photo index must be isolated")
            try:
                await asyncio.to_thread(seed_index, target, original)
            except (sqlite3.Error, OSError) as error:
                logger.warning("Photo index seed skipped: %s", type(error).__name__)
            service.index = PhotoIndex(target, service.index.profile)
            self.service = service
            self.source.add_catalog_listener(service.request_sync)
            self.listening = True
            service.start()
        except Exception as error:
            logger.warning("HTTP photo service unavailable: %s", type(error).__name__)
            await self._close_service()

    async def run(self, operation):
        if self.closed or self.service is None:
            raise ApiError(503, "PHOTO_SEARCH_UNAVAILABLE", "Фотоиск временно недоступен")
        if len(self.jobs) >= self.settings.photo_requests:
            raise ApiError(429, "PHOTO_SEARCH_BUSY", "Очередь фотоиска заполнена. Попробуйте позже")
        job = asyncio.create_task(operation(self.service))
        self.jobs.add(job)
        def finished(done):
            self.jobs.discard(done)
            if not done.cancelled():
                done.exception()
        job.add_done_callback(finished)
        try:
            # Client cancellation/HTTP timeout must not release the admission slot early.
            return await asyncio.wait_for(asyncio.shield(job), self.settings.photo_timeout)
        except TimeoutError:
            raise ApiError(503, "PHOTO_SEARCH_UNAVAILABLE", "Фотоиск не успел завершиться. Попробуйте позже") from None

    async def _close_service(self):
        service, self.service = self.service, None
        if service is not None:
            if self.listening:
                self.source.remove_catalog_listener(service.request_sync)
                self.listening = False
            await service.close()

    async def close(self):
        self.closed = True
        for job in tuple(self.jobs):
            job.cancel()
        if self.jobs:
            await asyncio.gather(*tuple(self.jobs), return_exceptions=True)
        await self._close_service()
