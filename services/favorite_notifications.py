"""Добровольные уведомления: свежий каталог → транзакционная очередь → Telegram."""
import asyncio
from collections import Counter
from decimal import Decimal, InvalidOperation
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from keyboards.dynamic import product_callback_id
from services.favorite_notification_store import FavoriteNotificationStore
from services.product_parser import numeric_price

logger = logging.getLogger(__name__)


def clean(value):
    text = str(value if value is not None else "").strip()
    return "" if text.casefold() in {"nan", "none", "null", "<na>"} else text


def observations(catalog):
    if catalog is None or catalog.empty or "ID" not in catalog.columns:
        return {}
    products = catalog.to_dict("records")
    counts = Counter(clean(product.get("ID")).casefold() for product in products)
    result = {}
    for product in products:
        identifier = clean(product.get("ID"))
        key = identifier.casefold()
        if (not key or counts[key] != 1 or not clean(product.get("Название"))
                or "Показывать" in product and clean(product["Показывать"]) != "Да"):
            continue
        try:
            amount = Decimal(str(numeric_price(product.get("Цена"))))
            price = str(amount.quantize(Decimal("0.01"))) if amount > 0 else None
        except (ValueError, TypeError, InvalidOperation):
            price = None
        stock = clean(product.get("Наличие")).casefold()
        in_stock = 1 if stock in {"да", "true", "1", "yes"} else 0 if stock in {"нет", "false", "0", "no"} else None
        result[key] = {"product_id": identifier, "name": clean(product["Название"]),
                       "category": clean(product.get("Категория")),
                       "price": price, "in_stock": in_stock}
    return result


def fresh_catalog():
    from services import catalog
    from services.diagnostics import bot_diagnostics
    info = bot_diagnostics.snapshot()
    if (info["catalog_source"] != "network" or info["last_success"] is None
            or info["last_result"] is not True or info["refreshing"]):
        return None
    return catalog.CATALOG_CACHE


def money(value):
    amount = f"{Decimal(value):,.2f}".replace(",", " ").rstrip("0").rstrip(".").replace(".", ",")
    return amount + " ₽"


def delivery(event, current):
    if not current:
        return None
    # Изменившуюся цену пересчитает следующая сверка, старую цифру не отправляем.
    price = (event["old_price"] is not None and current["price"] == event["new_price"]
             and current["price"] is not None)
    restocked = bool(event["restocked"] and current["in_stock"] == 1)
    if not price and not restocked:
        return None
    return {**event, "product_id": current["product_id"], "name": current["name"],
            "category": current.get("category", ""),
            "old_price": event["old_price"] if price else None,
            "new_price": current["price"] if price else None, "restocked": restocked}


def notification_message(events):
    parts, buttons = ["🔔 Изменения в избранном"], []
    for event in events:
        category = " ".join(clean(event.get("category")).split())[:60]
        name = " ".join(event["name"].split())[:120]
        name = f"{category} {name}".strip()
        parts.append(f"{name}\nАртикул: #{event['product_id'][:80]}")
        if event["old_price"] is not None:
            parts.append(f"💰 Цена снизилась: {money(event['old_price'])} → {money(event['new_price'])}")
        if event["restocked"]:
            parts.append("✅ Товар появился в наличии.")
        parts.append("")
        buttons.append([InlineKeyboardButton(text=f"ℹ️ {name[:45]}",
                                            callback_data=f"fav:details:{product_callback_id(event['product_id'])}")])
    buttons.append([InlineKeyboardButton(text="🔕 Отключить уведомления", callback_data="fn:off")])
    return "\n".join(parts).strip(), InlineKeyboardMarkup(inline_keyboard=buttons)


class FavoriteNotifier:
    def __init__(self, favorites, catalog_provider=fresh_catalog, store=None):
        self.favorites = favorites
        self.store = store if store is not None else FavoriteNotificationStore(favorites)
        self.catalog_provider = catalog_provider
        self.lock = asyncio.Lock()

    async def set_subscription(self, owner, enabled):
        async with self.lock:
            current = observations(self.catalog_provider()) if enabled else {}
            await asyncio.to_thread(self.store.set_enabled, owner, enabled, current)

    async def add_favorite(self, owner, identifier):
        async with self.lock:
            added = await asyncio.to_thread(self.favorites.add, owner, identifier)
            if added:
                await asyncio.to_thread(self.store.seed, owner, identifier, observations(self.catalog_provider()))

    async def remove_favorite(self, owner, identifier):
        async with self.lock:
            await asyncio.to_thread(self.favorites.remove, owner, identifier)

    async def clear_favorites(self, owner):
        async with self.lock:
            await asyncio.to_thread(self.favorites.clear, owner)

    async def tick(self, bot):
        # Один получатель за проход; настройки не ждут отправки всей очереди.
        async with self.lock:
            catalog = self.catalog_provider()
            if catalog is None:
                return
            await asyncio.to_thread(self.store.sync, observations(catalog))
            events = await asyncio.to_thread(self.store.claim)
            if not events:
                return
            latest = self.catalog_provider()
            if latest is None:
                await asyncio.to_thread(self.store.retry, events, 10)
                return
            current = observations(latest)
            ready = []
            for event in events:
                payload = delivery(event, current.get(event["product_key"]))
                if payload is not None and await asyncio.to_thread(self.store.active, event):
                    ready.append(payload)
                else:
                    await asyncio.to_thread(self.store.finish, [event], "cancelled")
            if not ready:
                return
            text, keyboard = notification_message(ready)
            try:
                await bot.send_message(ready[0]["user_id"], text, parse_mode=None, reply_markup=keyboard,
                                       link_preview_options=LinkPreviewOptions(is_disabled=True), request_timeout=15)
            except TelegramForbiddenError:
                # Бот заблокирован: отключаем рассылку, избранное сохраняем.
                await asyncio.to_thread(self.store.set_enabled, ready[0]["user_id"], False)
                await asyncio.to_thread(self.store.finish, ready, "failed")
            except TelegramRetryAfter as error:
                await asyncio.to_thread(self.store.retry, ready, error.retry_after + 1)
            except TelegramBadRequest:
                await asyncio.to_thread(self.store.finish, ready, "failed")
                logger.warning("Favorite notification rejected: TelegramBadRequest")
            except Exception as error:
                # При таймауте сообщение могло дойти: повтор той же отправки исключён.
                await asyncio.to_thread(self.store.finish, ready, "uncertain")
                logger.warning("Favorite notification delivery uncertain: %s", type(error).__name__)
            else:
                await asyncio.to_thread(self.store.finish, ready, "sent")

    async def run(self, bot, interval=10):
        while True:
            try:
                await self.tick(bot)
            except Exception:
                logger.exception("Favorite notification worker failed")
            await asyncio.sleep(interval)
