import unittest
from html import unescape
import re

from services.text_delivery import split_card_html


class CardTextDeliveryTests(unittest.TestCase):
    def test_chunks_preserve_escaped_text_bold_and_unicode(self):
        text = '<b>' + ('Стол &amp; стул &lt;🪑&gt; ' * 400) + '</b>\nОписание'
        chunks = split_card_html(text)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode('utf-16-le')) // 2, 3500)
            self.assertEqual(chunk.count('<b>'), chunk.count('</b>'))
            self.assertFalse(re.search(r'&[^;]*$', chunk))
        plain = lambda value: unescape(value.replace('<b>', '').replace('</b>', ''))
        self.assertEqual(''.join(plain(chunk) for chunk in chunks), plain(text))

    def test_short_message_is_unchanged(self):
        text = '<b>Диван</b>\nЦена: 50 000 ₽'
        self.assertEqual(split_card_html(text), [text])
