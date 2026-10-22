"""Синхронный интерфейс поиска с вопросами из Google Sheets."""
from services.conversation import create_session, update_query, set_current_question, clear_session
from services.query_parser import parse_query
from services.search import search, get_next_question
from services.dimensions import dimension_clarification


def next_missing(query):
    question = get_next_question(query)
    return question["field"] if question else None


def process_message(user_id, text):
    session = create_session(user_id)
    parsed = parse_query(text)
    issues = parsed.pop("dimension_issues", [])
    if issues:
        return {"type": "error", "text": dimension_clarification(issues[0])}
    update_query(user_id, parsed)
    question = get_next_question(session["query"])
    if question:
        set_current_question(user_id, question["field"])
        return {"type": "question", **question}
    products = search(text, session["query"])
    clear_session(user_id)
    return {"type": "products", "products": products}
