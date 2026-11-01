"""Разрешённая голосовая навигация: точные фразы, без исполнения команд из AI."""
import re
from dataclasses import dataclass

from config import ITEM_MENU_CATALOG, ITEM_MENU_DELIVERY, ITEM_MENU_MANAGER, ITEM_MENU_PAY, ITEM_MENU_SEARCH
from keyboards.admin_menu import CUSTOMERS, ORDERS, PAYMENTS, OVERDUE, EXIT_ADMIN, DELIVERY, NEW_ORDER
from keyboards.main_menu import ADMIN, FAVORITES, MY_COLLECTIONS, REFINE_SEARCH, LEGACY_REFINE_SEARCH, SHOW_RESULTS, CHECK_CATALOG, DIAGNOSTICS


@dataclass(frozen=True)
class Navigation:
    text: str
    screen: str
    admin_only: bool = False
    client_only: bool = False
    mode_switch: bool = False


HOME = Navigation("🏠 Главное меню", "home")
SEARCH = Navigation(ITEM_MENU_SEARCH, "search", client_only=True)
NEW_CUSTOMER = Navigation("➕ Новый клиент", "admin", admin_only=True)
COMMANDS = {
    "главное меню": HOME, "в главное меню": HOME, "меню": HOME,
    "избранное": Navigation(FAVORITES, "favorites", client_only=True),
    "избранные товары": Navigation(FAVORITES, "favorites", client_only=True),
    "каталог": Navigation(ITEM_MENU_CATALOG, "catalog", client_only=True),
    "поиск": SEARCH, "поиск товаров": SEARCH, "поиск мебели": SEARCH,
    "новый поиск": SEARCH, "начать поиск": SEARCH, "начни поиск": SEARCH, "начните поиск": SEARCH,
    "уточнить поиск": Navigation(REFINE_SEARCH, "search", client_only=True),
    "уточни поиск": Navigation(REFINE_SEARCH, "search", client_only=True),
    "уточнить запрос": Navigation(REFINE_SEARCH, "search", client_only=True),
    "изменить поиска": Navigation(REFINE_SEARCH, "search", client_only=True),
    "изменить поиск": Navigation(REFINE_SEARCH, "search", client_only=True),
    "измени поиск": Navigation(REFINE_SEARCH, "search", client_only=True),
    "изменение поиска": Navigation(REFINE_SEARCH, "search", client_only=True),
    "показать варианты": Navigation(SHOW_RESULTS, "search", client_only=True),
    "покажи варианты": Navigation(SHOW_RESULTS, "search", client_only=True),
    "мои подборки": Navigation(MY_COLLECTIONS, "collections", client_only=True),
    "доставка": Navigation(ITEM_MENU_DELIVERY, "delivery"),
    "условия рассрочки": Navigation(ITEM_MENU_PAY, "credit", client_only=True),
    "менеджер": Navigation(ITEM_MENU_MANAGER, "manager", client_only=True),
    "админка": Navigation(ADMIN, "admin", admin_only=True, mode_switch=True),
    "выйти из админки": Navigation(EXIT_ADMIN, "home", admin_only=True, mode_switch=True),
    "выйди из админки": Navigation(EXIT_ADMIN, "home", admin_only=True, mode_switch=True),
    "новый заказ": Navigation(NEW_ORDER, "admin", admin_only=True),
    "клиенты": Navigation(CUSTOMERS, "admin", admin_only=True),
    "заказы": Navigation(ORDERS, "admin", admin_only=True),
    "оплаты": Navigation(PAYMENTS, "admin", admin_only=True),
    "просрочки": Navigation(OVERDUE, "admin", admin_only=True),
    "проверка каталога": Navigation(CHECK_CATALOG, "admin", admin_only=True),
    "диагностика": Navigation(DIAGNOSTICS, "admin", admin_only=True),
    "диагностика бота": Navigation(DIAGNOSTICS, "admin", admin_only=True),
}
for alias, canonical in {"админку": "админка", "доставку": "доставка", "избранные": "избранное",
                         "клиентов": "клиенты", "диагностику": "диагностика",
                         "диагностику бота": "диагностика бота", "проверку каталога": "проверка каталога"}.items():
    COMMANDS[alias] = COMMANDS[canonical]


