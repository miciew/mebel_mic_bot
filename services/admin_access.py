"""Единая проверка административных событий, включая старые callback-кнопки."""
from aiogram.types import Message

from config import is_admin


def allowed(owner, message):
    return (is_admin(owner) and isinstance(message, Message)
            and message.chat.type == "private" and message.chat.id == owner)
