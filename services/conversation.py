from datetime import datetime, timedelta
from copy import deepcopy

SESSIONS = {}

SESSION_TIME = timedelta(minutes=30)


def create_session(user_id):
    if user_id not in SESSIONS:
        SESSIONS[user_id] = {
            "created": datetime.now(),
            "query": {},
            "history": [],
            "current_question": None,
            "current_question_data": None,
            "keyboard_question": None,
            "retry_context": None,
            "awaiting_no_results_action": False,
            "question_history": [],
            "search_results": [],
            "search_view": "cards",
            "product_message_ids": set(),
            "search_index": 0,
            "search_text": "",
            "started_from_parser": False,
            "search_revision": 0,
        }

    return SESSIONS[user_id]


def get_session(user_id):
    return SESSIONS.get(user_id)


def save_retry_context(user_id):
    session = create_session(user_id)
    session["retry_context"] = deepcopy({
        "query": session["query"],
        "question": session.get("current_question_data"),
        "question_history": session["question_history"],
    })


def restore_retry_context(user_id):
    session = create_session(user_id)
    context = session.get("retry_context")
    if context is None:
        return None
    context = deepcopy(context)
    session["query"] = context["query"]
    session["question_history"] = context["question_history"]
    question = context["question"]
    session["current_question_data"] = question
    session["current_question"] = question["field"] if question else None
    session["search_results"] = []
    session["product_message_ids"] = set()
    session["search_index"] = 0
    session["awaiting_no_results_action"] = False
    session["retry_context"] = None
    return question


def update_query(user_id, data):
    session = create_session(user_id)
    session["search_revision"] = session.get("search_revision", 0) + 1

    # Новый ответ о размере полностью заменяет прежние границы этого измерения.
    dimension_fields = ("length_cm", "width_cm", "height_cm", "depth_cm")
    layout = data.get("dimension_sides")
    if (layout and layout.get("standalone") and layout.get("unordered")
            and len(layout.get("fields", ())) == 1):
        for field in dimension_fields[:2]:
            for key in (field, "min_" + field, "max_" + field):
                session["query"].pop(key, None)
    if data.get("sub_category") and "inferred_subcategory" not in data:
        session["query"].pop("inferred_subcategory", None)
    if "dimension_pair" not in data and any(
        data.get(field) or any(data.get(prefix + field) is not None for prefix in ("min_", "max_"))
        for field in dimension_fields[:2]
    ):
        session["query"].pop("dimension_pair", None)
        session["query"].pop("corner_size_mode", None)
    for field in dimension_fields:
        if data.get(field) or any(data.get(prefix + field) is not None for prefix in ("min_", "max_")):
            for key in (field, "min_" + field, "max_" + field):
                session["query"].pop(key, None)

    for key, value in data.items():
        if key in dimension_fields and value == 0:
            continue
        if value not in (None, ""):
            session["query"][key] = value


# =====================================================
# ТЕКУЩИЙ ВОПРОС
# =====================================================

def set_current_question(user_id, field):
    session = create_session(user_id)
    session["current_question"] = field


def get_current_question(user_id):
    session = get_session(user_id)

    if not session:
        return None

    return session.get("current_question")


def clear_current_question(user_id):
    session = get_session(user_id)

    if session:
        session["current_question"] = None
        session["current_question_data"] = None


# =====================================================
# ИСТОРИЯ ВОПРОСОВ
# =====================================================

def get_question_history(user_id):
    session = get_session(user_id)

    if not session:
        return []

    return session.setdefault("question_history", [])


def add_question_history(user_id, field):
    session = get_session(user_id)

    if not session:
        return

    history = session.setdefault("question_history", [])

    if not history or history[-1] != field:
        history.append(field)


def remove_last_question_history(user_id):
    session = get_session(user_id)

    if not session:
        return None

    history = session.setdefault("question_history", [])

    if history:
        return history.pop()

    return None





# =====================================================
# ОЧИСТКА СЕССИИ
# =====================================================

def clear_session(user_id):
    if user_id in SESSIONS:
        del SESSIONS[user_id]


def remove_expired():
    now = datetime.now()

    expired = []

    for uid, session in list(SESSIONS.items()):
        if now - session["created"] > SESSION_TIME:
            expired.append(uid)

    for uid in expired:
        del SESSIONS[uid]


# =====================================================
# РЕЗУЛЬТАТЫ ПОИСКА
# =====================================================

def set_search_results(user_id, products):
    session = create_session(user_id)

    session["search_results"] = products
    session.pop("results_list_message_id", None)
    session.pop("models_message_id", None)
    session["product_message_ids"] = set()
    session["search_index"] = 0


def get_search_results(user_id):
    session = get_session(user_id)

    if not session:
        return []

    return session.get(
        "search_results",
        []
    )


def get_search_index(user_id):
    session = get_session(user_id)

    if not session:
        return 0

    return session.get(
        "search_index",
        0
    )


def set_search_index(user_id, index):
    session = get_session(user_id)

    if session:
        session["search_index"] = index
