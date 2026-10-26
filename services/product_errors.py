"""Диагностика добавления товара без содержимого черновика и секретов."""
import logging
import os
import re
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from services.diagnostics import bot_diagnostics

STAGE = ContextVar("product_creation_stage", default="unknown")
LOG = Path(__file__).resolve().parent.parent / "logs" / "product_errors.log"


def redact(text):
    for name, value in os.environ.items():
        if value and any(part in name.upper() for part in ("TOKEN", "SECRET", "API_KEY", "PASSWORD")):
            text = text.replace(value, "[REDACTED]")
    text = re.sub(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,\"']+", r"\1[REDACTED]", text)
    text = re.sub(r"(?:sl\.[\w.-]+|sk-[\w-]+|\d{6,}:[A-Za-z0-9_-]{20,})", "[REDACTED]", text)
    return text


def log_product_error(error):
    bot_diagnostics.record_error(f"Товар: {STAGE.get()}", error)
    # Traceback без локальных переменных: описание, цены и медиа не записываются.
    detail = "".join(traceback.TracebackException.from_exception(error, capture_locals=False).format())
    entry = f"{datetime.now(timezone.utc).isoformat()} | stage={STAGE.get()}\n{redact(detail)}\n"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as stream:
            stream.write(entry)
    except OSError:
        # Недоступный журнал не должен прерывать ответ бота или менять черновик.
        logging.getLogger(__name__).error("Cannot write product error log; stage=%s", STAGE.get())
