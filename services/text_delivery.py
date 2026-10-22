"""Split formatter HTML without cutting escaped characters or bold tags."""
import re


def split_card_html(text, limit=3500):
    # Formatter emits only <b> tags; user-supplied text is already escaped.
    parts, current, bold = [], "", False
    current_length = 0
    for token in re.findall(r"</?b>|&(?:#\d+|#x[\da-fA-F]+|[a-zA-Z]+);|.", text, re.S):
        token_length = len(token.encode("utf-16-le")) // 2
        if current_length + token_length + 4 > limit:
            parts.append(current + ("</b>" if bold else ""))
            current = "<b>" if bold else ""
            current_length = len(current)
        current += token
        current_length += token_length
        if token == "<b>":
            bold = True
        elif token == "</b>":
            bold = False
    if current:
        parts.append(current + ("</b>" if bold else ""))
    return parts


async def send_card_text(target, text, reply_markup=None):
    chunks = split_card_html(text)
    sent = None
    for index, chunk in enumerate(chunks):
        sent = await target.answer(
            chunk, parse_mode="HTML",
            reply_markup=reply_markup if index == len(chunks) - 1 else None,
        )
    return sent
