import pandas as pd

from config import DOC_SHEETS_URL, QUESTIONS_SHEETS_URL
import asyncio
import time
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from services.cache import clear_cache
from services.card_settings import refresh_card_settings, refresh_card_settings_async
from services.colors import normalize_colors
from services.catalog_snapshot import load_snapshot, save_snapshot
from services.diagnostics import bot_diagnostics

SHEETS_TIMEOUT = 30
REFRESH_TIMEOUT = 75
SHEETS_ATTEMPTS = 3
SHEETS_RETRY_DELAY = 1
CATALOG_SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "data" / "catalog_snapshot.json"

CATALOG_CACHE = None
QUESTIONS_CACHE = None
_catalog_listeners = []
pd.set_option("future.no_silent_downcasting", True)


def add_catalog_listener(listener):
    if listener not in _catalog_listeners:
        _catalog_listeners.append(listener)


def remove_catalog_listener(listener):
    if listener in _catalog_listeners:
        _catalog_listeners.remove(listener)

def _normalize(df):
    """
    Нормализация данных из Google Таблицы.
    """

    df = df.copy()

    # выборка товаров которые надо показывать
    if "Показывать" in df.columns:
        df = df[df['Показывать'] == 'Да']


    # для нормализации товаров бота
    # отсеивает строки, где поле Название не заполнено
    if "Название" in df.columns:
        df = df[df['Название'].notna()]

    # для нормализации вопросов бота
    # отсеивает строки, где полее question не заполнено
    if "question" in df.columns:
        df = df[df['question'].notna()]

    df.columns = [
        str(column).strip()
        for column in df.columns
    ]

    for column in df.columns:

        df[column] = (
            df[column]
            .fillna("")
            .astype(str)
            .str.strip()
        )

    for column in ("Цвет", "search_color"):
        if column in df.columns:
            df[column] = df[column].map(normalize_colors)

    if "Цена" in df.columns:
        df["Цена"] = (
            df["Цена"]
            .astype(str)
            .str.strip()
            .str.replace("\xa0", "", regex=False)
            .str.replace("₽", "", regex=False)
            .str.replace("р.", "", regex=False)
            .str.replace("руб.", "", regex=False)
            .str.replace("руб", "", regex=False)
            .str.replace(" ", "", regex=False)
            .str.replace(",", ".", regex=False)
        )

        df["Цена"] = pd.to_numeric(
            df["Цена"],
            errors="coerce"
        )


    if "Приоритет" in df.columns:
        df["Приоритет"] = pd.to_numeric(
            df["Приоритет"],
            errors="coerce"
        ).fillna(999)

    return df


