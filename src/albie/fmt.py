"""Bold text in Telegram replies.

Only messages the bot builds itself (cards, reports) are sent as HTML, and every dynamic value in
them goes through `esc`, because names, vendors and receipt text come from people and the Sheet.
Replies from the model and plain notices are sent as plain text.
"""

import html
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from telegram.constants import ParseMode
from telegram.error import BadRequest

log = logging.getLogger(__name__)

_TAG = re.compile(r"</?b>")


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def bold(text: object) -> str:
    return f"<b>{esc(text)}</b>"


def plain(text: str) -> str:
    """The same text without our tags, for the model and chat memory."""
    return html.unescape(_TAG.sub("", text))


async def send(method: Callable[..., Awaitable[Any]], text: str, **kwargs: Any) -> Any:
    """Call reply_text / edit_text / edit_message_text with HTML. If Telegram can't parse the
    text (a missed escape), resend it as plain text: the user loses the bold, not the message."""
    try:
        return await method(text, parse_mode=ParseMode.HTML, **kwargs)
    except BadRequest as exc:
        if "parse" not in str(exc).lower():
            raise
        log.warning("html reply rejected, resending as plain text")
        return await method(plain(text), **kwargs)
