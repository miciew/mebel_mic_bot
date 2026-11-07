import asyncio
import copy
import io
import json
import re
import tempfile
import sqlite3
from datetime import datetime, timezone
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from aiogram.types import Message

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendPhoto
from PIL import Image

from config import ADMIN_ID
from handlers.publications import (publish, publish_by_id, republish, republish_callback,
                                   publication_links_callback, show_publication_links, publication_keyboard)
from services.channel_publisher import ChannelPublisher
from services.publication_media import format_channel_product, publication_plan, split_text, validate_image, photo_urls, price
from services.publication_sheets import (STATUS, PUBLICATION_LINK, PublicationSheets, channel_reference, destinations,
                                        normalized, product_id, records, routes_from_values)
from services.publication_store import PublicationStore


def product(identifier="125", **fields):
    return {"ID": identifier, "Название": "Аделина", "Категория": "Спальня", "Подкатегория": "Спальный гарнитур",
            "Описание": "Полное описание", "Цена": "120.000 ₽", "Фото": "https://example.test/a.jpg",
            "Показывать": "Нет", STATUS: "опубликовать", PUBLICATION_LINK: "", **fields}


class FakeSheets:
    def __init__(self, products):
        self.products = products
        self.routes = [({"спальня"}, "https://t.me/channel_one")]
        self.mark_calls = 0
        self.fail_mark = False
        self.fail_after_mark = False

    def read(self):
        return copy.deepcopy(self.products), self.routes

    def current(self, identifier):
        return copy.deepcopy(next(p for p in self.products if product_id(p) == identifier))

    def mark_published(self, identifier, links):
        self.mark_calls += 1
        if self.fail_mark:
            raise RuntimeError("Google Sheets временно недоступен")
        for p in self.products:
            if product_id(p) == identifier:
                p[PUBLICATION_LINK] = "\n".join(dict.fromkeys([*p[PUBLICATION_LINK].splitlines(), *links]))
                if normalized(p[STATUS]) not in ("опубликовать", "опубликовано"):
                    return False
                p[STATUS] = "Опубликовано"
                if self.fail_after_mark:
                    raise TimeoutError("Ответ Sheets потерян после записи")
                return True
        raise ValueError("ID отсутствует")


class FormattingAndRoutingTests(unittest.TestCase):
    def test_exact_template_and_optional_type(self):
        self.assertEqual(format_channel_product(product()),
                         "Название: Аделина\n\nID: #125\nТип: #Спальный_гарнитур\n\nПолное описание\n\n✅ Цена: 120 000 руб"
                         "\n\n_________________________________\n\n"
                         "Для заказа пришлите нам ссылку / скрин / ID на товар в ватсап:\n\n"
                         "➖ https://wa.me/+79270677177\n➖ https://wa.me/+79270677177\n\n"
                         "➖ https://wa.me/+79899150101\n➖ https://wa.me/+79899150101\n\n"
                         "➖ https://wa.me/ +79280851031\n➖ https://wa.me/ +79280851031")
        self.assertNotIn("Тип:", format_channel_product(product(Подкатегория="")))

    def test_sheet_currency_format(self):
        for value in ("р.150\u00a0000", "150,000.00", "150.000,00", "150 000 ₽"):
            self.assertEqual(price(value), "150 000 руб")

    def test_multiple_categories_same_channel_and_duplicate_headers(self):
        routes = routes_from_values([
            ["Категории", "Подкатегория", "Категории", "Ссылки на каналы"],
            ["Диван", "Прямой", "Стол, Стул", "https://t.me/tables"],
            ["Кухня", "", "СТОЛ", "@tables"],
        ])
        for category in ("стол", "СТУЛ"):
            self.assertEqual(destinations(product(Категория=category), routes), ["@tables"])
        with self.assertRaises(ValueError):
            destinations(product(Категория="Столик"), routes)

    def test_channel_references(self):
        self.assertEqual(channel_reference("https://t.me/c/1414861442/"), -1001414861442)
        self.assertEqual(channel_reference("https://t.me/MyChannel/"), "@mychannel")
        for link in ("https://t.me/+invite", "https://example.com/a", "https://t.me/channel/12"):
            with self.assertRaises(ValueError):
                channel_reference(link)

    def test_no_show_filter_and_ids_as_strings(self):
        rows = records([["ID", "Показывать", STATUS], ["001", "Нет", "опубликовать"]])
        self.assertEqual(rows[0]["ID"], "001")
        self.assertEqual(len(rows), 1)

    def test_full_text_and_all_photos(self):
        text = "🛏" * 5000
        plan = publication_plan(text, 21)
        groups = [p for p in plan if p["kind"] == "photos"]
        self.assertEqual([(p["start"], p["end"]) for p in groups], [(0, 10), (10, 20), (20, 21)])
        self.assertEqual("".join(p["text"] for p in plan if p["kind"] == "text"), text)
        self.assertTrue(all(len(p.encode("utf-16-le")) // 2 <= 4000 for p in split_text(text)))

    def test_photo_validation(self):
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20)).save(buffer, format="JPEG")
        validate_image(buffer.getvalue())
        with self.assertRaises(ValueError):
            validate_image(b"<html>not an image</html>")
        with self.assertRaises(ValueError):
            photo_urls(product(Фото=""))
        self.assertIn("raw=1", photo_urls(product(Фото="https://www.dropbox.com/scl/fi/id/a.jpg?rlkey=abc&dl=0"))[0])

    def test_mark_by_current_id_after_sort(self):
        sheets = PublicationSheets("https://docs.google.com/spreadsheets/d/example/export?gid=0", "unused")
        sheets.title = "Товары"
        sheets._values = Mock(return_value=[["ID", STATUS, PUBLICATION_LINK], ["other", "опубликовать"], ["125", "опубликовать"]])
        sheets._request = Mock(return_value={})
        self.assertTrue(sheets.mark_published("125", ["https://t.me/c/123/10"]))
        self.assertEqual(sheets._request.call_args.args, ("POST", "/values:batchUpdate"))
        data = sheets._request.call_args.kwargs["json"]
        self.assertEqual(data, {"valueInputOption": "RAW", "data": [
            {"range": "'Товары'!C3", "values": [["https://t.me/c/123/10"]]},
            {"range": "'Товары'!B3", "values": [["Опубликовано"]]},
        ]})


