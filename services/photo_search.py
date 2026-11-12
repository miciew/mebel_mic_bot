"""Очередь поиска с приоритетом над индексацией и один процесс DINOv2."""
import asyncio
from contextlib import suppress
from dataclasses import replace
from hashlib import sha256
import itertools
import logging
import multiprocessing
import time

import aiohttp

from services.photo_index import PhotoIndex, PhotoRecord, catalog_photos, normalized_vector
from services.photo_worker import MAX_IMAGE_BYTES, PREPROCESS_VERSION, InvalidPhoto, run_worker

logger = logging.getLogger(__name__)


class PhotoSearchUnavailable(RuntimeError):
    pass


class PhotoIndexNotReady(PhotoSearchUnavailable):
    pass


class PhotoSearchBusy(PhotoSearchUnavailable):
    pass


class ProcessEncoder:
    def __init__(self, settings, timeout):
        self.settings, self.timeout = settings, timeout
        self.process = self.connection = None

    @staticmethod
    def _exchange(connection, data):
        connection.send(data)
        return connection.recv()

    def close(self):
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=5)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(timeout=5)
            self.process.close()
            self.process = None
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    async def encode(self, data):
        if self.process is None:
            context = multiprocessing.get_context("spawn")
            connection, child = context.Pipe()
            process = context.Process(target=run_worker, args=(child, self.settings), daemon=True)
            try:
                process.start()
            except Exception as error:
                connection.close()
                logger.error("Не удалось запустить процесс поиска по фото: %s", type(error).__name__)
                raise PhotoSearchUnavailable("Не удалось запустить модель") from None
            finally:
                child.close()
            self.connection, self.process = connection, process
        try:
            status, result = await asyncio.wait_for(
                asyncio.to_thread(self._exchange, self.connection, data), self.timeout
            )
        except (TimeoutError, EOFError, BrokenPipeError, OSError) as error:
            logger.error("Процесс поиска по фото: %s", type(error).__name__)
            await asyncio.to_thread(self.close)
            raise PhotoSearchUnavailable("Модель временно недоступна") from None
        if status == "invalid":
            raise InvalidPhoto(result)
        if status != "ok":
            logger.error("Ошибка модели поиска по фото: %s", result)
            raise PhotoSearchUnavailable("Не удалось обработать фотографию")
        return result


async def download_image(url):
    timeout = aiohttp.ClientTimeout(total=40)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            data = bytearray()
            async for block in response.content.iter_chunked(65536):
                data.extend(block)
                # MP4 без расширения тоже исключаем, не скачивая целое видео.
                if len(data) >= 12 and data[4:8] == b"ftyp":
                    return None
                if len(data) > MAX_IMAGE_BYTES:
                    raise InvalidPhoto("Фото больше 10 МБ")
    return bytes(data)


