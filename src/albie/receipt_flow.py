"""Telegram side of receipts: photo -> draft card -> Confirm / Edit / Cancel -> Sheet.

Nothing is written until Confirm. Updates are handled one at a time, so several photos
sent together are processed in order.
"""

import base64
import json
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import ContextTypes

from albie import receipts
from albie.fmt import send
from albie.llm import LLM
from albie.pending import Pending, PendingStore
from albie.receipts import ReceiptDraft, ReceiptExtraction
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Purchase

log = logging.getLogger(__name__)

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 5_000_000  # the API's per-image limit

UNREADABLE = "I couldn't read that receipt reliably. Please send a clearer photo, or type the details."


def _keyboard(pending: Pending) -> InlineKeyboardMarkup:
    draft: ReceiptDraft = pending.payload
    pid = pending.draft_id
    rows = [
        [
            InlineKeyboardButton("✅ Confirm", callback_data=f"rc:ok:{pid}"),
            InlineKeyboardButton("✏️ Edit", callback_data=f"rc:ed:{pid}"),
            InlineKeyboardButton("✖️ Cancel", callback_data=f"rc:no:{pid}"),
        ]
    ]
    for number, name in receipts.suggested_indices(draft):
        rows.append(
            [InlineKeyboardButton(f"Line {number} isn't {name[:30]}", callback_data=f"rc:rj:{pid}:{number}")]
        )
    return InlineKeyboardMarkup(rows)


async def show(target: Message, pending: Pending, *, edit: bool) -> None:
    text, markup = receipts.render(pending.payload), _keyboard(pending)
    if edit:
        await send(target.edit_text, text, reply_markup=markup)
    else:
        await send(target.reply_text, text, reply_markup=markup)


def _photo_ref(msg: Message) -> str:
    if msg.photo:
        return f"photo:{msg.photo[-1].file_id}"
    return f"doc:{msg.document.file_id}" if msg.document else ""


async def _download(update: Update) -> tuple[bytes, str] | None:
    msg = update.effective_message
    if msg.photo:
        tg_file, media_type = await msg.photo[-1].get_file(), "image/jpeg"
    elif msg.document and msg.document.mime_type in IMAGE_TYPES:
        tg_file, media_type = await msg.document.get_file(), msg.document.mime_type
    else:
        return None
    data = bytes(await tg_file.download_as_bytearray())
    return (data, media_type) if len(data) <= MAX_IMAGE_BYTES else None


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    sheets: SheetsClient = context.bot_data["sheets"]
    llm: LLM = context.bot_data["llm"]
    store: PendingStore = context.bot_data["pending"]
    store.stop_edit(update.effective_user.id)

    status = await msg.reply_text("Reading receipt…")
    image = await _download(update)
    if image is None:
        await status.edit_text("I can only read photos under 5 MB (JPEG, PNG, WebP or GIF).")
        return
    data, media_type = image
    content: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                     "data": base64.standard_b64encode(data).decode()}},
        {"type": "text", "text": "Transcribe this receipt."},
    ]
    result = await llm.extract(
        ReceiptExtraction, purpose="receipt_extract", system=receipts.EXTRACT_SYSTEM,
        content=content, effort="medium", check=receipts.sum_problem,
    )
    if result is None or not result.value.is_receipt or not result.value.lines:
        await status.edit_text(UNREADABLE)
        return

    tabs = await sheets.read_many([InventoryItem, Purchase])
    draft = receipts.make_draft(
        result.value, tabs[InventoryItem], flagged=result.flagged, existing=tabs[Purchase],  # type: ignore[arg-type]
        photo=_photo_ref(msg),
    )
    await show(status, store.add("receipt", draft), edit=True)