class PublicationSheetsLinkTests(unittest.TestCase):
    def test_legacy_store_migration_preserves_message_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE steps (product_id TEXT, channel_id INTEGER, step INTEGER, "
                           "state TEXT, messages TEXT, PRIMARY KEY(product_id,channel_id,step))")
                db.execute("INSERT INTO steps VALUES ('125',-100123,0,'sent','[10,11]')")
            db.close()
            store = PublicationStore(path)
            self.assertEqual(store.step("125", -100123, 0)["messages"], [10, 11])
            self.assertIsNone(store.step("125", -100123, 0)["sent_at"])
            store.set_step("125", -100123, 1, "sending")
            sent_at = store.step("125", -100123, 1)["sent_at"]
            store.set_step("125", -100123, 1, "sent", [20])
            self.assertEqual(store.step("125", -100123, 1)["sent_at"], sent_at)
            self.assertIsNotNone(sent_at)

    def test_remove_one_link_preserves_newly_appended_links_and_other_cells(self):
        old = "https://t.me/c/123/2"
        self.sheets.mark_published("125", self.links)
        before = copy.deepcopy(self.values)
        self.sheets.remove_publication_link("125", old)
        expected = copy.deepcopy(before)
        expected[2][1] = "\n".join(self.links)
        self.assertEqual(self.values, expected)
        self.assertEqual(self.sheets._request.call_args.kwargs["json"]["data"], [
            {"range": "'Товары'!B3", "values": [["\n".join(self.links)]]}])
        self.sheets._request.reset_mock()
        self.sheets.remove_publication_link("125", old)
        self.sheets._request.assert_not_called()
        self.sheets.remove_publication_link("125", self.links[0])
        self.sheets.remove_publication_link("125", self.links[1])
        self.assertEqual(self.values[2][1], "")

    def setUp(self):
        self.values = [["Название", PUBLICATION_LINK, STATUS, "ID", "Цена", "Комментарий"],
                       ["Другой", "https://t.me/c/123/1", "опубликовать", "other", "100", "Сохранить"],
                       ["Товар", "https://t.me/c/123/2", "опубликовать", "125", "200", "Не менять"]]
        self.sheets = PublicationSheets("https://docs.google.com/spreadsheets/d/example/export?gid=0", "unused")
        self.sheets.title = "Товары"
        self.sheets._values = Mock(side_effect=lambda title: copy.deepcopy(self.values) if title == "Товары" else
                                   [["Категории", "Ссылки на каналы"], ["спальня", "@channel_one"]])

        def write(method, suffix, **kwargs):
            self.assertEqual((method, suffix), ("POST", "/values:batchUpdate"))
            self.assertEqual(kwargs["json"]["valueInputOption"], "RAW")
            for item in kwargs["json"]["data"]:
                match = re.search(r"!([A-Z]+)(\d+)$", item["range"])
                column = 0
                for letter in match[1]:
                    column = column * 26 + ord(letter) - 64
                self.values[int(match[2]) - 1][column - 1] = item["values"][0][0]
            return {}

        self.sheets._request = Mock(side_effect=write)
        self.links = ["https://t.me/c/123/10", "https://t.me/c/456/20"]

    def test_only_link_and_status_cells_change_after_rows_are_reordered(self):
        self.values[1], self.values[2] = self.values[2], self.values[1]
        before = copy.deepcopy(self.values)
        self.assertTrue(self.sheets.mark_published("125", self.links))
        expected = copy.deepcopy(before)
        expected[1][1:3] = ["\n".join([before[1][1], *self.links]), "Опубликовано"]
        self.assertEqual(self.values, expected)
        self.assertEqual(self.sheets._request.call_count, 1)

    def test_retry_after_applied_write_is_idempotent(self):
        writer = self.sheets._request.side_effect
        def lost_response(*args, **kwargs):
            writer(*args, **kwargs)
            raise TimeoutError("Response lost")
        self.sheets._request.side_effect = lost_response
        with self.assertRaises(TimeoutError):
            self.sheets.mark_published("125", self.links)
        self.sheets._request.reset_mock(side_effect=True)
        self.assertTrue(self.sheets.mark_published("125", self.links))
        self.sheets._request.assert_not_called()

    def test_republish_updates_link_even_when_status_is_already_published(self):
        self.values[2][2] = "Опубликовано"
        self.assertTrue(self.sheets.mark_published("125", self.links))
        self.assertEqual(self.values[2][1], "\n".join(["https://t.me/c/123/2", *self.links]))
        self.assertEqual(len(self.sheets._request.call_args.kwargs["json"]["data"]), 1)

    def test_manual_cancellation_is_preserved_but_sent_links_are_recorded(self):
        self.values[2][2] = "не публиковать"
        self.assertFalse(self.sheets.mark_published("125", self.links))
        self.assertEqual(self.values[2][1:3], ["\n".join(["https://t.me/c/123/2", *self.links]), "не публиковать"])

    def test_missing_column_duplicate_or_missing_id_never_writes(self):
        original = copy.deepcopy(self.values)
        self.values[0][1] = "Не та колонка"
        with self.assertRaises(ValueError):
            self.sheets.read()
        with self.assertRaises(ValueError):
            self.sheets.mark_published("125", self.links)
        self.values = copy.deepcopy(original)
        self.values[1][3] = "125"
        with self.assertRaises(ValueError):
            self.sheets.mark_published("125", self.links)
        self.values = original
        with self.assertRaises(ValueError):
            self.sheets.mark_published("missing", self.links)
        self.sheets._request.assert_not_called()

    def test_column_beyond_z_and_duplicate_urls(self):
        self.values = [["ID", STATUS] + [f"Поле {i}" for i in range(24)] + [PUBLICATION_LINK],
                       ["125", "опубликовать"] + ["Сохранить"] * 24 + [""]]
        self.assertTrue(self.sheets.mark_published("125", [*self.links, self.links[0]]))
        self.assertEqual(self.values[1][-1], "\n".join(self.links))
        self.assertEqual(self.sheets._request.call_args.kwargs["json"]["data"][0]["range"], "'Товары'!AA2")


