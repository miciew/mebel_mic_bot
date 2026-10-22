"""SQLite-снимки векторов. Замена снимка атомарна; поиск сверяется с живым каталогом."""
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path
import logging
import sqlite3
from urllib.parse import urlparse

import numpy as np

from services.id_search import _id_index
from services.publication_media import photo_urls

logger = logging.getLogger(__name__)


def catalog_photos(catalog):
    """Неоднозначные ID и скрытые товары не индексируем и не выдаём."""
    products, targets = {}, set()
    for identifier, matches in _id_index(catalog).items():
        if len(matches) != 1:
            continue
        product = matches[0]
        products[identifier] = product
        for line in str(product.get("Фото") or "").splitlines():
            if not line.strip():
                continue
            try:
                url = photo_urls({"Фото": line})[0]
            except ValueError:
                continue
            if urlparse(url).path.casefold().endswith((".mp4", ".mov", ".avi", ".webm")):
                continue
            targets.add((identifier, url))
    return products, targets


@dataclass(frozen=True)
class PhotoRecord:
    product_id: str
    url: str
    content_hash: str
    vector: bytes | None
    dimensions: int
    checked_at: float


def normalized_vector(value):
    vector = np.asarray(value, dtype="<f4")
    if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
        raise ValueError("Некорректный вектор изображения")
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("Пустой вектор изображения")
    return (vector / norm).astype("<f4")


class PhotoIndex:
    def __init__(self, path, profile):
        self.path = Path(path)
        self.profile = profile

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("""CREATE TABLE IF NOT EXISTS photo_vectors (
            profile TEXT NOT NULL, product_id TEXT NOT NULL, url TEXT NOT NULL,
            content_hash TEXT NOT NULL, vector BLOB, dimensions INTEGER NOT NULL,
            checked_at REAL NOT NULL, PRIMARY KEY(profile, product_id, url))""")
        db.execute("""CREATE TABLE IF NOT EXISTS photo_index_state (
            profile TEXT PRIMARY KEY, updated_at REAL NOT NULL)""")
        try:
            with db:
                yield db
        finally:
            db.close()

    def records(self):
        with self._connect() as db:
            rows = db.execute("""SELECT product_id,url,content_hash,vector,dimensions,checked_at
                FROM photo_vectors WHERE profile=?""", (self.profile,)).fetchall()
        return {(row[0], row[1]): PhotoRecord(*row) for row in rows}

    def replace(self, records, updated_at):
        # Старый снимок остаётся виден читателям вплоть до успешного COMMIT.
        with self._connect() as db:
            db.execute("DELETE FROM photo_vectors WHERE profile=?", (self.profile,))
            db.executemany("INSERT INTO photo_vectors VALUES (?,?,?,?,?,?,?)", [
                (self.profile, row.product_id, row.url, row.content_hash, row.vector,
                 row.dimensions, row.checked_at) for row in records
            ])
            db.execute("INSERT OR REPLACE INTO photo_index_state VALUES (?,?)", (self.profile, updated_at))

    def status(self):
        with self._connect() as db:
            photos, products = db.execute("""SELECT COUNT(*), COUNT(DISTINCT product_id)
                FROM photo_vectors WHERE profile=? AND vector IS NOT NULL""", (self.profile,)).fetchone()
            state = db.execute("SELECT updated_at FROM photo_index_state WHERE profile=?", (self.profile,)).fetchone()
        return {"photos": photos, "products": products, "updated_at": state[0] if state else None}

    def search(self, query, catalog, limit=None, threshold=0.65, *, max_score_drop=0.05):
        if not 0 <= max_score_drop <= 2:
            raise ValueError("PHOTO_SEARCH_MAX_SCORE_DROP должен быть от 0 до 2")
        vector = normalized_vector(query)
        products, targets = catalog_photos(catalog)
        scores = {}
        # Ограничиваем размер матрицы сравнения независимо от размера каталога.
        with self._connect() as db:
            cursor = db.execute("""SELECT product_id,url,vector,dimensions FROM photo_vectors
                WHERE profile=? AND vector IS NOT NULL""", (self.profile,))
            while rows := cursor.fetchmany(512):
                valid = []
                for identifier, url, blob, dimensions in rows:
                    if (identifier, url) not in targets or dimensions != vector.size or len(blob) != vector.nbytes:
                        continue
                    item = np.frombuffer(blob, dtype="<f4")
                    if np.isfinite(item).all():
                        valid.append((identifier, item))
                if not valid:
                    continue
                similarities = np.stack([item for _, item in valid]) @ vector
                for (identifier, _), score in zip(valid, similarities):
                    score = float(score)
                    scores[identifier] = max(scores.get(identifier, -1.0), score)
        ranked = sorted(scores, key=lambda identifier: (-scores[identifier], identifier))
        best = scores[ranked[0]] if ranked else None
        cutoff = max(threshold, best - max_score_drop) if best is not None else threshold
        # Допуск только на округление float32 у границы допустимого отставания.
        selected = [key for key in ranked
                    if scores[key] >= threshold and scores[key] >= cutoff - 1e-7][:limit]
        logger.info(
            "Поиск по фото: кандидаты=%s; лучший=%s; минимум=%.4f; "
            "допустимое отставание=%.4f; итоговый порог=%.4f; выбраны=%s",
            [(key, round(scores[key], 4)) for key in ranked[:10]],
            round(best, 4) if best is not None else None, threshold, max_score_drop, cutoff, selected,
        )
        # Оценки оставляем только в диагностике, наружу возвращаем обычные товары.
        return [products[identifier] for identifier in selected]
