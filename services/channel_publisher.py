"""Ручная публикация порциями. Сетевые отправки никогда не повторяются вслепую."""
import asyncio
import hashlib
import logging
import json
import uuid
from datetime import datetime, timezone

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InputMediaPhoto, LinkPreviewOptions

from services.publication_media import (
    download_photos, format_channel_product, photo_urls, price, publication_plan, split_text,
)
from services.publication_sheets import STATUS, normalized, product_id, destinations

logger = logging.getLogger(__name__)


class ChannelPublisher:
    def __init__(self, sheets, store, admin_ids, batch_size=1, downloader=download_photos):
        if batch_size < 1:
            raise ValueError("PUBLICATION_BATCH_SIZE должен быть положительным")
        self.sheets, self.store = sheets, store
        # Поддерживаем прежние вызовы конструктора с одним числовым ID.
        self.admin_ids = list(dict.fromkeys([admin_ids] if isinstance(admin_ids, int) else admin_ids))
        if not self.admin_ids or any(type(identifier) is not int or identifier <= 0 for identifier in self.admin_ids):
            raise ValueError("Нужен непустой список ID администраторов")
        self.batch_size = batch_size
        self.downloader = downloader
        self.lock = asyncio.Lock()

    def notice(self, key, text):
        for index, chunk in enumerate(split_text(text)):
            self.store.notice(f"{key}:{index}", chunk, self.admin_ids)

    async def update_published_price(self, bot, identifier, previous, updated):
        """Update the price line in each stored publication without reposting media."""
        job = self.store.job(identifier)
        if not job:
            return False
        if not job["complete"]:
            raise ValueError("Публикация товара не завершена; цену в канале обновить нельзя.")
        old_line = "✅ Цена: " + price(previous.get("Цена", ""))
        new_line = "✅ Цена: " + price(updated.get("Цена", ""))
        changed = 0
        payload = job["payload"]
        for channel in payload["channels"]:
            channel_id = channel["id"]
            for index, operation in enumerate(payload["plan"]):
                step = self.store.step(identifier, channel_id, index)
                if not step or step["state"] != "sent" or not step["messages"]:
                    continue
                if operation.get("caption") and old_line in operation["caption"]:
                    await bot.edit_message_caption(
                        chat_id=channel_id, message_id=step["messages"][0],
                        caption=operation["caption"].replace(old_line, new_line, 1), parse_mode=None,
                    )
                    operation["caption"] = operation["caption"].replace(old_line, new_line, 1)
                    changed += 1
                    self.store.update_payload(identifier, payload)
                elif operation.get("kind") == "text" and old_line in operation["text"]:
                    await bot.edit_message_text(
                        chat_id=channel_id, message_id=step["messages"][0],
                        text=operation["text"].replace(old_line, new_line, 1), parse_mode=None,
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
                    operation["text"] = operation["text"].replace(old_line, new_line, 1)
                    changed += 1
                    self.store.update_payload(identifier, payload)
        if not changed:
            raise ValueError("Не найдена строка цены в сохранённой публикации товара.")
        return True

    async def flush_notices(self, bot):
        unavailable = set()
        for notice in self.store.notices():
            for recipient in self.store.pending_recipients(notice["id"], self.admin_ids):
                if recipient in unavailable:
                    continue
                try:
                    await bot.send_message(recipient, notice["text"], parse_mode=None,
                                           link_preview_options=LinkPreviewOptions(is_disabled=True))
                    self.store.recipient_sent(notice["id"], recipient)
                except Exception as error:
                    unavailable.add(recipient)
                    logger.warning("Уведомление администратору отложено: %s", type(error).__name__)
            if not self.store.pending_recipients(notice["id"], self.admin_ids):
                self.store.notice_sent(notice["id"])

    async def retry_notifications(self, bot):
        """Фоновый повтор только уведомлений; товары автоматически не отправляются."""
        while True:
            try:
                if not self.lock.locked():
                    async with self.lock:
                        with self.store.exclusive():
                            await self.flush_notices(bot)
            except Exception as error:
                logger.warning("Повтор уведомлений: %s", type(error).__name__)
            await asyncio.sleep(60)

    async def resolve_channels(self, bot, references):
        channels = []
        for reference in references:
            chat = await bot.get_chat(reference)
            if chat.type != "channel":
                raise ValueError("Адрес назначения не является каналом")
            member = await bot.get_chat_member(chat.id, bot.id)
            if member.status != "creator" and not (
                member.status == "administrator" and getattr(member, "can_post_messages", False)
            ):
                raise ValueError(f"У бота нет права публикации в канале {chat.id}")
            if not any(channel["id"] == chat.id for channel in channels):
                channels.append({"id": chat.id, "title": chat.title or str(chat.id)})
        return channels

    async def preview(self, bot):
        products, routes = await asyncio.to_thread(self.sheets.read)
        selected = [p for p in products if normalized(p.get(STATUS)) == "опубликовать"][:self.batch_size]
        if not selected:
            return "Нет товаров со статусом «опубликовать»."
        lines = ["Предпросмотр порции (без отправки):"]
        for product in selected:
            identifier = product_id(product)
            if not identifier or sum(product_id(p) == identifier for p in products) != 1:
                raise ValueError(f"ID #{identifier or '(пустой)'}: отсутствует или повторяется")
            job = self.store.job(identifier)
            if job:
                channels = job["payload"]["channels"]
                count = len(job["payload"]["photos"])
            else:
                format_channel_product(product)
                channels = await self.resolve_channels(bot, destinations(product, routes))
                count = len(photo_urls(product))
            lines.append(f"ID: #{identifier}\nНазвание: {product.get('Название', '')}"
                         f"Фото: {count}\nКаналы: " + ", ".join(c["title"] for c in channels))
        return "\n\n".join(lines)

    @staticmethod
    def _fingerprint(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def republish_draft(self, token, owner):
        draft = self.store.republish_draft(token)
        # Подтверждения без owner созданы до поддержки нескольких администраторов.
        if owner not in self.admin_ids or draft.get("owner", 69279612) != owner:
            raise ValueError("Это подтверждение принадлежит другому администратору")
        return draft

    async def prepare_republish(self, bot, identifier, owner=None):
        owner = self.admin_ids[0] if owner is None else owner
        if owner not in self.admin_ids:
            raise ValueError("Доступно только администратору")
        job = self.store.job(identifier)
        if not job:
            raise ValueError("В истории нет публикации этого ID. Для первой отправки используйте /publish.")
        if not job["complete"]:
            raise ValueError("Есть незавершённое задание. Сначала продолжите его через /publish.")
        products, routes = await asyncio.to_thread(self.sheets.read)
        matches = [p for p in products if product_id(p) == identifier]
        if len(matches) != 1:
            raise ValueError("Товар не найден или ID повторяется")
        product = matches[0]
        if normalized(product.get(STATUS)) not in ("опубликовать", "опубликовано"):
            raise ValueError("Повтор запрещён текущим статусом товара. Установите «опубликовать» в таблице.")
        text = format_channel_product(product)
        urls = photo_urls(product)
        channels = await self.resolve_channels(bot, destinations(product, routes))
        draft = {"owner": owner, "identifier": identifier, "product": self._fingerprint(product),
                 "previous_job": self._fingerprint(job), "channels": channels,
                 "text": text, "photos": urls, "selection": None}
        token = self.store.create_republish_draft(draft)
        return token, draft

    async def confirm_republish(self, bot, token, selection, owner=None):
        owner = self.admin_ids[0] if owner is None else owner
        if self.lock.locked():
            raise ValueError("Дождитесь завершения текущей операции и повторите подтверждение")
        async with self.lock:
            with self.store.exclusive():
                draft = self.republish_draft(token, owner)
                if draft["selection"] is None or draft["selection"] != selection:
                    raise ValueError("Выбор канала изменился. Используйте последнее подтверждение.")
                identifier = draft["identifier"]
                job = self.store.job(identifier)
                if not job or not job["complete"] or self._fingerprint(job) != draft["previous_job"]:
                    raise ValueError("История товара изменилась. Выполните /republish заново.")
                products, routes = await asyncio.to_thread(self.sheets.read)
                matches = [p for p in products if product_id(p) == identifier]
                if len(matches) != 1 or self._fingerprint(matches[0]) != draft["product"]:
                    raise ValueError("Данные товара изменились. Выполните /republish заново для нового предпросмотра.")
                product = matches[0]
                channels = draft["channels"] if selection == "all" else [draft["channels"][int(selection)]]
                current_channels = await self.resolve_channels(bot, destinations(product, routes))
                current_ids = {channel["id"] for channel in current_channels}
                expected_ids = {channel["id"] for channel in draft["channels"]}
                if current_ids != expected_ids:
                    raise ValueError("Настройки каналов изменились. Выполните /republish заново.")
                photos = await self.downloader(draft["photos"])
                # Проверяем разрешение ещё раз после загрузки фото, до замены завершённого задания.
                current = await asyncio.to_thread(self.sheets.current, identifier)
                if self._fingerprint(current) != draft["product"]:
                    raise ValueError("Данные товара изменились при подготовке. Выполните /republish заново.")
                payload = {"name": product["Название"], "photos": draft["photos"], "channels": channels,
                           "hashes": [hashlib.sha256(p).hexdigest() for p in photos],
                           "plan": publication_plan(draft["text"], len(photos)),
                           "republish": True, "run_id": uuid.uuid4().hex,
                           "cleanup": self._previous_messages(
                               identifier, job, job["payload"]["channels"] if selection == "all" else channels)}
                self.store.replace_for_republish(identifier, payload, token)
                try:
                    await self._product(bot, identifier, product, routes, photos=photos)
                except Exception as error:
                    reason = self._reason(error)
                    self.notice(f"republish-error:{payload['run_id']}",
                                f"❌ Повторная публикация ID #{identifier} остановлена\n{reason}\nПродолжение: /publish")
                    await self.flush_notices(bot)
                    return f"Повтор ID #{identifier} остановлен: {reason}. Для продолжения — /publish."
                await self.flush_notices(bot)
                return f"Товар #{identifier} опубликован повторно. Ссылки направлены администратору."

    async def publish(self, bot, identifier=None):
        if self.lock.locked():
            return "Публикация уже выполняется. Дождитесь результата."
        async with self.lock:
            try:
                with self.store.exclusive():
                    await self.flush_notices(bot)
                    return await self._publish_locked(bot, identifier)
            except Exception as error:
                reason = self._reason(error)
                self.notice("setup:" + hashlib.sha256(reason.encode()).hexdigest(),
                            "❌ Публикация не выполнена\n" + reason)
                await self.flush_notices(bot)
                return "Публикация остановлена: " + reason

    @staticmethod
    def _reason(error):
        if isinstance(error, (ValueError, RuntimeError, FileNotFoundError)):
            return str(error)
        if isinstance(error, TelegramRetryAfter):
            return f"Telegram ограничил частоту запросов. Повторите через {error.retry_after} сек."
        if isinstance(error, TelegramForbiddenError):
            return "Telegram запретил отправку: проверьте права бота."
        if isinstance(error, TelegramBadRequest):
            return "Telegram отклонил запрос: проверьте канал, права и файлы."
        return type(error).__name__ + ": ошибка подключения или обработки запроса"

    async def publish_id(self, bot, identifier):
        """Та же публикация, но выбор ограничен одним ID."""
        identifier = str(identifier).strip()
        if not identifier:
            return "Укажите ID товара: /publish_id M0001"
        return await self.publish(bot, identifier)

    async def _publish_locked(self, bot, target_id=None):
        products, routes = await asyncio.to_thread(self.sheets.read)
        if target_id is not None:
            matches = [p for p in products if product_id(p) == target_id]
            if len(matches) != 1:
                raise ValueError(f"ID #{target_id}: товар отсутствует или ID повторяется")
            job = self.store.job(target_id)
            if job and job["complete"]:
                return f"Товар #{target_id} уже опубликован. Для повторной публикации — /republish {target_id}."
            can_finish = job and self._all_sent(target_id, job["payload"])
            republish = job and job["payload"].get("republish")
            allowed = ("опубликовать", "опубликовано") if republish else ("опубликовать",)
            if not can_finish and normalized(matches[0].get(STATUS)) not in allowed:
                raise ValueError(f"ID #{target_id}: установите статус «Опубликовать» в поле «{STATUS}».")
        # Сначала завершаем запись статуса уже отправленных товаров, даже если строку убрали.
        recovery = []
        for identifier in self.store.pending():
            if target_id is not None and identifier != target_id:
                continue
            payload = self.store.job(identifier)["payload"]
            current = next((p for p in products if product_id(p) == identifier), None)
            if self._all_sent(identifier, payload) or (
                payload.get("republish") and current and
                normalized(current.get(STATUS)) in ("опубликовать", "опубликовано")
            ):
                recovery.append(identifier)
        selected = []
        for identifier in recovery:
            selected.append((identifier, None))
        for product in products:
            identifier = product_id(product)
            if target_id is not None and identifier != target_id:
                continue
            if normalized(product.get(STATUS)) == "опубликовать" and identifier not in recovery:
                selected.append((identifier, product))
        if not selected:
            return "Нет товаров со статусом «опубликовать»."
        completed = 0
        for identifier, product in selected[:self.batch_size]:
            try:
                if product is not None and (not identifier or sum(product_id(p) == identifier for p in products) != 1):
                    raise ValueError("ID отсутствует или повторяется в таблице")
                await self._product(bot, identifier, product, routes)
                completed += 1
            except Exception as error:
                reason = self._reason(error)
                digest = hashlib.sha256(reason.encode()).hexdigest()
                job = self.store.job(identifier)
                title = ("Товар отправлен, но завершение учёта не выполнено" if job and
                         self._all_sent(identifier, job["payload"]) else "Товар не опубликован полностью")
                self.notice(f"error:{identifier}:{digest}",
                            f"❌ {title}\nID: #{identifier or '(пустой)'}\nОшибка: {reason}")
                await self.flush_notices(bot)
                return f"Остановлено на ID #{identifier or '(пустой)'}: {reason}"
        await self.flush_notices(bot)
        return f"Обработано товаров: {completed}. Ссылки направлены администратору или сохранены для повторной доставки."

    async def resolve(self, identifier, channel_id, part, result):
        """Администратор подтверждает результат после проверки канала; ничего не отправляем."""
        if self.lock.locked():
            raise ValueError("Дождитесь завершения текущей операции")
        async with self.lock:
            with self.store.exclusive():
                job = self.store.job(identifier)
                index = part - 1
                if not job or not 0 <= index < len(job["payload"]["plan"]):
                    raise ValueError("Задание или часть не найдены")
                if channel_id not in [c["id"] for c in job["payload"]["channels"]]:
                    raise ValueError("Канал не входит в это задание")
                step = self.store.step(identifier, channel_id, index)
                if not step or step["state"] != "sending":
                    raise ValueError("Эта часть не требует подтверждения результата")
                if result == "absent":
                    self.store.set_step(identifier, channel_id, index, "pending")
                else:
                    ids = [int(value) for value in result.split(",")]
                    operation = job["payload"]["plan"][index]
                    expected = operation["end"] - operation["start"] if operation["kind"] == "photos" else 1
                    if len(ids) != expected or len(set(ids)) != len(ids) or any(value <= 0 for value in ids):
                        raise ValueError(f"Укажите {expected} уникальных положительных ID сообщений этой части")
                    self.store.set_step(identifier, channel_id, index, "sent", ids)
                self.notice(f"resolved:{identifier}:{channel_id}:{part}:{result}",
                            f"Ручная проверка ID #{identifier}: канал {channel_id}, часть {part}, результат {result}.")

    def _all_sent(self, identifier, payload):
        return all((self.store.step(identifier, channel["id"], index) or {}).get("state") == "sent"
                   for channel in payload["channels"] for index in range(len(payload["plan"])))

    def _previous_messages(self, identifier, job, channels):
        result = []
        for channel in channels:
            for index in range(len(job["payload"]["plan"])):
                step = self.store.step(identifier, channel["id"], index)
                if step and step["state"] == "sent":
                    result.extend({"channel": channel["id"], "message": message,
                                   "sent_at": step.get("sent_at") or job["created_at"], "state": "pending"}
                                  for message in step["messages"])
        return result

    async def _cleanup_previous(self, bot, identifier, payload):
        if not payload.get("cleanup"):
            return
        current_ids = {(channel["id"], message) for channel in payload["channels"]
                       for index in range(len(payload["plan"]))
                       for message in self.store.step(identifier, channel["id"], index)["messages"]}
        for item in payload["cleanup"]:
            if item["state"] != "pending":
                continue
            try:
                sent_at = datetime.fromisoformat(item["sent_at"]).replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - sent_at).total_seconds()
            except (TypeError, ValueError):
                age = 48 * 3600
            if (item["channel"], item["message"]) in current_ids or not 0 <= age < 48 * 3600:
                item["state"] = "manual"
            else:
                try:
                    await bot.delete_message(item["channel"], item["message"])
                    item["state"] = "deleted"
                except TelegramBadRequest as error:
                    item["state"] = "deleted" if "message to delete not found" in error.message.lower() else "manual"
                except TelegramForbiddenError:
                    item["state"] = "manual"
                except Exception as error:
                    self.store.update_payload(identifier, payload)
                    raise ValueError("Новая публикация отправлена, но удаление старой не завершено. "
                                     "Повторите /publish для продолжения без повторной отправки.") from error
            self.store.update_payload(identifier, payload)
        deleted = sum(item["state"] == "deleted" for item in payload["cleanup"])
        manual = [item for item in payload["cleanup"] if item["state"] == "manual"]
        text = f"ID #{identifier}: старых сообщений удалено: {deleted}."
        if manual:
            text += (f"\nОсталось для ручного удаления: {len(manual)} "
                     "(возраст от 48 часов, неизвестная дата или нет права удаления).\n")
            text += "\n".join(dict.fromkeys(
                f"https://t.me/c/{str(item['channel'])[4:]}/{item['message']}" for item in manual))
        self.notice("cleanup:" + payload["run_id"], text)

    async def _product(self, bot, identifier, product, routes, photos=None):
        job = self.store.job(identifier)
        if job is None:
            text = format_channel_product(product)
            urls = photo_urls(product)
            channels = await self.resolve_channels(bot, destinations(product, routes))
            photos = await self.downloader(urls)
            payload = {"name": product["Название"], "photos": urls, "channels": channels,
                       "hashes": [hashlib.sha256(p).hexdigest() for p in photos],
                       "plan": publication_plan(text, len(urls))}
            self.store.save_job(identifier, payload)
        else:
            payload = job["payload"]

        if not self._all_sent(identifier, payload):
            for channel in payload["channels"]:
                for index in range(len(payload["plan"])):
                    step = self.store.step(identifier, channel["id"], index)
                    if step and step["state"] == "sending":
                        raise ValueError(f"Результат отправки неизвестен. Нужна ручная проверка: канал {channel['id']}, часть {index + 1}.")
            # Проверяем все каналы и все фото до первой/возобновлённой отправки.
            await self.resolve_channels(bot, [c["id"] for c in payload["channels"]])
            if photos is None:
                photos = await self.downloader(payload["photos"])
                if [hashlib.sha256(p).hexdigest() for p in photos] != payload["hashes"]:
                    raise ValueError("Фото изменились после создания задания. Нужна ручная проверка.")
            for channel in payload["channels"]:
                for index, operation in enumerate(payload["plan"]):
                    if (self.store.step(identifier, channel["id"], index) or {}).get("state") == "sent":
                        continue
                    current = await asyncio.to_thread(self.sheets.current, identifier)
                    allowed = ("опубликовать", "опубликовано") if payload.get("republish") else ("опубликовать",)
                    if normalized(current.get(STATUS)) not in allowed:
                        raise ValueError("Отправка остановлена: текущий статус товара не разрешает публикацию")
                    self.store.set_step(identifier, channel["id"], index, "sending")
                    try:
                        messages = await self._send(bot, channel["id"], operation, photos)
                    except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter):
                        self.store.set_step(identifier, channel["id"], index, "pending")
                        raise
                    except Exception:
                        # sending сохраняется при тайм-ауте, разрыве связи и падении процесса.
                        raise ValueError(f"Результат отправки неизвестен. Проверьте канал {channel['id']}, часть {index + 1}; автоматический повтор запрещён.") from None
                    self.store.set_step(identifier, channel["id"], index, "sent",
                                        [message.message_id for message in messages])

        links, publication_links = [], []
        for channel in payload["channels"]:
            links.append(channel["title"] + ":")
            message_id = self.store.step(identifier, channel["id"], 0)["messages"][0]
            link = f"https://t.me/c/{str(channel['id'])[4:]}/{message_id}"
            links.append(link)
            publication_links.append(link)
        notice_id = identifier + (":" + payload["run_id"] if payload.get("run_id") else "")
        self.notice("success:" + notice_id,
                    f"✅ Товар опубликован\nНазвание: {payload['name']}\nID: #{identifier}\n\n" + "\n".join(links))
        # Ссылки доставляются даже если Google временно недоступен для записи статуса.
        await self.flush_notices(bot)
        updated = await asyncio.to_thread(self.sheets.mark_published, identifier, publication_links)
        if not updated:
            self.notice("status:" + notice_id,
                        f"ID: #{identifier}\nТовар отправлен, но статус в таблице изменён вручную и сохранён без перезаписи.")
        # Старые сообщения удаляем только после отправки всех новых частей и записи ссылок.
        await self._cleanup_previous(bot, identifier, payload)
        self.store.finish(identifier)

    @staticmethod
    async def _send(bot, channel_id, operation, photos):
        from aiogram.types import InputMediaVideo
        from services.product_media import is_video
        if operation["kind"] == "text":
            return [await bot.send_message(channel_id, operation["text"], parse_mode=None,
                                           link_preview_options=LinkPreviewOptions(is_disabled=True))]
        videos = [is_video(photos[i]) for i in range(operation["start"], operation["end"])]
        selected = [BufferedInputFile(photos[i], filename=f"media_{i + 1}.{'mp4' if is_video(photos[i]) else 'jpg'}")
                    for i in range(operation["start"], operation["end"])]
        if len(selected) == 1:
            if videos[0]:
                return [await bot.send_video(channel_id, selected[0], caption=operation["caption"], parse_mode=None)]
            return [await bot.send_photo(channel_id, selected[0], caption=operation["caption"], parse_mode=None)]
        return await bot.send_media_group(channel_id, media=[
            (InputMediaVideo if videos[i] else InputMediaPhoto)(media=photo, caption=operation["caption"] if i == 0 else None, parse_mode=None)
            for i, photo in enumerate(selected)
        ])
