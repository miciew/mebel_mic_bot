"""Один polling-процесс на Telegram-бота и штатное завершение по Ctrl+C."""
import asyncio
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import tempfile


class BotAlreadyRunning(RuntimeError):
    pass


@contextmanager
def single_bot_instance(bot_token, directory=None):
    # ID остаётся тем же после замены токена. Секрет в файл не записываем.
    bot_id = bot_token.split(":", 1)[0]
    key = sha256(bot_id.encode()).hexdigest()[:24]
    root = Path(directory) if directory is not None else Path(tempfile.gettempdir()) / "MebelMicBot"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"polling-{key}.lock"
    with path.open("a+b") as handle:
        # Блокируется диапазон даже пустого файла. Не читаем заблокированный байт:
        # на Windows это само по себе вызывает PermissionError у второго процесса.
        handle.seek(0)
        acquired = False
        try:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise BotAlreadyRunning(
                    "Бот уже запущен на этом компьютере. Второй экземпляр остановлен. "
                    "Чтобы перезапустить бота, сначала завершите работающий экземпляр."
                ) from None
            acquired = True
            yield
        finally:
            if acquired:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            # Файл не удаляем: иначе другой процесс мог бы блокировать уже новый inode.


def run_bot(main, bot_token, *, lock_directory=None):
    try:
        with single_bot_instance(bot_token, lock_directory):
            print("=" * 50)
            print("МИЦ МЕБЕЛЬ BOT")
            print("PID:", os.getpid())
            print("=" * 50, flush=True)
            try:
                asyncio.run(main())
            except KeyboardInterrupt:
                print("Бот остановлен по Ctrl+C.", flush=True)
    except BotAlreadyRunning as error:
        print(str(error), flush=True)
        return 1
    return 0
