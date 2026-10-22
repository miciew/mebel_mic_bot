
from datetime import datetime
from pathlib import Path

LOG = Path("logs/search.log")


def log_search(user_id, text):

    LOG.parent.mkdir(exist_ok=True)

    with open(LOG, "a", encoding="utf-8") as f:

        f.write(
            f"{datetime.now()} | {user_id} | {text}\n"
        )