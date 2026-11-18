"""Weekly stock count: a guided walk through the key ingredients, no model calls.

A scheduled message (or /count) offers to start. The bot then asks about one item at a time,
without showing what the records say, and the user types an amount ("12kg"). At the end one card
lists the differences; Confirm writes them as count_correction movements and sets last_counted_at.
Skipped items are left alone. Sessions live in memory, per user, and expire after 30 quiet minutes.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import ContextTypes

from albie import clock, entries
from albie.entries import AdjustmentDraft, fmt_qty
from albie.fmt import bold, esc, send
from albie.pending import Pending, PendingStore
from albie.receipts import ReceiptLine, to_base
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, StockMovement

log = logging.getLogger(__name__)

EXPIRY = timedelta(minutes=30)
ANSWER = re.compile(r"\s*(\d+(?:[.,]\d+)?)\s*([A-Za-z.]*)\s*")
MAX_QTY = Decimal(10_000_000)


@dataclass
class CountSession:
    items: list[InventoryItem]
    levels: dict[str, Decimal]  # recorded stock when the walk started
    index: int = 0
    drafts: list[AdjustmentDraft] = field(default_factory=list)
    touched: datetime = field(default_factory=clock.now)


def _sessions(context: ContextTypes.DEFAULT_TYPE) -> dict[int, CountSession]:
    return context.bot_data.setdefault("counts", {})


def active(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    """True while this user is in the middle of a count, so their text is an answer, not chat."""
    sessions = _sessions(context)
    session = sessions.get(user_id)
    if session is not None and clock.now() - session.touched > EXPIRY:
        del sessions[user_id]
        return False
    return session is not None


def _start_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Start", callback_data="cn:start")]])


def _item_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("⏭ Skip", callback_data="cn:skip"),
        InlineKeyboardButton("⏹ Stop", callback_data="cn:stop"),
    ]])


def _confirm_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm", callback_data=f"cn:ok:{draft_id}"),
        InlineKeyboardButton("✖️ Cancel", callback_data=f"cn:no:{draft_id}"),
    ]])


def parse_answer(text: str, item: InventoryItem) -> Decimal | str:
    """The amount in base units, or a short message saying what to fix."""
    m = ANSWER.fullmatch(text)
    if m is None:
        return "Please type just the amount, like 12kg or 800g. Or tap Skip or Stop."
    try:
        qty = Decimal(m.group(1).replace(",", "."))
    except InvalidOperation:
        return "I couldn't read that number. Try again like 12kg."
    unit = m.group(2)
    if qty > MAX_QTY:
        return "That's too big to be right. Try again?"
    if qty == 0:
        return Decimal(0)  # none left needs no unit
    if not unit and item.base_unit != "pcs":
        return f"{m.group(1)} what? Add the unit, for example {m.group(1)}kg or {m.group(1)}g."
    line = ReceiptLine(description=item.name, qty=qty, unit=unit, line_total=0, category="other")
    base = to_base(line, item)
    if base is None:
        return f"I can't turn '{unit}' into {item.base_unit} for {item.name}. Use grams, kg, ml, L or pieces."
    return base


async def _ask(msg: Message, session: CountSession) -> None:
    item = session.items[session.index]
    await msg.reply_text(
        f"Count {session.index + 1} of {len(session.items)}: {item.name}\nHow much do you have now?",
        reply_markup=_item_keyboard(),
    )


def render_card(drafts: list[AdjustmentDraft]) -> str:
    out = [bold(f"Weekly count · {entries._when(clock.today())}")]
    for d in drafts:
        unit = d.item.base_unit
        if d.delta_base == 0:
            diff = "matches"
        else:
            sign = "+" if d.delta_base > 0 else "−"
            diff = f"{sign}{fmt_qty(abs(d.delta_base), unit)}"
        out.append(f"• {esc(d.item.name)}: counted {fmt_qty(d.counted or Decimal(0), unit)} (records {fmt_qty(d.before, unit)}) → {diff}")
    return "\n".join(out)


async def _finish(msg: Message, context: ContextTypes.DEFAULT_TYPE, user_id: int, session: CountSession) -> None:
    _sessions(context).pop(user_id, None)
    if not session.drafts:
        await msg.reply_text("Nothing counted, so nothing to save.")
        return
    store: PendingStore = context.bot_data["pending"]
    pending = store.add("count", session.drafts)
    await send(msg.reply_text, render_card(session.drafts), reply_markup=_confirm_keyboard(pending.draft_id))


async def _advance(msg: Message, context: ContextTypes.DEFAULT_TYPE, user_id: int, session: CountSession) -> None:
    session.index += 1
    session.touched = clock.now()
    if session.index >= len(session.items):
        await _finish(msg, context, user_id, session)
    else:
        await _ask(msg, session)


async def _key_items(sheets: SheetsClient) -> tuple[list[InventoryItem], list[StockMovement]]:
    tabs = await sheets.read_many([InventoryItem, StockMovement])
    items = [i for i in tabs[InventoryItem] if i.is_key]  # type: ignore[attr-defined]
    return items, tabs[StockMovement]  # type: ignore[return-value]


async def offer(bot: Any, chat_id: int, sheets: SheetsClient) -> None:
    """Send the "weekly count?" message with a Start button."""
    items, _ = await _key_items(sheets)
    if not items:
        await bot.send_message(chat_id, "No key ingredients are marked in the inventory tab (is_key), so there is nothing to count yet.")
        return
    await bot.send_message(
        chat_id, f"Time for the weekly count: {len(items)} item(s). It takes a few minutes.", reply_markup=_start_keyboard()
    )


async def on_count_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await offer(context.bot, update.effective_chat.id, context.bot_data["sheets"])


def make_scheduled_prompt(allowed: frozenset[int]):
    async def scheduled_prompt(context: ContextTypes.DEFAULT_TYPE) -> None:
        for user_id in sorted(allowed):
            try:
                await offer(context.bot, user_id, context.bot_data["sheets"])
            except Exception:
                log.exception("weekly count prompt failed", extra={"user_id": user_id})

    return scheduled_prompt


async def on_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The user's typed amount for the item being counted."""
    msg = update.effective_message
    user_id = update.effective_user.id
    session = _sessions(context)[user_id]
    item = session.items[session.index]
    result = parse_answer(msg.text or "", item)
    if isinstance(result, str):
        await msg.reply_text(result, reply_markup=_item_keyboard())
        return
    before = session.levels.get(item.item_id, Decimal(0))
    session.drafts.append(AdjustmentDraft(item, result - before, "count_correction", clock.today(), before, result))
    await _advance(msg, context, user_id, session)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, action, *rest = query.data.split(":")
    user_id = update.effective_user.id
    sessions = _sessions(context)

    if action == "start":
        await query.edit_message_reply_markup(None)
        items, movements = await _key_items(context.bot_data["sheets"])
        if not items:
            await query.message.reply_text("No key ingredients are marked in the inventory tab (is_key).")
            return
        session = sessions[user_id] = CountSession(items, entries.stock_levels(movements))
        await _ask(query.message, session)
    elif action in ("skip", "stop"):
        session = sessions.get(user_id) if active(context, user_id) else None
        if session is None:
            await query.edit_message_reply_markup(None)
            await query.message.reply_text("That count has ended. Send /count to start again.")
        elif action == "skip":
            await query.edit_message_reply_markup(None)
            await _advance(query.message, context, user_id, session)
        else:
            await query.edit_message_reply_markup(None)
            await _finish(query.message, context, user_id, session)  # shows what was counted so far
    elif action in ("ok", "no"):
        store: PendingStore = context.bot_data["pending"]
        pending = store.take(rest[0])
        if pending is None or pending.kind != "count":
            await query.edit_message_reply_markup(None)
            await query.message.reply_text("That count has expired or was already handled.")
        elif action == "no":
            await query.edit_message_text("Cancelled. Nothing was saved.")
        else:
            await _confirm(query, context, pending, user_id)


async def _confirm(query: Any, context: ContextTypes.DEFAULT_TYPE, pending: Pending, user_id: int) -> None:
    sheets: SheetsClient = context.bot_data["sheets"]
    store: PendingStore = context.bot_data["pending"]
    drafts: list[AdjustmentDraft] = pending.payload
    try:
        movements = await sheets.read(StockMovement)
        for d in drafts:  # stock may have moved since the walk: each count means "stock is now X"
            entries.refresh_count(d, movements)
        appends, updates = [], []
        for d in drafts:
            rows, ups = entries.build_adjustment_rows(d, user_id)
            appends += rows
            updates += ups
        await sheets.commit(appends=appends, updates=updates)
    except Exception:
        store.restore(pending)
        log.exception("count commit failed")
        await query.message.reply_text("I couldn't save that to the Sheet. Nothing was written. Tap Confirm to try again.")
        return
    log.info("count saved", extra={"items": len(drafts), "corrections": len(appends)})
    await query.edit_message_text(f"✅ Saved: {len(drafts)} item(s) counted, {len(appends)} correction(s) recorded.")
