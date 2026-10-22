"""Локальная копия последней успешно загруженной пары листов, без pickle."""
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import tempfile

import pandas as pd


def save_snapshot(path, source, catalog, questions):
    path = Path(path)
    payload = {
        "version": 1,
        "source": list(source),
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "catalog": json.loads(catalog.to_json(orient="table", index=False, force_ascii=False, double_precision=15)),
        "questions": json.loads(questions.to_json(orient="table", index=False, force_ascii=False, double_precision=15)),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_snapshot(path, source):
    with Path(path).open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if (not isinstance(payload, dict) or type(payload.get("version")) is not int
            or payload["version"] != 1 or payload.get("source") != list(source)):
        raise ValueError("Копия каталога имеет другой источник или формат")
    frames = []
    for name in ("catalog", "questions"):
        value = payload[name]
        if not isinstance(value, dict) or "schema" not in value or "data" not in value:
            raise ValueError("Повреждена структура копии каталога")
        frame = pd.read_json(StringIO(json.dumps(value, ensure_ascii=False)), orient="table")
        if not frame.columns.is_unique:
            raise ValueError("В копии каталога повторяются колонки")
        frames.append(frame)
    return tuple(frames)