async def on_receipt_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/receipt: how to start. /receipt R-1a2b3c4d: show that receipt and send back its photo."""
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(
            "Send me a photo of the receipt. You can send several at once.\n"
            "To see a saved receipt: /receipt <receipt id>"
        )
        return
    wanted = context.args[0].strip().lower()
    sheets: SheetsClient = context.bot_data["sheets"]
    rows = [p for p in await sheets.read(Purchase) if p.receipt_id.lower() == wanted]
    if not rows:
        await msg.reply_text("I don't have a receipt with that ID.")
        return
    first = rows[0]
    summary = (
        f"Receipt {first.receipt_id}: {first.vendor or 'unknown vendor'} · "
        f"{first.purchase_date.isoformat()} · {len(rows)} line(s)"
        + (f" · total ₱{first.receipt_total:,.2f}" if first.receipt_total is not None else "")
    )
    kind, _, file_id = first.photo.partition(":")
    if not file_id:
        await msg.reply_text(summary + "\nNo photo was saved for this one.")
    elif kind == "doc":
        await msg.reply_document(file_id, caption=summary)
    else:
        await msg.reply_photo(file_id, caption=summary)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, action, draft_id, *rest = query.data.split(":")
    store: PendingStore = context.bot_data["pending"]
    user_id = update.effective_user.id

    if action in ("ok", "no"):
        pending = store.take(draft_id)
    else:
        pending = store.get(draft_id)
    if pending is None or pending.kind != "receipt":
        await query.edit_message_reply_markup(None)
        await query.message.reply_text("That receipt draft has expired or was already handled.")
        return

    if action == "no":
        store.stop_edit(user_id)
        context.bot_data["history"].clear(user_id)
        await query.edit_message_text("Cancelled. Nothing was saved.")
    elif action == "ed":
        store.start_edit(user_id, draft_id)
        await query.message.reply_text(
            "What should I change? For example: \"total is 1450\", \"line 2 is bread flour\", "
            "\"date is Nov 12\", \"vendor is Puregold\"."
        )
    elif action == "rj":
        if receipts.reject_line(pending.payload, int(rest[0])):
            await show(query.message, pending, edit=True)
    elif action == "ok":
        await _confirm(query, context, pending, user_id)


async def _confirm(query: Any, context: ContextTypes.DEFAULT_TYPE, pending: Pending, user_id: int) -> None:
    sheets: SheetsClient = context.bot_data["sheets"]
    store: PendingStore = context.bot_data["pending"]
    draft: ReceiptDraft = pending.payload
    rows = receipts.build_rows(draft, user_id)
    try:
        await sheets.commit(appends=rows)
    except Exception:
        store.restore(pending)  # the write is atomic, so nothing landed; let them tap again
        log.exception("receipt commit failed")
        await query.message.reply_text("I couldn't save that to the Sheet. Nothing was written. Tap Confirm to try again.")
        return
    store.stop_edit(user_id)
    context.bot_data["history"].clear(user_id)
    lines = draft.lines()
    moved = sum(1 for ln in lines if ln.moves_stock)
    log.info("receipt saved", extra={"receipt_id": draft.receipt_id, "lines": len(lines), "stock_moves": moved})
    await query.edit_message_text(
        f"✅ Saved: {len(lines)} line(s), {moved} added to stock. Receipt {draft.receipt_id}."
    )


async def apply_edit(update: Update, context: ContextTypes.DEFAULT_TYPE, pending: Pending) -> None:
    """The user's reply to an Edit prompt on a receipt card: apply it and show a new card."""
    store: PendingStore = context.bot_data["pending"]
    user_id = update.effective_user.id
    llm: LLM = context.bot_data["llm"]
    draft: ReceiptDraft = pending.payload
    request = json.dumps({"draft": draft.ext.model_dump(mode="json"), "correction_request": update.effective_message.text})
    result = await llm.extract(
        ReceiptExtraction, purpose="receipt_edit", system=receipts.EDIT_SYSTEM,
        content=[{"type": "text", "text": request}],
    )
    if result is None or not result.value.is_receipt or not result.value.lines:
        await update.effective_message.reply_text("I couldn't apply that. Try rephrasing, or Cancel and resend the photo.")
        return
    edited = receipts.make_draft(
        receipts.retotal_if_dropped(draft.ext, result.value), draft.items, flagged=False, existing=[], rejected=draft.rejected,
        receipt_id=draft.receipt_id, photo=draft.photo,
    )
    edited.duplicate = draft.duplicate
    store.take(pending.draft_id)  # the old card is superseded by the new one
    store.stop_edit(user_id)
    await show(update.effective_message, store.add("receipt", edited), edit=False)
