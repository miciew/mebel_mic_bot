"""Совместимый вход в единый выбор вопросов из Google Sheets."""
from services.search import get_next_question


def choose_next_question(df, query):
    """Порядок, текст и варианты определяются только листом questions."""
    return get_next_question(query)
