import pandas as pd

from config import DOC_SHEETS_URL, QUESTIONS_SHEETS_URL
import asyncio
from io import BytesIO
from urllib.request import urlopen
from services.cache import clear_cache
from services.card_settings import refresh_card_settings, refresh_card_settings_async
from services.colors import normalize_colors

SHEETS_TIMEOUT = 30
REFRESH_TIMEOUT = 75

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


def _fetch_sheets():
    """Сетевые операции и подготовка данных без изменения рабочего кэша."""
    frames = []
    for url in (DOC_SHEETS_URL, QUESTIONS_SHEETS_URL):
        with urlopen(url, timeout=SHEETS_TIMEOUT) as response:
            frames.append(_normalize(pd.read_csv(BytesIO(response.read()))))
    return tuple(frames)


def _install_sheets(new_catalog, new_questions):
    global CATALOG_CACHE, QUESTIONS_CACHE
    changed = CATALOG_CACHE is None or not CATALOG_CACHE.equals(new_catalog)
    CATALOG_CACHE, QUESTIONS_CACHE = new_catalog, new_questions
    if changed:
        clear_cache()
        for listener in tuple(_catalog_listeners):
            try:
                listener(new_catalog)
            except Exception as error:
                print(f"Ошибка уведомления об обновлении каталога: {type(error).__name__}")


async def _reload_catalog_data_async():
    """Публикуем готовый снимок в основном потоке; поздний результат не применяется."""
    try:
        frames = await asyncio.wait_for(
            asyncio.to_thread(_fetch_sheets), timeout=REFRESH_TIMEOUT
        )
        _install_sheets(*frames)
        return True
    except Exception as error:
        _load_failed(error)
        return False


async def reload_catalog_async():
    # Независимые загрузки: сбой настроек не отменяет обновление товаров и наоборот.
    result, _ = await asyncio.gather(_reload_catalog_data_async(), refresh_card_settings_async())
    return result


def _load_failed(error):
    global CATALOG_CACHE, QUESTIONS_CACHE
    print(f"❌ Ошибка обновления Google Sheets: {error}")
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

    try:
        new_catalog, new_questions = _fetch_sheets()

        # Обновляем кэш только после успешной загрузки
        # обоих листов.
        _install_sheets(new_catalog, new_questions)

        print(
            f"✅ Google Sheets обновлены: "
            f"{len(CATALOG_CACHE)} товаров, "
            f"{len(QUESTIONS_CACHE)} вопросов"
        )

    except Exception as error:
        print(
            f"❌ Ошибка обновления Google Sheets: {error}"
        )

        # Старый рабочий кэш сохраняем.
        if CATALOG_CACHE is None:
            CATALOG_CACHE = pd.DataFrame()

        if QUESTIONS_CACHE is None:
            QUESTIONS_CACHE = pd.DataFrame()

    refresh_card_settings()


def get_catalog():
    global CATALOG_CACHE

    if CATALOG_CACHE is None:
        _load()

    return CATALOG_CACHE


def get_questions():
    global QUESTIONS_CACHE

    if QUESTIONS_CACHE is None:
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
            print(
                f"❌ Ошибка автоматического обновления: {error}"
            )
