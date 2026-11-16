"""Telegram side of free-text logging: text -> tool loop -> draft cards -> Confirm / Edit / Cancel.

Purchases reuse the receipt card and its `rc:` buttons (receipt_flow). Sales and stock
adjustments use the `ch:` buttons here. Only a Confirm tap writes.
"""

import json
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import ContextTypes

from albie import count_flow, entries, inventory, receipt_flow
from albie.chat import ChatResult, History, chat
from albie.entries import AdjustmentDraft, SaleDraft
from albie.llm import LLM
from albie.pending import Pending, PendingStore
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Product, RecipeLine, StockMovement

log = logging.getLogger(__name__)

TROUBLE = "I couldn't work that out. Could you say it again, a bit more simply? Nothing was saved."


def _keyboard(pending: Pending) -> InlineKeyboardMarkup:
    pid = pending.draft_id
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm", callback_data=f"ch:ok:{pid}"),
        InlineKeyboardButton("✏️ Edit", callback_data=f"ch:ed:{pid}"),
        InlineKeyboardButton("✖️ Cancel", callback_data=f"ch:no:{pid}"),
    ]])


def _render(pending: Pending) -> str:
    draft = pending.payload
    return entries.render_sale(draft) if isinstance(draft, SaleDraft) else entries.render_adjustment(draft)


async def _show_proposals(msg: Message, store: PendingStore, result: ChatResult) -> None:
    for proposal in result.proposals:
        pending = store.add(proposal.kind, proposal.draft)
        if proposal.kind == "receipt":
            await receipt_flow.show(msg, pending, edit=False)
        else:
            await msg.reply_text(_render(pending), reply_markup=_keyboard(pending))


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    store: PendingStore = context.bot_data["pending"]
    user_id = update.effective_user.id
    if count_flow.active(context, user_id):
        await count_flow.on_answer(update, context)
        return
    draft_id = store.editing(user_id)
    editing = store.get(draft_id) if draft_id else None
    if editing is not None and editing.kind == "receipt":
        await receipt_flow.apply_edit(update, context, editing)
        return

    sheets: SheetsClient = context.bot_data["sheets"]
    llm: LLM = context.bot_data["llm"]
    history: History = context.bot_data["history"]
    text = msg.text or ""
    if editing is not None:
        # The model sees the draft and the correction, and proposes a corrected draft.
        text = json.dumps({
            "draft_being_corrected": entries.describe(editing.payload),
            "correction_request": text,
        }, ensure_ascii=False)
    result = await chat(llm, sheets, text, history.get(user_id))
    store.stop_edit(user_id)
    if result is None:
        await msg.reply_text(TROUBLE)
        return
    history.add(user_id, text, result.reply)  # when editing, text includes the draft
    if result.reply:
        await msg.reply_text(result.reply)
    if editing is not None and result.proposals:
        store.take(editing.draft_id)  # the old card is superseded by the new one(s)
    await _show_proposals(msg, store, result)


async def on_stock_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stock [item]: straight from the Sheet, no model call."""
    sheets: SheetsClient = context.bot_data["sheets"]
    tabs = await sheets.read_many([InventoryItem, StockMovement])
    rows = entries.stock_report(tabs[InventoryItem], tabs[StockMovement], " ".join(context.args or []))  # type: ignore[arg-type]
    await update.effective_message.reply_text(entries.render_stock(rows))


async def on_sale_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "Just tell me, for example:\n\"sold 12 ensaymada @ 45\"\n\"yesterday sold 10 pandesal\"\n"
        "\"bought 25kg flour 1200\"\n\"we have 3kg butter left\""
    )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, action, draft_id = query.data.split(":")
    store: PendingStore = context.bot_data["pending"]
    user_id = update.effective_user.id

    pending = store.take(draft_id) if action in ("ok", "no") else store.get(draft_id)
    if pending is None or pending.kind not in ("sale", "adjust"):
        await query.edit_message_reply_markup(None)
        await query.message.reply_text("That draft has expired or was already handled.")
        return

    if action == "no":
        store.stop_edit(user_id)
        context.bot_data["history"].clear(user_id)
        await query.edit_message_text("Cancelled. Nothing was saved.")
    elif action == "ed":
        store.start_edit(user_id, draft_id)
        await query.message.reply_text("What should I change?")
    elif action == "ok":
        await _confirm(query, context, pending, user_id)


async def _confirm(query: Any, context: ContextTypes.DEFAULT_TYPE, pending: Pending, user_id: int) -> None:
    sheets: SheetsClient = context.bot_data["sheets"]
    store: PendingStore = context.bot_data["pending"]
    draft = pending.payload
    changed = False
    notes: list[str] = []
    try:
        if isinstance(draft, SaleDraft):
            tabs = await sheets.read_many([RecipeLine, Product, InventoryItem, StockMovement])
            sales = entries.build_sale_rows(draft, user_id)
            moves, problems = inventory.deduction_movements(
                sales, tabs[RecipeLine], tabs[Product], tabs[InventoryItem], user_id  # type: ignore[arg-type]
            )
            notes = [f"⚠️ {p}" for p in problems]
            low = inventory.low_stock_lines(moves, tabs[InventoryItem], tabs[StockMovement])  # type: ignore[arg-type]
            if low:
                notes.append("⚠️ Low stock:\n" + "\n".join(low))
            appends, updates = [*sales, *moves], []
        else:
            assert isinstance(draft, AdjustmentDraft)
            if draft.counted is not None:  # other stock changes may have landed since the card was made
                changed = entries.refresh_count(draft, await sheets.read(StockMovement))
            appends, updates = entries.build_adjustment_rows(draft, user_id)
        await sheets.commit(appends=appends, updates=updates)
    except Exception:
        store.restore(pending)  # the write is atomic, so nothing landed; let them tap again
        log.exception("commit failed", extra={"kind": pending.kind})
        await query.message.reply_text("I couldn't save that to the Sheet. Nothing was written. Tap Confirm to try again.")
        return
    if isinstance(draft, SaleDraft):
        done = f"✅ Saved: {len(sales)} sale line(s), ₱{draft.total:,.2f}." + "".join(f"\n{n}" for n in notes)
    else:
        done = f"✅ Saved: {draft.item.name} is now {entries.fmt_qty(draft.before + draft.delta_base, draft.item.base_unit)}."
        if changed:
            done += f"\nStock had changed since the card, so I recorded {entries.fmt_qty(draft.delta_base, draft.item.base_unit)} to reach your count."
    store.stop_edit(user_id)
    context.bot_data["history"].clear(user_id)  # done with that topic
    log.info("entry saved", extra={"kind": pending.kind, "rows": len(appends)})
    await query.edit_message_text(done)


async def on_unsupported(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Voice notes, stickers, files and the like: say so instead of staying silent."""
    await update.effective_message.reply_text(
        "I can only read text messages and photos of receipts. Please type it out or send a photo."
    )