class PublisherTests(unittest.IsolatedAsyncioTestCase):
    async def test_exactly_48_hours_is_not_deleted(self):
        await self.publisher.publish_id(self.bot, "125")
        with self.store.connect() as db:
            db.execute("UPDATE steps SET sent_at='2026-11-04 12:00:00'")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        with patch("services.channel_publisher.datetime") as clock:
            clock.fromisoformat.side_effect = datetime.fromisoformat
            clock.now.return_value = datetime(2026, 11, 6, 12, tzinfo=timezone.utc)
            await self.publisher.confirm_republish(self.bot, token, "all")
        self.bot.delete_message.assert_not_awaited()

    async def test_changed_channel_route_deletes_previous_channel_post_after_success(self):
        await self.publisher.publish_id(self.bot, "125")
        self.sheets.routes = [({"спальня"}, "@channel_two")]
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        token, _ = await self.prepare_repeat("all")
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.bot.delete_message.assert_awaited_once_with(-100123, 10)
        self.assertIn("https://t.me/c/456/777", self.sheets.products[0][PUBLICATION_LINK])

    async def test_delete_without_permission_reports_manual_removal_and_keeps_new_post(self):
        await self.publisher.publish_id(self.bot, "125")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        self.bot.delete_message.side_effect = TelegramBadRequest(
            method=SendPhoto(chat_id=1, photo="x"), message="Bad Request: message can't be deleted")
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.store.job("125")["payload"]["cleanup"][0]["state"], "manual")

    async def test_republish_deletes_all_old_album_and_text_only_after_new_links_saved(self):
        self.sheets.products[0].update(Фото="https://example.test/a.jpg\nhttps://example.test/b.jpg",
                                       Описание="x" * 5000)
        await self.publisher.publish_id(self.bot, "125")
        self.sheets.products[0].update(Фото="https://example.test/new.jpg", Описание="Новое")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        token, _ = await self.prepare_repeat("all")

        async def delete(channel, message):
            self.assertIn("/777", self.sheets.products[0][PUBLICATION_LINK])
            self.assertTrue(self.publisher._all_sent("125", self.store.job("125")["payload"]))
            return True

        self.bot.delete_message.side_effect = delete
        await self.publisher.confirm_republish(self.bot, token, "all")
        deleted = {call.args for call in self.bot.delete_message.await_args_list}
        self.assertEqual(deleted, {(-100123, 20), (-100123, 21), (-100123, 99)})
        self.assertTrue(self.store.job("125")["complete"])

    async def test_older_than_48_hours_is_left_for_manual_removal(self):
        await self.publisher.publish_id(self.bot, "125")
        with self.store.connect() as db:
            db.execute("UPDATE steps SET sent_at=datetime('now','-49 hours')")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.bot.delete_message.assert_not_awaited()
        self.assertTrue(self.store.job("125")["complete"])
        self.assertTrue(any("ручного удаления" in call.args[1] for call in self.bot.send_message.call_args_list))

    async def test_failed_republication_never_deletes_old_messages(self):
        await self.publisher.publish_id(self.bot, "125")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.side_effect = TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="bad")
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.bot.delete_message.assert_not_awaited()

    async def test_cleanup_timeout_resumes_without_resending_new_post(self):
        await self.publisher.publish_id(self.bot, "125")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        self.bot.delete_message.side_effect = TimeoutError()
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.assertFalse(self.store.job("125")["complete"])
        self.bot.delete_message.side_effect = None
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish_id(self.bot, "125")
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.bot.send_photo.await_count, 2)
        self.bot.delete_message.assert_awaited_with(-100123, 10)
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK],
                         "https://t.me/c/123/10\nhttps://t.me/c/123/777")

    async def test_missing_old_post_is_treated_as_already_deleted(self):
        await self.publisher.publish_id(self.bot, "125")
        token, _ = await self.prepare_repeat("all")
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        self.bot.delete_message.side_effect = TelegramBadRequest(
            method=SendPhoto(chat_id=1, photo="x"), message="Bad Request: message to delete not found")
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.store.job("125")["payload"]["cleanup"][0]["state"], "deleted")

    async def test_link_view_buttons_open_and_remove_the_exact_link_after_reorder(self):
        first, second, added = [f"https://t.me/c/123/{i}" for i in (10, 20, 30)]
        product = {"ID": "125", PUBLICATION_LINK: first + "\n" + second}
        self.sheets.current = Mock(side_effect=lambda identifier: copy.deepcopy(product))

        def remove(identifier, link):
            product[PUBLICATION_LINK] = "\n".join(x for x in product[PUBLICATION_LINK].splitlines() if x != link)

        self.sheets.remove_publication_link = Mock(side_effect=remove)
        message = Mock(spec=Message, chat=SimpleNamespace(type="private", id=ADMIN_ID), answer=AsyncMock())
        await show_publication_links(message, self.publisher, ADMIN_ID, "125")
        keyboard = message.answer.call_args.kwargs["reply_markup"]
        self.assertEqual(keyboard.inline_keyboard[0][0].url, first)
        button = keyboard.inline_keyboard[1][1].callback_data
        product[PUBLICATION_LINK] = added + "\n" + second + "\n" + first
        callback = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID), message=message,
                                   answer=AsyncMock(), data=button)
        await publication_links_callback(callback, self.publisher)
        self.sheets.remove_publication_link.assert_called_once_with("125", second)
        self.assertEqual(product[PUBLICATION_LINK], added + "\n" + first)
        self.bot.delete_message.assert_not_awaited()

    async def test_link_view_rejects_expired_foreign_and_nonprivate_buttons(self):
        token = self.store.create_link_view(ADMIN_ID, "125", ["https://t.me/c/123/10"])
        with self.assertRaises(ValueError):
            self.store.link_view(token, ADMIN_ID + 1)
        with self.store.connect() as db:
            db.execute("UPDATE publication_link_views SET expires=0")
        self.sheets.remove_publication_link = Mock()
        for chat in (SimpleNamespace(type="private", id=ADMIN_ID), SimpleNamespace(type="group", id=-10)):
            callback = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID),
                message=Mock(spec=Message, chat=chat, answer=AsyncMock()), answer=AsyncMock(),
                data=f"pl:remove:{token}:0")
            await publication_links_callback(callback, self.publisher)
        self.sheets.remove_publication_link.assert_not_called()

    async def test_media_completion_button_prepares_repeat_without_publishing(self):
        from handlers.add_media import show
        self.sheets.all_products = Mock(return_value=self.sheets.products)
        await self.publisher.publish_id(self.bot, "125")
        message = Mock(spec=Message, chat=SimpleNamespace(type="private", id=ADMIN_ID),
                       from_user=SimpleNamespace(id=ADMIN_ID), bot=self.bot, answer=AsyncMock())
        await show(message, {"stage": "complete", "identifier": "125", "media": [{"url": "new"}],
                             "total": 2, "cache_refreshed": True})
        markup = message.answer.call_args.kwargs["reply_markup"]
        data = markup.inline_keyboard[0][0].callback_data
        event = SimpleNamespace(from_user=message.from_user, message=message, bot=self.bot,
                                data=data, answer=AsyncMock())
        await republish_callback(event, self.publisher)
        self.assertIn("repub:confirm:", message.answer.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data)
        self.assertEqual(self.bot.send_photo.await_count, 1)
        self.bot.delete_message.assert_not_awaited()

    async def test_publish_id_selects_only_target_and_double_call_does_not_resend(self):
        result = await self.publisher.publish_id(self.bot, "126")
        self.assertIn("Обработано товаров: 1", result)
        self.assertEqual(self.sheets.products[0][STATUS], "опубликовать")
        self.assertEqual(self.sheets.products[1][STATUS], "Опубликовано")
        self.assertIsNone(self.store.job("125"))
        result = await self.publisher.publish_id(self.bot, "126")
        self.assertIn("уже опубликован", result)
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_publish_id_rejects_missing_duplicate_or_disabled_target(self):
        for identifier, products in (("missing", [product()]),
                                     ("125", [product(), product()]),
                                     ("125", [product(**{STATUS: "Нет"})])):
            self.sheets.products = products
            result = await self.publisher.publish_id(self.bot, identifier)
            self.assertIn("остановлена", result)
        self.bot.send_photo.assert_not_called()

    async def test_publish_id_recovers_status_without_sending_other_products(self):
        self.sheets.fail_mark = True
        await self.publisher.publish_id(self.bot, "126")
        self.sheets.fail_mark = False
        await self.publisher.publish_id(self.bot, "126")
        self.assertEqual(self.bot.send_photo.await_count, 1)
        self.assertEqual(self.sheets.products[0][STATUS], "опубликовать")
        self.assertEqual(self.sheets.products[1][STATUS], "Опубликовано")

    async def test_publish_id_unknown_delivery_keeps_existing_protection(self):
        self.bot.send_photo.side_effect = TimeoutError()
        await self.publisher.publish_id(self.bot, "126")
        result = await self.publisher.publish_id(self.bot, "126")
        self.assertIn("ручная проверка", result)
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_publish_id_command_checks_admin_and_arguments(self):
        publisher = SimpleNamespace(publish_id=AsyncMock(return_value="OK"))
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="/publish_id 126",
                                  answer=AsyncMock(), bot=self.bot)
        await publish_by_id(message, publisher)
        publisher.publish_id.assert_not_called()
        message.from_user.id = ADMIN_ID
        message.text = "/publish_id"
        await publish_by_id(message, publisher)
        publisher.publish_id.assert_not_called()
        message.text = "/publish_id 126"
        await publish_by_id(message, publisher)
        publisher.publish_id.assert_awaited_once_with(self.bot, "126")

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "queue.db"
        self.sheets = FakeSheets([product(), product("126")])
        self.store = PublicationStore(self.path)
        self.downloader = AsyncMock(side_effect=lambda urls: [b"image"] * len(urls))
        self.publisher = ChannelPublisher(self.sheets, self.store, ADMIN_ID, downloader=self.downloader)
        async def get_chat(reference):
            channel_id = reference if isinstance(reference, int) else (-100123 if reference == "@channel_one" else -100456)
            return SimpleNamespace(id=channel_id, type="channel", title=str(channel_id))
        self.bot = SimpleNamespace(
            id=123, get_chat=AsyncMock(side_effect=get_chat),
            get_chat_member=AsyncMock(return_value=SimpleNamespace(status="administrator", can_post_messages=True)),
            send_photo=AsyncMock(return_value=SimpleNamespace(message_id=10)),
            send_media_group=AsyncMock(side_effect=lambda chat_id, media: [SimpleNamespace(message_id=20 + i) for i in range(len(media))]),
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=99)),
            delete_message=AsyncMock(return_value=True),
        )

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_one_product_all_channels_hidden_item_and_admin_links(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 2)
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")
        self.assertEqual(self.sheets.products[1][STATUS], "опубликовать")
        notices = [c.args[1] for c in self.bot.send_message.call_args_list]
        self.assertTrue(any("https://t.me/c/123/10" in n and "https://t.me/c/456/10" in n for n in notices))
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "https://t.me/c/123/10\nhttps://t.me/c/456/10")

    async def test_missing_photo_stops_batch_and_reports_id(self):
        self.sheets.products[0]["Фото"] = ""
        await self.publisher.publish(self.bot)
        self.bot.send_photo.assert_not_called()
        self.assertEqual(self.sheets.mark_calls, 0)
        self.assertIn("ID: #125", self.bot.send_message.call_args.args[1])
        self.assertIn("Отсутствуют фотографии", self.bot.send_message.call_args.args[1])

    async def test_bad_photo_preflight_prevents_any_send(self):
        self.downloader.side_effect = ValueError("Фото №2: HTTP 404")
        await self.publisher.publish(self.bot)
        self.bot.send_photo.assert_not_called()
        self.bot.send_media_group.assert_not_called()

    async def test_duplicate_id_prevents_send(self):
        self.sheets.products[1]["ID"] = "125"
        result = await self.publisher.publish(self.bot)
        self.assertIn("повторяется", result)
        self.bot.send_photo.assert_not_called()

    async def test_all_channels_permissions_checked_before_send(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        self.bot.get_chat_member.side_effect = [SimpleNamespace(status="administrator", can_post_messages=True), SimpleNamespace(status="member")]
        await self.publisher.publish(self.bot)
        self.bot.send_photo.assert_not_called()

    async def test_partial_delivery_resumes_only_failed_channel(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        self.bot.send_photo.side_effect = [SimpleNamespace(message_id=10), TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="bad")]
        await self.publisher.publish(self.bot)
        self.assertEqual(self.sheets.products[0][STATUS], "опубликовать")
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "")
        self.bot.send_photo.reset_mock(side_effect=True)
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish(self.bot)
        self.bot.send_photo.assert_awaited_once()
        self.assertEqual(self.bot.send_photo.call_args.args[0], -100456)
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")

    async def test_unknown_delivery_not_retried_after_restart(self):
        self.bot.send_photo.side_effect = TimeoutError()
        await self.publisher.publish(self.bot)
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        result = await restarted.publish(self.bot)
        self.assertIn("ручная проверка", result)
        self.assertEqual(self.bot.send_photo.await_count, 1)
        self.assertEqual(self.sheets.mark_calls, 0)

    async def test_manual_resolution_records_existing_message_without_resend(self):
        self.bot.send_photo.side_effect = TimeoutError()
        await self.publisher.publish(self.bot)
        await self.publisher.resolve("125", -100123, 1, "777")
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 1)
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")

    async def test_manual_absent_resolution_allows_retry(self):
        self.bot.send_photo.side_effect = TimeoutError()
        await self.publisher.publish(self.bot)
        await self.publisher.resolve("125", -100123, 1, "absent")
        self.bot.send_photo.side_effect = None
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 2)

    async def test_status_write_failure_only_retries_status(self):
        self.sheets.fail_mark = True
        await self.publisher.publish(self.bot)
        self.assertFalse(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "")
        self.sheets.fail_mark = False
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 1)
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "https://t.me/c/123/10")

    async def test_lost_sheet_response_recovers_links_without_sending_again(self):
        self.sheets.fail_after_mark = True
        await self.publisher.publish_id(self.bot, "125")
        self.assertFalse(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "https://t.me/c/123/10")
        self.sheets.fail_after_mark = False
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish_id(self.bot, "125")
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_republish_sheet_failure_recovers_new_link_without_republishing(self):
        await self.publisher.publish_id(self.bot, "125")
        token, _ = await self.prepare_repeat()
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        self.sheets.fail_mark = True
        await self.publisher.confirm_republish(self.bot, token, "0")
        self.assertFalse(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "https://t.me/c/123/10")
        self.sheets.fail_mark = False
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish_id(self.bot, "125")
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "https://t.me/c/123/10\nhttps://t.me/c/123/777")
        self.assertEqual(self.bot.send_photo.await_count, 2)

    async def test_admin_failure_only_retries_notification(self):
        self.sheets.products = [product()]
        self.bot.send_message.side_effect = TimeoutError()
        await self.publisher.publish(self.bot)
        self.assertTrue(self.store.notices())
        self.bot.send_message.side_effect = None
        await self.publisher.publish(self.bot)
        self.assertFalse(self.store.notices())
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_reflag_does_not_republish(self):
        await self.publisher.publish(self.bot)
        self.sheets.products[0][STATUS] = "опубликовать"
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_cancel_before_send(self):
        self.sheets.current = Mock(return_value=product(**{STATUS: "не публиковать"}))
        await self.publisher.publish(self.bot)
        self.bot.send_photo.assert_not_called()

    async def test_album_and_long_text_are_one_product(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        self.sheets.products[0]["Фото"] = "\n".join(f"https://example.test/{i}.jpg" for i in range(11))
        self.sheets.products[0]["Описание"] = "x" * 5000
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_media_group.await_count, 2)
        self.assertEqual(self.bot.send_photo.await_count, 2)
        channel_texts = [c.args[1] for c in self.bot.send_message.call_args_list if c.args[0] == -100123]
        self.assertEqual("".join(channel_texts), format_channel_product(self.sheets.products[0]))
        self.assertEqual(self.sheets.products[1][STATUS], "опубликовать")
        notices = [call.args[1] for call in self.bot.send_message.call_args_list
                   if call.args[0] == ADMIN_ID and "✅ Товар опубликован" in call.args[1]]
        self.assertEqual(len(notices), 1)
        links = [line for line in notices[0].splitlines() if line.startswith("https://t.me/")]
        self.assertEqual(links, ["https://t.me/c/123/20", "https://t.me/c/456/20"])
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK], "\n".join(links))
        self.assertEqual(len(self.store.step("125", -100123, 0)["messages"]), 10)

    async def test_concurrent_command_rejected(self):
        async with self.publisher.lock:
            self.assertIn("уже выполняется", await self.publisher.publish(self.bot))
        self.bot.send_photo.assert_not_called()

    async def test_unauthorized_command(self):
        service = SimpleNamespace(publish=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID + 1), answer=AsyncMock())
        await publish(message, service)
        service.publish.assert_not_called()

    async def prepare_repeat(self, selection="0"):
        token, draft = await self.publisher.prepare_republish(self.bot, "125")
        self.store.select_republish(token, selection)
        return token, draft

    async def test_republish_fresh_data_one_channel_and_preserve_history(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        await self.publisher.publish(self.bot)
        self.sheets.products[0].update({"Цена": "99000", "Фото": "https://example.test/new.jpg", "Описание": "Новое описание"})
        self.bot.send_photo.reset_mock()
        token, draft = await self.prepare_repeat()
        self.bot.send_photo.assert_not_called()
        self.assertIn("99 000 руб", draft["text"])
        self.bot.send_photo.return_value = SimpleNamespace(message_id=777)
        await self.publisher.confirm_republish(self.bot, token, "0")
        self.bot.send_photo.assert_awaited_once()
        self.assertEqual(self.bot.send_photo.call_args.args[0], -100123)
        self.assertIn("Новое описание", self.bot.send_photo.call_args.kwargs["caption"])
        self.downloader.assert_awaited_with(["https://example.test/new.jpg"])
        with self.store.connect() as db:
            archives = db.execute("SELECT * FROM publication_history WHERE product_id='125'").fetchall()
        self.assertEqual(len(archives), 1)
        self.assertEqual(len(json.loads(archives[0]["steps"])), 2)
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")
        self.assertTrue(any("/777" in c.args[1] for c in self.bot.send_message.call_args_list))
        self.assertEqual(self.sheets.products[0][PUBLICATION_LINK],
                         "https://t.me/c/123/10\nhttps://t.me/c/456/10\nhttps://t.me/c/123/777")

    async def test_republish_all_channels_and_double_confirmation(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        await self.publisher.publish(self.bot)
        token, _ = await self.prepare_repeat("all")
        await self.publisher.confirm_republish(self.bot, token, "all")
        self.assertEqual(self.bot.send_photo.await_count, 4)
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "all")
        self.assertEqual(self.bot.send_photo.await_count, 4)

    async def test_republish_resume_after_restart_without_changing_sheet_flag(self):
        await self.publisher.publish(self.bot)
        token, _ = await self.prepare_repeat()
        self.bot.send_photo.side_effect = TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="bad")
        await self.publisher.confirm_republish(self.bot, token, "0")
        self.assertFalse(self.store.job("125")["complete"])
        self.assertEqual(self.sheets.products[0][STATUS], "Опубликовано")
        self.bot.send_photo.side_effect = None
        restarted = ChannelPublisher(self.sheets, PublicationStore(self.path), ADMIN_ID, downloader=self.downloader)
        await restarted.publish(self.bot)
        self.assertTrue(self.store.job("125")["complete"])
        self.assertEqual(self.bot.send_photo.await_count, 3)
        self.assertEqual(self.sheets.products[1][STATUS], "опубликовать")

    async def test_republish_unknown_result_preserves_history_and_blocks_new_repeat(self):
        await self.publisher.publish(self.bot)
        token, _ = await self.prepare_repeat()
        self.bot.send_photo.side_effect = TimeoutError()
        await self.publisher.confirm_republish(self.bot, token, "0")
        with self.assertRaises(ValueError):
            await self.publisher.prepare_republish(self.bot, "125")
        await self.publisher.publish(self.bot)
        self.assertEqual(self.bot.send_photo.await_count, 2)
        await self.publisher.resolve("125", -100123, 1, "888")
        await self.publisher.publish(self.bot)
        self.assertTrue(self.store.job("125")["complete"])

    async def test_republish_stale_product_or_route_requires_new_preview(self):
        await self.publisher.publish(self.bot)
        token, _ = await self.prepare_repeat()
        self.sheets.products[0]["Цена"] = "1"
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "0")
        token, _ = await self.prepare_repeat()
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "0")
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_republish_cancel_and_expiration(self):
        await self.publisher.publish(self.bot)
        token, _ = await self.prepare_repeat()
        self.store.cancel_republish(token)
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "0")
        token, _ = await self.prepare_repeat()
        with self.store.connect() as db:
            db.execute("UPDATE republish_drafts SET expires=0 WHERE token=?", (token,))
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "0")
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_republish_bad_photo_keeps_original_job(self):
        await self.publisher.publish(self.bot)
        original = self.store.job("125")
        token, _ = await self.prepare_repeat()
        self.downloader.side_effect = ValueError("Фото недоступно")
        with self.assertRaises(ValueError):
            await self.publisher.confirm_republish(self.bot, token, "0")
        self.assertEqual(self.store.job("125"), original)
        self.assertEqual(self.bot.send_photo.await_count, 1)

    async def test_republish_without_history_or_with_forbidden_status(self):
        with self.assertRaises(ValueError):
            await self.publisher.prepare_republish(self.bot, "125")
        await self.publisher.publish(self.bot)
        self.sheets.products[0][STATUS] = "не публиковать"
        with self.assertRaises(ValueError):
            await self.publisher.prepare_republish(self.bot, "125")

    async def test_republish_callbacks_require_admin(self):
        service = SimpleNamespace(prepare_republish=AsyncMock(), confirm_republish=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID + 1), answer=AsyncMock())
        await republish(message, service)
        callback = SimpleNamespace(from_user=message.from_user, answer=AsyncMock())
        await republish_callback(callback, service)
        service.prepare_republish.assert_not_called()
        service.confirm_republish.assert_not_called()

    async def test_republish_handler_automatic_channels_then_confirmation(self):
        self.sheets.routes.append(({"спальня"}, "@channel_two"))
        await self.publisher.publish(self.bot)
        message = SimpleNamespace(from_user=SimpleNamespace(id=ADMIN_ID), text="/republish 125",
                                  answer=AsyncMock(), bot=self.bot)
        await republish(message, self.publisher)
        keyboard = message.answer.call_args.kwargs["reply_markup"]
        self.assertEqual(len(keyboard.inline_keyboard), 2)
        self.assertIn("repub:confirm:", keyboard.inline_keyboard[0][0].callback_data)
        self.assertEqual(self.bot.send_photo.await_count, 2)
        callback = SimpleNamespace(from_user=message.from_user, message=message, bot=self.bot,
                                   answer=AsyncMock(), data=keyboard.inline_keyboard[0][0].callback_data)
        await republish_callback(callback, self.publisher)
        self.assertEqual(self.bot.send_photo.await_count, 4)


if __name__ == "__main__":
    unittest.main()
