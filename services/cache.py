
from datetime import datetime, timedelta

CACHE = {}

CACHE_TIME = timedelta(hours=24)


def clear_cache():
    """Очищает общий кэш поиска и возвращает количество удалённых записей."""
    count = len(CACHE)
    CACHE.clear()
    return count


def get_cache(key):
    if key not in CACHE:
        return None

    data = CACHE[key]

    if datetime.now() > data["expires"]:
        del CACHE[key]
        return None

    return data["value"]


def set_cache(key, value):

    CACHE[key] = {
        "value": value,
        "expires": datetime.now() + CACHE_TIME
    }
