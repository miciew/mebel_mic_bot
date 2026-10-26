from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message
from keyboards.main_menu import main_menu_for
from services.conversation import clear_session
from aiogram.types import Message, ReplyKeyboardRemove
import json

router=Router()

@router.message(CommandStart())
async def start_command(message:Message):
    clear_session(message.from_user.id)
    await message.answer(
        "👋 Добро пожаловать в мебельный салон Мициев!\n\n"
        "Найду мебель по описанию, модели, артикулу или фотографии. "
        "Можно сразу указать бюджет, цвет и размеры.\n\n"
        "🚚 Доставка по всей России\n"
        "💳 Рассрочка — только по Чеченской Республике\n\n"
        "Выберите действие ниже.",
        reply_markup=main_menu_for(message.from_user.id, message.chat.type),
        parse_mode="Markdown"
    )