def command_text(text):
    value = " ".join(text.casefold().replace("ё", "е").split()).strip(" .,!?:;«»\"—–-")
    value = re.sub(r"^(?:пожалуйста[,]?\s+)", "", value)
    return re.sub(r"[, ]+пожалуйста$", "", value)


def navigation(text, screen="home", *, mode="client"):
    value = " ".join(re.sub(r"[.,!?;:]", " ", command_text(text)).split())
    if value in COMMANDS:
        return navigation_for_mode(COMMANDS[value], mode)
    value = re.sub(r"^(?:открой|откройте|открыть|покажи|покажите|показать|перейди|перейдите|перейти|"
                   r"зайди|зайдите|зайти|"
                   r"вернись|вернитесь|вернуться)\s+(?:(?:в|на|к)\s+)?", "", value)
    if value == "назад":
        return Navigation("⬅ Назад", "search", client_only=True) if screen == "search" else None
    return navigation_for_mode(COMMANDS.get(value), mode)


def navigation_for_mode(command, mode):
    if mode == "admin" and command == HOME:
        return Navigation(HOME.text, "admin", admin_only=True)
    if command and command.text == ITEM_MENU_DELIVERY:
        return (Navigation(DELIVERY, "admin", admin_only=True) if mode == "admin"
                else Navigation(ITEM_MENU_DELIVERY, "delivery", client_only=True))
    return command


def navigation_error(command, mode, admin):
    """Права и режим проверяются независимо от текущего экрана."""
    if command.admin_only and not admin:
        return "Эта команда доступна только администратору."
    if command.admin_only and mode != "admin" and not command.mode_switch:
        return "Сначала откройте админку: нажмите «Админка» или скажите «Открой админку»."
    if command.client_only and mode == "admin":
        return ("Сначала выйдите из админки: нажмите «Выйти из админки» "
                "или произнесите эту команду.")


def search_command(text):
    """После проверки навигации выделяет поисковое действие и его параметры."""
    value = command_text(text)
    match = re.match(r"^(?:найди(?:те)?|покажи(?:те)?|пришли(?:те)?|"
                     r"(?:начать|начни(?:те)?)\s+поиск|поиск(?:\s+(?:мебели|товаров))?)"
                     r"(?:\s+|[:,.]\s*|$)(.*)$", value)
    return match[1].strip() if match else None


def new_customer_command(text):
    """Команда отделяется от данных без изменения регистра ФИО и адресов."""
    match = re.match(r'^\s*(?:пожалуйста[,\s]+)?(?:(?:добавь|создай)[\s.,:;]+нового[\s.,:;]+клиента|'
                     r'новый[\s.,:;]+клиент)(?=$|[\s.,:;!—–-])(?P<data>.*)$', text, re.I | re.S)
    return match['data'].lstrip(" \t\r\n.,:;!—–-") if match else None


def requested_screen(text):
    if text.startswith("/start"):
        return "home"
    if text in (LEGACY_REFINE_SEARCH, "🔄 Новый поиск", "🔎 Поиск по названию", "🔢 Поиск по ID", "📷 Поиск по фото"):
        return "search"
    for command in COMMANDS.values():
        if command.text == text:
            return command.screen
    return None


def navigation_intent(text):
    """Неразобранное «перейди…» не становится запросом товаров."""
    return bool(re.match(r"^(?:пожалуйста[, ]+)?(?:открой(?:те)?|открыть|перейди(?:те)?|перейти|"
                         r"зайди(?:те)?|зайти|вернись|вернитесь|вернуться)\b", text.strip(), re.I))