def _fetch_sheet(url, *, label, deadline):
    for attempt in range(1, SHEETS_ATTEMPTS + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Истекло время загрузки Google Sheets")
        try:
            with urlopen(url, timeout=min(SHEETS_TIMEOUT, remaining)) as response:
                return _normalize(pd.read_csv(BytesIO(response.read())))
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == SHEETS_ATTEMPTS:
                raise
            reason = f"{type(error).__name__}: {str(error) or repr(error)}"
            error_for_diagnostics = error
        except (URLError, TimeoutError, ConnectionError, IncompleteRead) as error:
            if attempt == SHEETS_ATTEMPTS:
                raise
            reason = f"{type(error).__name__}: {str(error) or repr(error)}"
            error_for_diagnostics = error
        delay = min(SHEETS_RETRY_DELAY * attempt, max(0, deadline - time.monotonic()))
        bot_diagnostics.record_error(f"Google Sheets: лист {label}", error_for_diagnostics, level="WARNING")
        print(f"⚠️ Не удалось загрузить лист {label} ({reason}); повтор {attempt + 1}/{SHEETS_ATTEMPTS} через {delay:g} сек.")
        time.sleep(delay)


def _fetch_sheets():
    """Повторы отдельных листов в пределах общего срока; рабочий кэш не меняется."""
    deadline = time.monotonic() + REFRESH_TIMEOUT
    frames = []
    for label, url in (("каталога", DOC_SHEETS_URL), ("вопросов", QUESTIONS_SHEETS_URL)):
        try:
            frames.append(_fetch_sheet(url, label=label, deadline=deadline))
        except Exception as error:
            print(f"❌ Ошибка загрузки листа {label}: {type(error).__name__}: {str(error) or repr(error)}")
            raise
    return tuple(frames)


def _save_snapshot(new_catalog, new_questions):
    try:
        save_snapshot(CATALOG_SNAPSHOT_PATH, (DOC_SHEETS_URL, QUESTIONS_SHEETS_URL), new_catalog, new_questions)
    except Exception as error:
        # Ошибка диска не отменяет успешно загруженные данные в памяти.
        bot_diagnostics.record_error("Сохранение копии каталога", error)
        print(f"⚠️ Не удалось сохранить копию каталога: {type(error).__name__}")


def restore_catalog_snapshot():
    """Восстанавливаем только холодный кэш; свежие данные в памяти не заменяем."""
    if CATALOG_CACHE is not None or QUESTIONS_CACHE is not None:
        return False
    try:
        frames = load_snapshot(CATALOG_SNAPSHOT_PATH, (DOC_SHEETS_URL, QUESTIONS_SHEETS_URL))
    except FileNotFoundError:
        return False
    except Exception as error:
        bot_diagnostics.record_error("Чтение копии каталога", error)
        print(f"⚠️ Копия каталога не прочитана: {type(error).__name__}")
        return False
    _install_sheets(*frames, source="snapshot")
    print(f"📦 Каталог восстановлен из локальной копии: {len(CATALOG_CACHE)} товаров, {len(QUESTIONS_CACHE)} вопросов")
    return True


def _install_sheets(new_catalog, new_questions, *, source="network"):
    global CATALOG_CACHE, QUESTIONS_CACHE
    changed = CATALOG_CACHE is None or not CATALOG_CACHE.equals(new_catalog)
    CATALOG_CACHE, QUESTIONS_CACHE = new_catalog, new_questions
    bot_diagnostics.catalog_loaded(source)
    from services.telegram_media_cache import get_media_cache
    media_cache = get_media_cache()
    if media_cache:
        try:
            media_cache.sync_catalog(new_catalog)
        except Exception as error:
            bot_diagnostics.record_error("Обновление кеша медиа Telegram", error)
    if changed:
        clear_cache()
        for listener in tuple(_catalog_listeners):
            try:
                listener(new_catalog)
            except Exception as error:
                bot_diagnostics.record_error("Обновление фотоиндекса", error)
                print(f"Ошибка уведомления об обновлении каталога: {type(error).__name__}")


async def _reload_catalog_data_async():
    """Публикуем готовый снимок в основном потоке; поздний результат не применяется."""
    bot_diagnostics.refresh_started()
    result = None
    try:
        frames = await asyncio.wait_for(
            asyncio.to_thread(_fetch_sheets), timeout=REFRESH_TIMEOUT
        )
        _install_sheets(*frames)
        _save_snapshot(*frames)
        result = True
        return True
    except Exception as error:
        result = False
        _load_failed(error)
        return False
    finally:
        bot_diagnostics.refresh_finished(result)


async def reload_catalog_async():
    # Независимые загрузки: сбой настроек не отменяет обновление товаров и наоборот.
    result, _ = await asyncio.gather(_reload_catalog_data_async(), refresh_card_settings_async())
    return result


def _load_failed(error):
    global CATALOG_CACHE, QUESTIONS_CACHE
    bot_diagnostics.record_error("Обновление Google Sheets", error)
    print(f"❌ Ошибка обновления Google Sheets: {type(error).__name__}: {str(error) or repr(error)}")
    if restore_catalog_snapshot():
        return
    if CATALOG_CACHE is None:
        CATALOG_CACHE = pd.DataFrame()
    if QUESTIONS_CACHE is None:
        QUESTIONS_CACHE = pd.DataFrame()


def _load():
    """
    Загружает catalog и questions из Google Таблицы.
    """

    global CATALOG_CACHE
    global QUESTIONS_CACHE

    bot_diagnostics.refresh_started()
    result = None
    try:
        new_catalog, new_questions = _fetch_sheets()

        # Обновляем кэш только после успешной загрузки
        # обоих листов.
        _install_sheets(new_catalog, new_questions)
        _save_snapshot(new_catalog, new_questions)
        result = True

        print(
            f"✅ Google Sheets обновлены: "
            f"{len(CATALOG_CACHE)} товаров, "
            f"{len(QUESTIONS_CACHE)} вопросов"
        )

    except Exception as error:
        result = False
        _load_failed(error)
    finally:
        bot_diagnostics.refresh_finished(result)

    refresh_card_settings()


def get_catalog():
    global CATALOG_CACHE

    if CATALOG_CACHE is None and not restore_catalog_snapshot():
        _load()

    return CATALOG_CACHE


def get_questions():
    global QUESTIONS_CACHE

    if QUESTIONS_CACHE is None and not restore_catalog_snapshot():
        _load()

    return QUESTIONS_CACHE


def reload_catalog():
    """
    Принудительно обновляет catalog и questions.
    """

    _load()


def get_catalog_stats():
    catalog = get_catalog()
    questions = get_questions()

    return {
        "products": len(catalog),
        "categories": (
            catalog["Категория"].nunique()
            if "Категория" in catalog.columns
            else 0
        ),
        "questions": len(questions),
    }


async def catalog_refresh_loop(interval=300):
    """
    Автоматически обновляет Google Таблицы
    каждые interval секунд.

    300 секунд = 5 минут.
    """

    while True:
        await asyncio.sleep(interval)

        try:
            await reload_catalog_async()
        except Exception as error:
            bot_diagnostics.record_error("Автообновление Google Sheets", error)
            print(
                f"❌ Ошибка автоматического обновления: {error}"
            )
