"""Telegram side of orders, no model calls.

Orders arrive two ways: typed into the `orders` tab (a row with a blank order_id; a repeating job
picks it up, checks it, fills in the id and defaults, and tells both users), or `/order`, which
shows a draft card first and writes only on Confirm. Every order card has Confirm / Contacted /
Mark paid buttons that update the row in place.
"""

import hashlib
import logging
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from albie import clock, orders
from albie.fmt import bold, esc, send
from albie.pending import PendingStore
from albie.sheets import RowUpdate, SheetsClient
from albie.sheets.models import Order, Product

log = logging.getLogger(__name__)


def _keyboard(order: Order) -> InlineKeyboardMarkup | None:
    row = []
    if order.status == "new":
        row.append(InlineKeyboardButton("✅ Confirm", callback_data=f"or:ok:{order.order_id}"))
    if order.status in ("new", "confirmed"):
        row.append(InlineKeyboardButton("📞 Contacted", callback_data=f"or:ct:{order.order_id}"))
        if order.payment_status != "paid":
            row.append(InlineKeyboardButton("💰 Mark paid", callback_data=f"or:pd:{order.order_id}"))
    return InlineKeyboardMarkup([row]) if row else None


def _product_name(order: Order, products: list[Product]) -> str:
    return next((p.name for p in products if p.product_id == order.product_id), order.product_id)


# ---------- polling the orders tab ----------


def _fingerprint(row: int, cells: list[Any]) -> str:
    return f"{row}:{hashlib.sha1(repr(cells).encode()).hexdigest()}"


async def check_new_rows(bot: Any, sheets: SheetsClient, allowed: frozenset[int], reported: set[str]) -> None:
    """Look at rows with a blank order_id: accept the valid ones, say once why the others aren't."""
    raw = [(n, c) for n, c in await sheets.read_raw(Order) if not str(c[0]).strip()]
    if not raw:
        return
    products = await sheets.read(Product)
    today = clock.today()
    accepted: dict[int, tuple[Order, list[Any]]] = {}
    messages: list[str] = []
    for number, cells in raw:
        result = orders.parse_row(cells, products, today)
        if isinstance(result, Order):
            accepted[number] = (result, cells)
        elif (fp := _fingerprint(number, cells)) not in reported:
            reported.add(fp)
            messages.append(f"Row {number} on the orders tab wasn't added: {result}")
    written = await sheets.fill_blank_key_rows(
        Order, {n: orders.fills(o, cells) for n, (o, cells) in accepted.items()}
    )
    for number in written:
        order = accepted[number][0]
        text = orders.render_order(order, _product_name(order, products), "New order")
        await broadcast(bot, allowed, text, _keyboard(order))
    for text in messages:
        await broadcast(bot, allowed, text, None, html=False)
    if written:
        log.info("orders accepted", extra={"count": len(written)})


async def broadcast(bot: Any, allowed: frozenset[int], text: str, markup: Any, *, html: bool = True) -> None:
    """Send one message to every allowed user; one failed send never stops the others."""
    for user_id in sorted(allowed):
        try:
            if html:
                async def method(t: str, **kw: Any) -> Any:
                    return await bot.send_message(user_id, t, **kw)
                await send(method, text, reply_markup=markup)
            else:
                await bot.send_message(user_id, text)
        except Exception:
            log.exception("notification failed", extra={"user_id": user_id})


def make_poll(allowed: frozenset[int]):
    async def poll(context: ContextTypes.DEFAULT_TYPE) -> None:
        reported: set[str] = context.bot_data.setdefault("orders_reported", set())
        try:
            await check_new_rows(context.bot, context.bot_data["sheets"], allowed, reported)
        except Exception:
            log.exception("orders poll failed")

    return poll


# ---------- /order and /orders ----------


async def on_order_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    text = (msg.text or "").partition(" ")[2].strip()
    if not text:
        await msg.reply_text(orders.SYNTAX)
        return
    sheets: SheetsClient = context.bot_data["sheets"]
    products = await sheets.read(Product)
    result = orders.parse_command(text, products, clock.today())
    if not isinstance(result, Order):
        await msg.reply_text(result)
        return
    store: PendingStore = context.bot_data["pending"]
    pending = store.add("order", result)
    card = orders.render_order(result, _product_name(result, products), "New order")
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm", callback_data=f"or:dok:{pending.draft_id}"),
        InlineKeyboardButton("✖️ Cancel", callback_data=f"or:dno:{pending.draft_id}"),
    ]])
    await send(msg.reply_text, card, reply_markup=markup)


async def on_orders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sheets: SheetsClient = context.bot_data["sheets"]
    tabs = await sheets.read_many([Order, Product])
    text = orders.render_upcoming(tabs[Order], tabs[Product])  # type: ignore[arg-type]
    await send(update.effective_message.reply_text, text)


# ---------- buttons ----------


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, action, ref = query.data.split(":")
    if action in ("dok", "dno"):
        await _draft(query, context, update.effective_user.id, action, ref)
        return

    sheets: SheetsClient = context.bot_data["sheets"]
    tabs = await sheets.read_many([Order, Product])
    order = next((o for o in tabs[Order] if o.order_id == ref), None)  # type: ignore[union-attr]
    if order is None:
        await query.edit_message_reply_markup(None)
        await query.message.reply_text("I can't find that order any more.")
        return
    if order.status not in ("new", "confirmed"):
        await query.edit_message_reply_markup(None)
        await query.message.reply_text(f"That order is {order.status}, so there's nothing to change.")
        return

    fields: dict[str, Any] = {}
    if action == "ok" and order.status == "new":
        fields["status"] = "confirmed"
    elif action == "ct":
        if (notes := orders.mark_contacted(order)) != order.notes:
            fields["notes"] = notes
    elif action == "pd" and order.payment_status != "paid":
        fields["payment_status"] = "paid"
        if order.total is not None:
            fields["amount_paid"] = order.total
    if fields:
        fields["updated_at"] = clock.now()
        try:
            await sheets.commit(updates=[RowUpdate(Order, order.order_id, fields)])
        except Exception:
            log.exception("order update failed")
            await query.message.reply_text("I couldn't save that to the Sheet. Nothing was changed. Please tap again.")
            return
        order = order.model_copy(update=fields)
    text = orders.render_order(order, _product_name(order, tabs[Product]), "Order")  # type: ignore[arg-type]
    await send(query.edit_message_text, text, reply_markup=_keyboard(order))


async def _draft(query: Any, context: ContextTypes.DEFAULT_TYPE, user_id: int, action: str, draft_id: str) -> None:
    store: PendingStore = context.bot_data["pending"]
    pending = store.take(draft_id)
    if pending is None or pending.kind != "order":
        await query.edit_message_reply_markup(None)
        await query.message.reply_text("That order draft has expired or was already handled.")
        return
    if action == "dno":
        await query.edit_message_text("Cancelled. Nothing was saved.")
        return
    order: Order = pending.payload
    sheets: SheetsClient = context.bot_data["sheets"]
    try:
        await sheets.commit(appends=[order])
    except Exception:
        store.restore(pending)
        log.exception("order commit failed")
        await query.message.reply_text("I couldn't save that to the Sheet. Nothing was written. Tap Confirm to try again.")
        return
    log.info("order saved", extra={"order_id": order.order_id, "user_id": user_id})
    products = await sheets.read(Product)
    text = orders.render_order(order, _product_name(order, products), "Order")
    await send(query.edit_message_text, text, reply_markup=_keyboard(order))
