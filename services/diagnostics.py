"""Состояние текущего процесса и ограниченный журнал без содержимого запросов."""
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging
import threading


def utcnow():
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class DiagnosticError:
    at: datetime
    source: str
    kind: str
    level: str
    count: int = 1


class BotDiagnostics:
    def __init__(self, clock=utcnow):
        self.clock = clock
        self.started_at = clock()
        self.last_update = None
        self.catalog_source = "none"
        self.last_success = None
        self.last_attempt = None
        self.last_result = None
        self.refreshing = 0
        self.errors = deque(maxlen=5)
        self.lock = threading.RLock()

    def refresh_started(self):
        with self.lock:
            self.last_attempt = self.clock()
            self.last_result = None
            self.refreshing += 1

    def refresh_finished(self, result):
        with self.lock:
            self.refreshing = max(0, self.refreshing - 1)
            self.last_result = result

    def catalog_loaded(self, source):
        with self.lock:
            self.catalog_source = source
            if source == "network":
                self.last_success = self.clock()

    def update_received(self):
        with self.lock:
            self.last_update = self.clock()

    def record_error(self, source, error, *, level="ERROR"):
        # Не сохраняем str(error), traceback, URL, токены и сообщения клиентов.
        self.record_kind(source, type(error).__name__, level=level)

    def record_kind(self, source, kind, *, level="ERROR"):
        entry = DiagnosticError(self.clock(), source[:80], kind[:80], level)
        with self.lock:
            if self.errors:
                previous = self.errors[-1]
                if ((previous.source, previous.kind, previous.level) == (entry.source, entry.kind, entry.level)
                        and 0 <= (entry.at - previous.at).total_seconds() <= 60):
                    self.errors[-1] = replace(entry, count=previous.count + 1)
                    return
            self.errors.append(entry)

    def snapshot(self):
        with self.lock:
            return {
                "started_at": self.started_at, "now": self.clock(), "last_update": self.last_update,
                "catalog_source": self.catalog_source, "last_success": self.last_success,
                "last_attempt": self.last_attempt, "last_result": self.last_result,
                "refreshing": self.refreshing, "errors": tuple(reversed(self.errors)),
            }


bot_diagnostics = BotDiagnostics()


class DiagnosticLogHandler(logging.Handler):
    # Из текста журнала распознаём только известные классы, сам текст не храним.
    KINDS = ("TelegramNetworkError", "TelegramForbiddenError", "TelegramBadRequest", "TelegramRetryAfter",
             "PermissionError", "TimeoutError", "ConnectionError", "HTTPError", "URLError",
             "OperationalError", "FileNotFoundError", "ValueError", "RuntimeError", "OSError")

    def __init__(self, state):
        super().__init__(logging.WARNING)
        self.state = state

    def emit(self, record):
        if not record.name.startswith(("aiogram.", "services.", "handlers.")):
            return
        try:
            if getattr(record, "_diagnostics_handler", None) is self:
                return
            record._diagnostics_handler = self
            if record.exc_info and record.exc_info[0]:
                kind = record.exc_info[0].__name__
            else:
                message = record.getMessage()
                kind = next((name for name in self.KINDS if name in message), record.levelname)
            self.state.record_kind(record.name, kind, level=record.levelname)
        except Exception:
            # Диагностика не должна мешать обработке ошибки и не пишет в журнал сама.
            pass


def install_log_capture(state=bot_diagnostics):
    loggers = (logging.getLogger(), logging.getLogger("services.photo_index"))
    for handler in loggers[0].handlers:
        if isinstance(handler, DiagnosticLogHandler) and handler.state is state:
            return handler
    handler = DiagnosticLogHandler(state)
    for logger in loggers:
        logger.addHandler(handler)
    return handler


def remove_log_capture(handler):
    for logger in (logging.getLogger(), logging.getLogger("services.photo_index")):
        logger.removeHandler(handler)
    handler.close()