class PhotoSearch:
    def __init__(self, index, encoder, catalog_provider, *, downloader=download_image,
                 threshold=0.65, queue_size=8, timeout=180, recheck_seconds=86400,
                 max_score_drop=0.05):
        if not -1 <= threshold <= 1:
            raise ValueError("PHOTO_SEARCH_MIN_SIMILARITY должен быть от -1 до 1")
        if not 0 <= max_score_drop <= 2:
            raise ValueError("PHOTO_SEARCH_MAX_SCORE_DROP должен быть от 0 до 2")
        self.index, self.encoder = index, encoder
        self.catalog_provider, self.downloader = catalog_provider, downloader
        self.threshold = threshold
        self.max_score_drop = max_score_drop
        self.queue_size, self.timeout, self.recheck_seconds = queue_size, timeout, recheck_seconds
        self.queue = asyncio.PriorityQueue()
        self.sequence = itertools.count()
        self.changed = asyncio.Event()
        self.force_check = False
        self.tasks = []
        self.active_queries = 0
        self.indexing = False
        self.progress = {"done": 0, "total": 0, "failed": 0}
        self.last_error = None
        self.closed = False

    @classmethod
    def from_config(cls, catalog_provider):
        import config
        settings = (config.PHOTO_SEARCH_MODEL, config.PHOTO_SEARCH_MODEL_REVISION,
                    str(config.PHOTO_SEARCH_MODEL_CACHE), config.PHOTO_SEARCH_CPU_THREADS)
        profile = "|".join((settings[0], settings[1], PREPROCESS_VERSION))
        return cls(
            PhotoIndex(config.PHOTO_SEARCH_DB_PATH, profile),
            ProcessEncoder(settings, config.PHOTO_SEARCH_TIMEOUT), catalog_provider,
            threshold=config.PHOTO_SEARCH_MIN_SIMILARITY,
            max_score_drop=config.PHOTO_SEARCH_MAX_SCORE_DROP,
            queue_size=config.PHOTO_SEARCH_QUEUE_SIZE, timeout=config.PHOTO_SEARCH_TIMEOUT,
            recheck_seconds=config.PHOTO_SEARCH_RECHECK_SECONDS,
        )

    def start(self):
        if not self.tasks:
            self.tasks = [asyncio.create_task(self._work_loop()), asyncio.create_task(self._sync_loop())]
            self.request_sync()

    def request_sync(self, *_args, force=False):
        self.force_check = self.force_check or force
        self.changed.set()

    async def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()
        # Прерывание процесса также разблокирует поток, ожидающий ответ в Pipe.
        await asyncio.to_thread(self.encoder.close)
        for task in self.tasks:
            with suppress(asyncio.CancelledError):
                await task
        while not self.queue.empty():
            _, _, future, _ = self.queue.get_nowait()
            if not future.done():
                future.set_exception(PhotoSearchUnavailable("Поиск остановлен"))

    async def _embed(self, data, priority):
        if self.closed:
            raise PhotoSearchUnavailable("Поиск остановлен")
        future = asyncio.get_running_loop().create_future()
        self.queue.put_nowait((priority, next(self.sequence), future, data))
        try:
            return await asyncio.wait_for(future, timeout=self.timeout)
        except TimeoutError:
            raise PhotoSearchUnavailable("Превышено время ожидания поиска") from None

    async def _work_loop(self):
        while True:
            _, _, future, data = await self.queue.get()
            if future.cancelled():
                continue
            try:
                result = await self.encoder.encode(data)
            except asyncio.CancelledError:
                if not future.done():
                    future.cancel()
                raise
            except Exception as error:
                if not future.done():
                    future.set_exception(error)
            else:
                if not future.done():
                    future.set_result(result)

    async def search(self, data, *, params=None, exclude_ids=()):
        if self.closed or not self.tasks:
            raise PhotoSearchUnavailable("Поиск не запущен")
        if self.active_queries >= self.queue_size:
            raise PhotoSearchBusy("Очередь поиска заполнена")
        self.active_queries += 1
        try:
            status = await asyncio.to_thread(self.index.status)
            if not status["photos"]:
                raise PhotoIndexNotReady("Фотоиндекс ещё не подготовлен")
            query = await self._embed(data, priority=0)
            return await self._search_vector(query, params, exclude_ids)
        finally:
            self.active_queries -= 1

    async def _search_vector(self, query, params, exclude_ids):
        catalog = self.catalog_provider()
        if catalog is None or "ID" not in catalog.columns:
            raise PhotoSearchUnavailable("Каталог временно недоступен")
        if params:
            from services.unified_search import candidate_catalog
            catalog = candidate_catalog(catalog, params)
        if exclude_ids:
            excluded = {str(identifier).strip().casefold() for identifier in exclude_ids}
            catalog = catalog.loc[~catalog["ID"].astype(str).str.strip().str.casefold().isin(excluded)]
        return await asyncio.to_thread(self.index.search, query, catalog, None, self.threshold,
                                      max_score_drop=self.max_score_drop)

    async def search_product(self, product, *, params=None):
        from services.product_similar import main_photo
        from services.formatter import get_product_id
        if self.closed or not self.tasks:
            raise PhotoSearchUnavailable("Поиск не запущен")
        if self.active_queries >= self.queue_size:
            raise PhotoSearchBusy("Очередь поиска заполнена")
        url = main_photo(product)
        if not url:
            raise InvalidPhoto("У товара нет фотографии для сравнения")
        identifier = get_product_id(product)
        records = await asyncio.to_thread(self.index.records)
        record = records.get((identifier.casefold(), url))
        if record is None or record.vector is None:
            data = await self.downloader(url)
            if data is None:
                raise InvalidPhoto("Для сравнения нужна фотография, а не видео")
            return await self.search(data, params=params, exclude_ids=[identifier])
        import numpy as np
        self.active_queries += 1
        try:
            vector = np.frombuffer(record.vector, dtype="<f4")
            return await self._search_vector(vector, params, [identifier])
        finally:
            self.active_queries -= 1

    async def status(self):
        state = await asyncio.to_thread(self.index.status)
        return dict(state, indexing=self.indexing, queued=self.changed.is_set(),
                    progress=self.progress.copy(), error=self.last_error)

    async def sync(self, catalog, force=False):
        if catalog is None or "ID" not in catalog.columns:
            raise PhotoSearchUnavailable("Каталог временно недоступен")
        _, targets = await asyncio.to_thread(catalog_photos, catalog)
        previous = await asyncio.to_thread(self.index.records)
        by_hash = {row.content_hash: row for row in previous.values() if row.vector is not None}
        records = []
        now = time.time()
        self.progress = {"done": 0, "total": len(targets), "failed": 0}
        for identifier, url in sorted(targets):
            old = previous.get((identifier, url))
            if old and not force and now - old.checked_at < self.recheck_seconds:
                records.append(old)
                self.progress["done"] += 1
                continue
            try:
                data = await self.downloader(url)
                if data is None:
                    records.append(PhotoRecord(identifier, url, "video", None, 0, now))
                else:
                    digest = sha256(data).hexdigest()
                    cached = by_hash.get(digest)
                    if cached:
                        record = replace(cached, product_id=identifier, url=url, checked_at=now)
                    else:
                        vector = normalized_vector(await self._embed(data, priority=10))
                        record = PhotoRecord(identifier, url, digest, vector.tobytes(), vector.size, now)
                        by_hash[digest] = record
                    records.append(record)
            except InvalidPhoto:
                self.progress["failed"] += 1
                logger.warning("Индекс фото: неподходящий файл у товара %s", identifier)
            except PhotoSearchUnavailable:
                # При сбое модели не публикуем частично перестроенный индекс.
                raise
            except (aiohttp.ClientError, TimeoutError, OSError) as error:
                self.progress["failed"] += 1
                if old:
                    records.append(old)
                logger.warning("Индекс фото: товар %s, загрузка: %s", identifier, type(error).__name__)
            self.progress["done"] += 1
        await asyncio.to_thread(self.index.replace, records, time.time())
        logger.info("Индекс фото обновлён: файлов %s, ошибок %s", len(records), self.progress["failed"])

    async def _sync_loop(self):
        while True:
            try:
                # Сверяем и содержимое неизменившихся ссылок раз в сутки.
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.changed.wait(), timeout=min(self.recheck_seconds, 3600))
                self.changed.clear()
                force, self.force_check = self.force_check, False
                self.indexing = True
                await self.sync(self.catalog_provider(), force=force)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.last_error = type(error).__name__
                logger.error("Обновление фотоиндекса не завершено: %s: %s", self.last_error, error)
            finally:
                self.indexing = False
