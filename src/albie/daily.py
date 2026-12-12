"""Daily check-in and morning briefing, all deterministic (no model calls).

A day is `logged` if any sale is recorded for it, `closed` if someone tapped Closed, and
`unconfirmed` otherwise. Only the Closed tap is written to `daily_status`; the other two are
worked out from the Sheet whenever they are needed, so they can never disagree with the sales.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from albie import clock
from albie.entries import SaleDraft, SaleLine, fmt_qty, stock_levels
from albie.fmt import bold, esc
from albie.orders import order_line
from albie.receipts import _peso
from albie.sheets.models import DailyStatus, InventoryItem, Order, Product, RecipeLine, Sale, StockMovement

LIVE = ("new", "confirmed")
MAX_OWING = 8  # unpaid balances listed in the briefing; the rest are counted


def label(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def live_sales(sales: list[Sale]) -> list[Sale]:
    """Sales that count: reversal rows and the rows they cancel are both left out."""
    cancelled = {s.reverses_sale_id for s in sales if s.reverses_sale_id}
    return [s for s in sales if not s.reverses_sale_id and s.sale_id not in cancelled]


def day_status(
    day: date, statuses: list[DailyStatus], sales: list[Sale]
) -> Literal["logged", "closed", "unconfirmed"]:
    if any(s.sale_date == day for s in live_sales(sales)):
        return "logged"
    marks = [r for r in statuses if r.date == day and r.status in ("logged", "closed")]
    return marks[-1].status if marks else "unconfirmed"  # type: ignore[return-value]


def checkin_text(day: date) -> str:
    return f"Any sales today? ({label(day)})" if day == clock.today() else f"Any sales on {label(day)}?"


# ---------- "Same as usual" ----------


def usual_draft(
    day: date, sales: list[Sale], products: list[Product], recipes: list[RecipeLine]
) -> SaleDraft | str:
    """A sale card for `day` copied from the same weekday a week earlier, or why it can't be."""
    before = day - timedelta(days=7)
    rows = [s for s in live_sales(sales) if s.sale_date == before]
    if not rows:
        return f"Nothing was logged on {label(before)}, so there's no usual to repeat."
    totals: dict[tuple[str, Decimal], Decimal] = {}
    for s in rows:
        totals[(s.product_id, s.unit_price)] = totals.get((s.product_id, s.unit_price), Decimal(0)) + s.qty
    by_id = {p.product_id: p for p in products}
    lines: list[SaleLine] = []
    left_out: list[str] = []
    for (product_id, price), qty in totals.items():
        product = by_id.get(product_id)
        if product is None or not product.active or product.kind != "product":
            left_out.append(product.name if product else product_id)
        elif qty > 0:
            lines.append(SaleLine(product, qty, price))
    if not lines:
        return f"Nothing from {label(before)} can be repeated: those products aren't sold any more."
    draft = SaleDraft(day, lines, note=f"Same as {label(before)}", source="checkin")
    if left_out:
        draft.warnings.append("Left out, no longer sold: " + ", ".join(dict.fromkeys(left_out)) + ".")
    if any(s.sale_date == day for s in live_sales(sales)):
        draft.warnings.append(f"Sales are already logged for {label(day)}. This card adds to them.")
    with_recipe = {r.product_id for r in recipes}
    for name in dict.fromkeys(ln.product.name for ln in lines if ln.product.product_id not in with_recipe):
        draft.warnings.append(f"No recipe for {name}, so ingredients won't be deducted from stock.")
    return draft


# ---------- morning briefing ----------


def render_briefing(
    today: date,
    orders: list[Order],
    products: list[Product],
    items: list[InventoryItem],
    movements: list[StockMovement],
) -> str:
    names = {p.product_id: p.name for p in products}
    out = [bold(f"Good morning · {label(today)}"), "", bold("Pickups and deliveries today")]

    due = sorted((o for o in orders if o.pickup_date == today and o.status in LIVE), key=lambda o: o.received_at)
    out += [order_line(o, names) for o in due] or ["Nothing due today."]

    owing = sorted(
        (
            o for o in orders
            if o.status != "cancelled" and o.total is not None and o.payment_status != "paid" and o.total > o.amount_paid
        ),
        key=lambda o: (o.pickup_date, o.received_at),
    )
    out += ["", bold("Unpaid balances")]
    if owing:
        for o in owing[:MAX_OWING]:
            out.append(f"• {esc(o.customer_name)} · {_peso(o.total - o.amount_paid)} · pickup {label(o.pickup_date)}")
        if len(owing) > MAX_OWING:
            out.append(f"…and {len(owing) - MAX_OWING} more on the orders tab")
        out.append(bold(f"Total owed {_peso(sum((o.total - o.amount_paid for o in owing), Decimal(0)))}"))
    else:
        out.append("None.")

    levels = stock_levels(movements)
    low = [
        f"• {esc(i.name)}: {esc(fmt_qty(levels.get(i.item_id, Decimal(0)), i.base_unit))} "
        f"(reorder at {esc(fmt_qty(i.reorder_level, i.base_unit))})"
        for i in items
        if i.reorder_level is not None and levels.get(i.item_id, Decimal(0)) <= i.reorder_level
    ]
    out += ["", bold("Low stock")] + (low or ["Nothing at or below its reorder level."])
    return "\n".join(out)
