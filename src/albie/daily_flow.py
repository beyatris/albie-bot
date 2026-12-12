"""Telegram side of the daily check-in and the morning briefing. No model calls.

The evening prompt has three buttons (`dy:<action>:<date>`): Log sales (tells you how), Same as
usual (a normal sale card copied from the same weekday last week, so Confirm / Edit / Cancel
apply as always), and Closed (the one thing written without a card: a `closed` row for that day,
which is the tap itself). The date is in the button, so an old prompt acts on its own day.
"""

import logging
from datetime import date

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from albie import chat_flow, clock, daily
from albie.order_flow import broadcast
from albie.pending import PendingStore
from albie.sheets import RowUpdate, SheetsClient
from albie.sheets.models import DailyStatus, InventoryItem, Order, Product, RecipeLine, Sale, StockMovement

log = logging.getLogger(__name__)


def keyboard(day: date) -> InlineKeyboardMarkup:
    d = day.isoformat()
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📝 Log sales", callback_data=f"dy:log:{d}"),
        InlineKeyboardButton("🔁 Same as usual", callback_data=f"dy:usual:{d}"),
        InlineKeyboardButton("🚫 Closed", callback_data=f"dy:closed:{d}"),
    ]])


def make_checkin(allowed: frozenset[int]):
    async def checkin(context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            sheets: SheetsClient = context.bot_data["sheets"]
            day = clock.today()
            tabs = await sheets.read_many([Sale, DailyStatus])
            if daily.day_status(day, tabs[DailyStatus], tabs[Sale]) != "unconfirmed":  # type: ignore[arg-type]
                return  # sales are already in, or someone said closed: no need to ask
            await broadcast(context.bot, allowed, daily.checkin_text(day), keyboard(day))
        except Exception:
            log.exception("daily check-in failed")

    return checkin


def make_briefing(allowed: frozenset[int]):
    async def briefing(context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            sheets: SheetsClient = context.bot_data["sheets"]
            tabs = await sheets.read_many([Order, Product, InventoryItem, StockMovement])
            text = daily.render_briefing(
                clock.today(), tabs[Order], tabs[Product], tabs[InventoryItem], tabs[StockMovement]  # type: ignore[arg-type]
            )
            await broadcast(context.bot, allowed, text, None)
        except Exception:
            log.exception("morning briefing failed")

    return briefing


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, action, raw = query.data.split(":")
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        day = None
    if day is None or day > clock.today():
        await query.edit_message_reply_markup(None)
        await query.message.reply_text("That prompt is out of date.")
        return

    sheets: SheetsClient = context.bot_data["sheets"]
    if action == "log":
        await query.edit_message_reply_markup(None)
        when = "" if day == clock.today() else f" on {day.isoformat()}"
        await query.message.reply_text(f"Go ahead and tell me, for example: \"sold 12 ensaymada @ 45{when}\"")
    elif action == "closed":
        await _close(query, sheets, day, update.effective_user.id)
    elif action == "usual":
        tabs = await sheets.read_many([Sale, Product, RecipeLine])
        draft = daily.usual_draft(day, tabs[Sale], tabs[Product], tabs[RecipeLine])  # type: ignore[arg-type]
        if isinstance(draft, str):
            await query.message.reply_text(draft)
            return
        store: PendingStore = context.bot_data["pending"]
        await chat_flow.show_card(query.message, store, "sale", draft)


async def _close(query, sheets: SheetsClient, day: date, user_id: int) -> None:
    tabs = await sheets.read_many([Sale, DailyStatus])
    if daily.day_status(day, tabs[DailyStatus], tabs[Sale]) == "logged":  # type: ignore[arg-type]
        await query.edit_message_text(f"{daily.label(day)} already has sales logged, so it stays logged.")
        return
    try:
        await sheets.commit(updates=[RowUpdate(
            DailyStatus, day.isoformat(), {"status": "closed", "updated_at": clock.now(), "user_id": user_id}, upsert=True
        )])
    except Exception:
        log.exception("closing a day failed")
        await query.message.reply_text("I couldn't save that to the Sheet. Nothing was written. Tap Closed to try again.")
        return
    await query.edit_message_text(f"Marked {daily.label(day)} as closed.")
