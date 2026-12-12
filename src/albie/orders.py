"""Order intake, all deterministic (no model calls): reading a hand-typed `orders` row, parsing
`/order`, dates, totals, and the order card and list texts.

Everything here comes from people typing, so it is treated as data: names and notes are stored
as given and escaped when shown.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import TypeAdapter, ValidationError

from albie import clock
from albie.entries import match_product
from albie.fmt import bold, esc
from albie.receipts import _money, _peso, _qty
from albie.sheets.models import Order, Product, SheetDate, from_cell

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS_FULL = dict(zip(WEEKDAYS, ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]))
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MAX_QTY = Decimal(100_000)
CONTACTED = "Contacted"
SYNTAX = (
    "To add an order:\n"
    "/order customer | product qty | date | contact | delivery address\n"
    "Example: /order Maria | ensaymada 12 | fri | 0917 123 4567\n"
    "Contact and address are optional (an address makes it a delivery). "
    "Date can be 2026-11-20, today, tomorrow, 20 nov, or a weekday."
)

_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DAY_MONTH = re.compile(r"(\d{1,2})\s+([a-z]{3})[a-z]*(?:\s+(\d{4}))?")
_MONTH_DAY = re.compile(r"([a-z]{3})[a-z]*\s+(\d{1,2})(?:\s*,?\s*(\d{4}))?")
_QTY_AFTER = re.compile(r"(.*?\S)\s+[x×]?\s*(\d+(?:\.\d+)?)")
_QTY_BEFORE = re.compile(r"(\d+(?:\.\d+)?)\s*[x×]?\s+(.*\S)")


def parse_date(text: str, today: date) -> date | None:
    """A date from 2026-11-20, today, tomorrow (bukas), "20 nov", "nov 20" or a weekday name
    (always the next one: "fri" on a Friday means a week from today). None if unreadable."""
    t = " ".join(text.strip().lower().replace(",", " ").split())
    if t in ("today", "ngayon"):
        return today
    if t in ("tomorrow", "bukas"):
        return today + timedelta(days=1)
    try:
        if m := _ISO.fullmatch(t):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _DAY_MONTH.fullmatch(t):
            day, mon, year = m[1], m[2], m[3]
        elif m := _MONTH_DAY.fullmatch(t):
            mon, day, year = m[1], m[2], m[3]
        else:
            if len(t) >= 3 and t[:3] in WEEKDAYS and WEEKDAYS_FULL.get(t[:3], "").startswith(t):
                ahead = (WEEKDAYS.index(t[:3]) - today.weekday()) % 7 or 7
                return today + timedelta(days=ahead)
            return None
        if mon not in MONTHS:
            return None
        return date(int(year) if year else today.year, MONTHS.index(mon) + 1, int(day))
    except ValueError:
        return None


def _find_product(name: str, products: list[Product]) -> Product | str:
    key = name.strip().lower()
    for p in products:
        if p.active and p.kind == "product" and p.product_id.lower() == key:
            return p
    match, near = match_product(name, products)
    if match is not None:
        return match
    hint = f" Closest is {near.name}." if near else ""
    return f"I don't know the product “{name}”.{hint}"


def price_and_total(qty: Decimal, unit_price: Decimal | None, product: Product) -> tuple[Decimal | None, Decimal | None]:
    price = unit_price if unit_price is not None else product.default_price
    return price, (_money(qty * price) if price is not None else None)


def _to_qty(value: Any) -> Decimal | str:
    try:
        qty = Decimal(str(value).strip())
    except InvalidOperation:
        return "the quantity isn't a number."
    if not qty.is_finite() or qty <= 0:
        return "the quantity must be more than 0."
    return qty if qty <= MAX_QTY else "that quantity is too big. Please check it."


def make_order(
    *, customer: str, product: Product, qty: Decimal, pickup: date, today: date, contact: str = "",
    address: str = "", fulfilment: str | None = None, unit_price: Decimal | None = None, **extra: Any,
) -> Order | str:
    """The Order for checked parts, or a short message. Shared by the Sheet poll and /order."""
    if not customer.strip():
        return "the customer name is missing."
    if pickup < today:
        return f"the pickup date {pickup.isoformat()} is in the past."
    kind = (fulfilment or ("delivery" if address.strip() else "pickup")).strip().lower()
    if kind not in ("pickup", "delivery"):
        return "fulfilment must be pickup or delivery."
    if kind == "delivery" and not address.strip():
        return "a delivery needs an address."
    if unit_price is not None and unit_price < 0:
        return "the unit price can't be negative."
    price, total = price_and_total(qty, unit_price, product)
    try:
        return Order(
            customer_name=customer.strip(), contact=contact.strip(), product_id=product.product_id,
            qty=qty, unit_price=price, total=total, pickup_date=pickup, fulfilment=kind,  # type: ignore[arg-type]
            address=address.strip(), **extra,
        )
    except ValidationError as exc:
        cols = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
        return f"check the {', '.join(cols)} column(s)."


# ---------- rows typed in the Sheet ----------


def parse_row(cells: list[Any], products: list[Product], today: date) -> Order | str:
    """A hand-typed orders row (blank order_id) as an Order, or why it can't be accepted.
    The product may be an id, name or alias; the date may also be text like "20 nov"."""
    headers = Order.headers()
    data = {h: from_cell(v) for h, v in zip(headers, list(cells) + [""] * (len(headers) - len(cells)))}
    if data["customer_name"] is None:
        return "the customer name is missing."
    if data["product_id"] is None:
        return "the product is missing."
    product = _find_product(str(data["product_id"]), products)
    if isinstance(product, str):
        return product
    if data["qty"] is None:
        return "the quantity is missing."
    qty = _to_qty(data["qty"])
    if isinstance(qty, str):
        return qty
    raw_date = data["pickup_date"]
    if raw_date is None:
        return "the pickup date is missing."
    if isinstance(raw_date, str):
        pickup = parse_date(raw_date, today)
    else:
        try:
            pickup = TypeAdapter(SheetDate).validate_python(raw_date)
        except ValidationError:
            pickup = None
    if pickup is None:
        return "I can't read the pickup date. Use a date like 2026-11-20."
    try:
        price = Decimal(str(data["unit_price"])) if data["unit_price"] is not None else None
    except InvalidOperation:
        return "the unit price isn't a number."
    extra = {k: data[k] for k in ("status", "payment_status", "amount_paid", "notes", "form_row") if data[k] is not None}
    result = make_order(
        customer=str(data["customer_name"]), product=product, qty=qty, pickup=pickup, today=today,
        contact="" if data["contact"] is None else str(data["contact"]),
        address="" if data["address"] is None else str(data["address"]),
        fulfilment=None if data["fulfilment"] is None else str(data["fulfilment"]),
        unit_price=price, **extra,
    )
    return result


def fills(order: Order, cells: list[Any]) -> dict[str, Any]:
    """The cells to write back into the typed row: every blank one gets the parsed value, and the
    product is rewritten as its id."""
    headers = Order.headers()
    padded = list(cells) + [""] * (len(headers) - len(cells))
    out: dict[str, Any] = {}
    for name, raw in zip(headers, padded):
        value = getattr(order, name)
        blank = from_cell(raw) is None
        if (blank and value is not None and value != "") or name == "product_id":
            out[name] = value
    return out


# ---------- /order ----------


def parse_command(text: str, products: list[Product], today: date) -> Order | str:
    """`customer | product qty | date | contact | address` -> a confirmed-to-be Order, or a message."""
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3 or len(parts) > 5 or not parts[0] or not parts[1] or not parts[2]:
        return SYNTAX
    customer, item, when, contact, address = (parts + ["", ""])[:5]
    if m := _QTY_AFTER.fullmatch(item):
        name, qty_text = m[1], m[2]
    elif m := _QTY_BEFORE.fullmatch(item):
        qty_text, name = m[1], m[2]
    else:
        return "I need a product and a quantity, like “ensaymada 12”."
    product = _find_product(name, products)
    if isinstance(product, str):
        return product
    qty = _to_qty(qty_text)
    if isinstance(qty, str):
        return qty[0].upper() + qty[1:]
    pickup = parse_date(when, today)
    if pickup is None:
        return "I can't read the date. Use 2026-11-20, today, tomorrow, 20 nov, or a weekday."
    result = make_order(
        customer=customer, product=product, qty=qty, pickup=pickup, today=today,
        contact=contact, address=address, status="confirmed",
    )
    return result if isinstance(result, Order) else result[0].upper() + result[1:]


# ---------- text ----------


def _day(day: date) -> str:
    today = clock.today()
    label = {today: " (today)", today + timedelta(days=1): " (tomorrow)"}.get(day, "")
    return f"{day:%a %b} {day.day}{label}"


def _money_line(order: Order) -> str:
    if order.total is None:
        return "price not set"
    paid = "paid" if order.payment_status == "paid" else order.payment_status
    return f"{_peso(order.total)} · {paid}"


def render_order(order: Order, product_name: str, title: str) -> str:
    kind = "Delivery" if order.fulfilment == "delivery" else "Pickup"
    lines = [
        bold(f"{title} {order.order_id}"),
        f"{esc(order.customer_name)} · {esc(product_name)} × {_qty(order.qty)}",
        f"{kind}: {esc(_day(order.pickup_date))}",
        f"{_money_line(order)} · {order.status}",
    ]
    if order.contact:
        lines.append(f"Contact: {esc(order.contact)}")
    if order.address:
        lines.append(f"Address: {esc(order.address)}")
    if order.notes:
        lines.append(f"Notes: {esc(order.notes)}")
    return "\n".join(lines)


def render_upcoming(orders: list[Order], products: list[Product]) -> str:
    today = clock.today()
    names = {p.product_id: p.name for p in products}
    live = sorted(
        (o for o in orders if o.pickup_date >= today and o.status in ("new", "confirmed")),
        key=lambda o: (o.pickup_date, o.received_at),
    )
    if not live:
        return "No upcoming orders."
    out = [bold("Upcoming orders")]
    current: date | None = None
    for o in live:
        if o.pickup_date != current:
            current = o.pickup_date
            out.append("")
            out.append(bold(_day(current)))
        out.append(order_line(o, names))
    return "\n".join(out)


def order_line(o: Order, names: dict[str, str]) -> str:
    """One bullet for an order in a list: customer, product, delivery, price, payment, confirmed."""
    bits = [esc(o.customer_name), f"{esc(names.get(o.product_id, o.product_id))} × {_qty(o.qty)}"]
    if o.fulfilment == "delivery":
        bits.append("delivery")
    if o.total is not None:
        bits.append(_peso(o.total))
    if o.payment_status != "paid":
        bits.append(o.payment_status)
    if o.status == "new":
        bits.append("not confirmed")
    return "• " + " · ".join(bits)


def mark_contacted(order: Order) -> str:
    """The notes text with today's "Contacted <date>" added once."""
    stamp = f"{CONTACTED} {clock.today().isoformat()}"
    if stamp in order.notes:
        return order.notes
    return f"{order.notes}; {stamp}" if order.notes else stamp
