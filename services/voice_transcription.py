"""Ограниченная очередь распознавания с таймаутом и перезапуском рабочего процесса."""
import asyncio
import io
import logging
import multiprocessing

from .voice_worker import InvalidVoice, run_worker

logger = logging.getLogger(__name__)
MAX_VOICE_BYTES = 5 * 1024 * 1024


class VoiceUnavailable(RuntimeError):
    pass


class VoiceBusy(VoiceUnavailable):
    pass


class VoiceBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_VOICE_BYTES:
            raise InvalidVoice("Голосовое сообщение слишком большое. Отправьте запись до 5 МБ.")
        return super().write(data)


class VoiceTranscriber:
    def __init__(self, settings, *, timeout=240, queue_size=3):
        self.settings, self.timeout, self.queue_size = settings, timeout, queue_size
        self.lock = asyncio.Lock()
        self.pending = 0
        self.process = self.connection = None
        self.closed = False
        self.requests = set()

    @classmethod
    def from_config(cls):
        from config import (VOICE_MODEL, VOICE_MODEL_CACHE, VOICE_CPU_THREADS,
                            VOICE_TIMEOUT, VOICE_MAX_SECONDS, VOICE_QUEUE_SIZE)
        return cls({"model": VOICE_MODEL, "cache": str(VOICE_MODEL_CACHE),
                    "threads": VOICE_CPU_THREADS, "max_seconds": VOICE_MAX_SECONDS},
                   timeout=VOICE_TIMEOUT, queue_size=VOICE_QUEUE_SIZE)

    @staticmethod
    def exchange(connection, data):
        connection.send(data)
        return connection.recv()

    def stop(self):
        if self.process is not None:
            if self.process.pid is not None:
                if self.process.is_alive():
                    self.process.terminate()
                self.process.join(timeout=3)
                if self.process.is_alive():
                    self.process.kill()
                    self.process.join(timeout=3)
            self.process.close()
            self.process = None
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    async def recognize(self, data):
        if not data or len(data) > MAX_VOICE_BYTES:
            raise InvalidVoice("Отправьте непустое голосовое сообщение до 5 МБ.")
        if self.closed:
            raise VoiceUnavailable("Голосовой ввод временно недоступен. Напишите текстом.")
        if self.pending >= self.queue_size:
            raise VoiceBusy("Распознавание занято. Повторите чуть позже или напишите текстом.")
        self.pending += 1
        request = asyncio.current_task()
        self.requests.add(request)
        try:
            async with self.lock:
                if self.closed:
                    raise VoiceUnavailable("Голосовой ввод временно недоступен.")
                try:
                    if self.process is None:
                        context = multiprocessing.get_context("spawn")
                        self.connection, child = context.Pipe()
                        self.process = context.Process(target=run_worker, args=(child, self.settings), daemon=True)
                        try:
                            self.process.start()
                        finally:
                            child.close()
                    status, result = await asyncio.wait_for(
                        asyncio.to_thread(self.exchange, self.connection, data), self.timeout)
                except asyncio.CancelledError:
                    await asyncio.to_thread(self.stop)
                    raise
                except Exception as error:
                    logger.warning("Распознавание голоса недоступно (%s)", type(error).__name__)
                    await asyncio.to_thread(self.stop)
                    raise VoiceUnavailable("Не удалось распознать голосовое сообщение. Повторите позже или напишите текстом.") from None
                if status == "invalid":
                    raise InvalidVoice(result)
                if status != "ok":
                    logger.warning("Ошибка голосового движка (%s)", result)
                    await asyncio.to_thread(self.stop)
                    raise VoiceUnavailable("Голосовой движок временно недоступен. Напишите текстом.")
                return result
        finally:
            self.pending -= 1
            self.requests.discard(request)

    async def close(self):
        self.closed = True
        requests = [task for task in self.requests if task is not asyncio.current_task()]
        for task in requests:
            task.cancel()
        if requests:
            await asyncio.gather(*requests, return_exceptions=True)
        async with self.lock:
            await asyncio.to_thread(self.stop)
