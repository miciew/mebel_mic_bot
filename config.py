import os
import json
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
MANAGER_PHONE = os.getenv("MANAGER_PHONE", "79270677177")

ITEM_MENU_SEARCH = "🔎 Поиск мебели"
ITEM_MENU_CATALOG = "📚 Каталог"
ITEM_MENU_DELIVERY = "🚚 Доставка"
ITEM_MENU_PAY = "💳 Условия рассрочки"
ITEM_MENU_MANAGER = "📱 Менеджер"
ITEM_MENU_PHOTO_SEARCH = "📷 Поиск по фото"


# Google Таблица — catalog
DOC_SHEETS_ID = (os.getenv("DOC_SHEETS_ID") or "1vUorvsf2eGQL7-uRzWMYXW-4jOil0adXAj1K5xxPNtY").strip()
DOC_SHEETS_URL = (
    "https://docs.google.com/spreadsheets/d/"
    f"{DOC_SHEETS_ID}/"
    "export?format=csv&gid=0"
)

# Google Таблица — questions
QUESTIONS_SHEETS_URL = (
    "https://docs.google.com/spreadsheets/d/"
    f"{DOC_SHEETS_ID}/"
    "export?format=csv&gid=395249299"
)

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

MODELS = [
    "openai/gpt-6-luna",
    "deepseek/deepseek-chat",
    "openrouter/free"
]

def parse_admin_ids(value):
    """JSON-массив в .env; также допускается список ID через запятую."""
    try:
        values = json.loads(value) if value.strip().startswith("[") else value.split(",")
        if not isinstance(values, list) or not values:
            raise ValueError
        result = []
        for item in values:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise ValueError
            text = str(item).strip()
            if not text.isascii() or not text.isdigit() or int(text) <= 0:
                raise ValueError
            if int(text) not in result:
                result.append(int(text))
        return result
    except (ValueError, TypeError):
        raise ValueError("ADMIN_IDS должен содержать непустой массив положительных Telegram ID") from None


ADMIN_IDS = parse_admin_ids(os.getenv("ADMIN_IDS", "[69279612]"))


def is_admin(user_id):
    return type(user_id) is int and user_id in ADMIN_IDS


# Совместимость старых импортов; проверки доступа используют только is_admin().
ADMIN_ID = ADMIN_IDS[0]

# Публикации запускаются только вручную командой /publish.
PROJECT_DIR = Path(__file__).resolve().parent
PUBLICATION_BATCH_SIZE = int(os.getenv("PUBLICATION_BATCH_SIZE", "1"))
PUBLICATION_DB_PATH = Path(os.getenv("PUBLICATION_DB_PATH", str(PROJECT_DIR / "data/publications.db")))
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_FILE", str(PROJECT_DIR / "mebel-mic-d3b26ff11c0b.json")
)
PUBLICATION_DATA_SHEET = os.getenv("PUBLICATION_DATA_SHEET", "Данные")
PRODUCT_DRAFTS_DB_PATH = Path(os.getenv("PRODUCT_DRAFTS_DB_PATH", str(PROJECT_DIR / "data/product_drafts.db")))
FAVORITES_DB_PATH = Path(os.getenv("FAVORITES_DB_PATH", str(PROJECT_DIR / "data/favorites.db")))
TELEGRAM_MEDIA_CACHE_PATH = Path(os.getenv("TELEGRAM_MEDIA_CACHE_PATH", str(PROJECT_DIR / "data/telegram_media_cache.db")))
CRM_SPREADSHEET_ID = os.getenv("CRM_SPREADSHEET_ID", DOC_SHEETS_ID).strip()
CRM_OPERATIONS_DB_PATH = Path(os.getenv("CRM_OPERATIONS_DB_PATH", str(PROJECT_DIR / "data/crm_operations.db")))
CRM_DRAFTS_DB_PATH = Path(os.getenv("CRM_DRAFTS_DB_PATH", str(PROJECT_DIR / "data/order_drafts.db")))
DROPBOX_APP_KEY = os.getenv("DROPBOX_APP_KEY", "")
DROPBOX_APP_SECRET = os.getenv("DROPBOX_APP_SECRET", "")
DROPBOX_REFRESH_TOKEN = os.getenv("DROPBOX_REFRESH_TOKEN", "")
DROPBOX_ACCESS_TOKEN = os.getenv("DROPBOX_ACCESS_TOKEN", "")

# Поиск по фото: модель и индекс хранятся на постоянном диске сервера.
PHOTO_SEARCH_DB_PATH = Path(os.getenv("PHOTO_SEARCH_DB_PATH", str(PROJECT_DIR / "data/photo_search.db")))
PHOTO_SEARCH_MODEL = os.getenv("PHOTO_SEARCH_MODEL", "facebook/dinov2-small")
# Фиксируем ревизию весов: обновление модели требует нового индекса.
PHOTO_SEARCH_MODEL_REVISION = os.getenv(
    "PHOTO_SEARCH_MODEL_REVISION", "ed25f3a31f01632728cabb09d1542f84ab7b0056"
)
PHOTO_SEARCH_MODEL_CACHE = Path(os.getenv("PHOTO_SEARCH_MODEL_CACHE", str(PROJECT_DIR / "data/models")))
# Начальный порог, требующий проверки на фотографиях магазина; это не вероятность.
PHOTO_SEARCH_MIN_SIMILARITY = float(os.getenv("PHOTO_SEARCH_MIN_SIMILARITY", "0.65"))
# Допустимое отставание от лучшего товара; это разница оценок, а не проценты.
PHOTO_SEARCH_MAX_SCORE_DROP = float(os.getenv("PHOTO_SEARCH_MAX_SCORE_DROP", "0.05"))
PHOTO_SEARCH_QUEUE_SIZE = max(1, int(os.getenv("PHOTO_SEARCH_QUEUE_SIZE", "8")))
PHOTO_SEARCH_CPU_THREADS = max(1, int(os.getenv("PHOTO_SEARCH_CPU_THREADS", "2")))
PHOTO_SEARCH_TIMEOUT = max(30, int(os.getenv("PHOTO_SEARCH_TIMEOUT", "180")))
PHOTO_SEARCH_RECHECK_SECONDS = max(60, int(os.getenv("PHOTO_SEARCH_RECHECK_SECONDS", "86400")))

# Голосовой ввод: локальная модель, один CPU-процесс и ограниченная очередь.
VOICE_MODEL = os.getenv("VOICE_MODEL", "medium")
VOICE_MODEL_CACHE = Path(os.getenv("VOICE_MODEL_CACHE", str(PROJECT_DIR / "data/models/speech")))
VOICE_CPU_THREADS = max(1, int(os.getenv("VOICE_CPU_THREADS", "2")))
VOICE_TIMEOUT = max(10, int(os.getenv("VOICE_TIMEOUT", "240")))
VOICE_MAX_SECONDS = max(1, min(60, int(os.getenv("VOICE_MAX_SECONDS", "60"))))
VOICE_QUEUE_SIZE = max(1, int(os.getenv("VOICE_QUEUE_SIZE", "3")))
