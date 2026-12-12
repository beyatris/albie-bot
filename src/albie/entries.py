"""Free-text logging, all deterministic: tool input schemas, sale and stock-adjustment drafts,
stock levels, the weekly numbers, and the rows written on Confirm.

The model only fills in the tool inputs below. Every price total, unit conversion and stock
figure is computed here.
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel, Field

from albie import clock
from albie.fmt import bold, esc, plain
from albie.receipts import ReceiptLine, _money, _peso, _qty, match_item, normalise, to_base
from albie.sheets import RowUpdate
from albie.sheets.models import InventoryItem, Product, Purchase, RecipeLine, Sale, StockMovement

Date = date  # fields named `date` shadow the type inside the class body
PRODUCT_MATCH = 0.85
DUPLICATE_WINDOW = timedelta(minutes=10)
OLD_DATE_DAYS = 30  # warn on cards dated further back than this
BIG_SALE_FACTOR = 5  # warn when a line is this many times the biggest earlier sale of the product
NEAR_MATCH = 0.6
MATCH_MARGIN = 0.05

# ---------- what the model sends to the tools ----------


class SaleLineIn(BaseModel):
    product: str = Field(max_length=100)  # as the user said it
    qty: Decimal = Field(gt=0, le=10_000)
    unit_price: Decimal | None = Field(default=None, ge=0, le=1_000_000)  # per piece; blank = default price


class ProposeSale(BaseModel):
    date: Date | None = None  # YYYY-MM-DD; blank = today
    lines: list[SaleLineIn] = Field(min_length=1, max_length=20)
    note: str = Field(default="", max_length=200)


class ProposePurchase(BaseModel):
    date: Date | None = None
    vendor: str = Field(default="", max_length=100)
    lines: list[ReceiptLine] = Field(min_length=1, max_length=30)


class ProposeAdjustment(BaseModel):
    item: str = Field(max_length=100)
    mode: Literal["add", "remove", "count"]  # count = "we now have <qty>"
    qty: Decimal = Field(ge=0, le=10_000_000)
    unit: str = Field(default="", max_length=20)  # as the user said it: kg, g, pcs, tray...
    reason: Literal["adjustment", "experiment"] = "adjustment"  # experiment = recipe testing
    date: Date | None = None
    note: str = Field(default="", max_length=200)


class GetStock(BaseModel):
    item: str = Field(default="", max_length=100)  # blank = everything


class GetWeekSummary(BaseModel):
    days: int = Field(default=7, ge=1, le=31)


class GetRecipeCost(BaseModel):
    product: str = Field(max_length=100)
    qty: Decimal = Field(default=Decimal(1), gt=0, le=10_000)  # pieces; the cost is for this many


class ScaleRecipe(BaseModel):
    product: str = Field(max_length=100)
    qty: Decimal = Field(gt=0, le=10_000)  # pieces to make; returns ingredients needed and stock check


# ---------- display ----------


def fmt_qty(qty: Decimal, unit: str) -> str:
    """Base units for humans: 12500 g -> "12.5 kg"."""
    if unit in ("g", "ml") and abs(qty) >= 1000:
        qty, unit = qty / 1000, "kg" if unit == "g" else "L"
    return f"{_qty(qty.quantize(Decimal('0.001')))} {unit}"


def _when(day: date) -> str:
    today = clock.today()
    label = {today: " (today)", today - timedelta(days=1): " (yesterday)"}.get(day, "")
    return f"{day.isoformat()}{label}"


# ---------- products ----------


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+", text)


def match_product(name: str, products: list[Product]) -> tuple[Product | None, Product | None]:
    """(match, near). A match is an exact name/alias, or a typo-level guess that is safe: the
    numbers in the name agree ("10pcs" is never read as "35pcs") and no other product is close.
    Otherwise match is None, and near is the closest product to ask the user about, if any."""
    want = normalise(name)
    scored: list[tuple[float, str, Product]] = []
    for product in products:
        if not product.active or product.kind != "product":
            continue
        best: tuple[float, str] = (0.0, "")
        for cand in (normalise(x) for x in [product.name, *product.aliases.split(",")]):
            if not cand:
                continue
            if cand == want:
                return product, None
            score = SequenceMatcher(None, want, cand).ratio()
            if score > best[0]:
                best = (score, cand)
        scored.append((best[0], best[1], product))
    scored.sort(key=lambda t: t[0], reverse=True)
    if not scored:
        return None, None
    top_score, top_cand, top = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if top_score >= PRODUCT_MATCH and _digits(want) == _digits(top_cand) and top_score - runner_up >= MATCH_MARGIN:
        return top, None
    return None, (top if top_score >= NEAR_MATCH else None)


def sellable_names(products: list[Product]) -> list[str]:
    """Names with their aliases, e.g. "Crinkles 10pcs (aka tub crinkles)", so the model can pick the right row."""
    out = []
    for p in products:
        if p.active and p.kind == "product":
            aliases = ", ".join(a.strip() for a in p.aliases.split(",") if a.strip())
            out.append(f"{p.name} (aka {aliases})" if aliases else p.name)
    return out


# ---------- sale draft ----------


@dataclass
class SaleLine:
    product: Product
    qty: Decimal
    unit_price: Decimal

    @property
    def total(self) -> Decimal:
        return _money(self.qty * self.unit_price)


@dataclass
class SaleDraft:
    sale_date: date
    lines: list[SaleLine]
    note: str = ""
    warnings: list[str] = field(default_factory=list)
    source: Literal["text", "checkin"] = "text"

    @property
    def total(self) -> Decimal:
        return sum((ln.total for ln in self.lines), Decimal(0))


def make_sale_draft(
    args: ProposeSale, products: list[Product], existing: list[Sale], recipes: list[RecipeLine] | None = None
) -> SaleDraft | str:
    """The draft, or a plain-language problem for the model to resolve with the user."""
    day = args.date or clock.today()
    if day > clock.today():
        return f"{day.isoformat()} is in the future. Ask the user which date they mean."
    lines: list[SaleLine] = []
    for raw in args.lines:
        product, near = match_product(raw.product, products)
        if product is None:
            if near is not None:
                return (
                    f"No exact match for '{raw.product}'. Closest is '{near.name}'. Ask the user if they mean it; "
                    f"don't guess. Known products: {', '.join(sellable_names(products))}."
                )
            return f"No product matches '{raw.product}'. Known products: {', '.join(sellable_names(products))}."
        price = raw.unit_price if raw.unit_price is not None else product.default_price
        if price is None:
            return f"{product.name} has no default price and the user gave none. Ask for the price."
        lines.append(SaleLine(product, raw.qty, price))
    draft = SaleDraft(day, lines, args.note)
    draft.warnings += _old_date_warning(day)
    if recipes is not None:
        with_recipe = {r.product_id for r in recipes}
        for name in dict.fromkeys(ln.product.name for ln in lines if ln.product.product_id not in with_recipe):
            draft.warnings.append(f"No recipe for {name}, so ingredients won't be deducted from stock.")
    for ln in lines:
        earlier = [x.qty for x in existing if x.product_id == ln.product.product_id and not x.reverses_sale_id]
        if earlier and ln.qty > BIG_SALE_FACTOR * max(earlier):
            draft.warnings.append(
                f"{_qty(ln.qty)} {ln.product.name} is far more than ever sold at once (biggest so far: {_qty(max(earlier))}). Typo?"
            )
    cutoff = clock.now() - DUPLICATE_WINDOW
    recent = [s for s in existing if s.created_at >= cutoff and not s.reverses_sale_id and s.sale_date == day]
    if any(
        s.product_id == ln.product.product_id and s.qty == ln.qty and s.unit_price == _money(ln.unit_price)
        for ln in lines
        for s in recent
    ):
        draft.warnings.append("The same sale was logged in the last 10 minutes. Cancel this if it's a repeat.")
    return draft


def _old_date_warning(day: date) -> list[str]:
    age = (clock.today() - day).days
    return [f"This is dated {age} days ago. Check the date."] if age > OLD_DATE_DAYS else []


def render_sale(draft: SaleDraft) -> str:
    out = [bold(f"Sale · {_when(draft.sale_date)}")]
    for ln in draft.lines:
        out.append(f"• {_qty(ln.qty)} × {esc(ln.product.name)} @ {_peso(_money(ln.unit_price))} = {_peso(ln.total)}")
    out.append("\n" + bold(f"Total {_peso(draft.total)}"))
    if draft.note:
        out.append(f"Note: {esc(draft.note)}")
    out += [f"⚠️ {esc(w)}" for w in draft.warnings]
    return "\n".join(out)


def build_sale_rows(draft: SaleDraft, user_id: int) -> list[Sale]:
    return [
        Sale(
            sale_date=draft.sale_date,
            product_id=ln.product.product_id,
            qty=ln.qty,
            unit_price=_money(ln.unit_price),
            total=ln.total,
            source=draft.source,
            note=draft.note,
            user_id=user_id,
        )
        for ln in draft.lines
    ]


# ---------- stock ----------


def stock_levels(movements: list[StockMovement]) -> dict[str, Decimal]:
    """Current stock per item: the sum of every movement, reversals included."""
    levels: dict[str, Decimal] = {}
    for m in movements:
        levels[m.item_id] = levels.get(m.item_id, Decimal(0)) + m.qty_delta_base
    return levels


def counted_ago(item: InventoryItem) -> str:
    if item.last_counted_at is None:
        return "never counted"
    days = (clock.today() - item.last_counted_at.date()).days
    return "counted today" if days <= 0 else f"counted {days} day{'s' if days != 1 else ''} ago"


def stock_report(items: list[InventoryItem], movements: list[StockMovement], query: str = "") -> list[dict]:
    levels = stock_levels(movements)
    if query:
        found, _ = match_item(query, items)
        items = [found] if found else []
    out = []
    for item in sorted(items, key=lambda i: (i.kind != "ingredient", i.name.casefold())):
        qty = levels.get(item.item_id, Decimal(0))
        row = {"item": item.name, "kind": item.kind, "stock": fmt_qty(qty, item.base_unit)}
        if item.reorder_level is not None:
            row["reorder_level"] = fmt_qty(item.reorder_level, item.base_unit)
            row["low"] = qty <= item.reorder_level
        row["last_counted"] = counted_ago(item)
        out.append(row)
    return out


def render_stock(rows: list[dict]) -> str:
    """Ingredients, then packaging (each alphabetical). Headings only when both are present."""
    if not rows:
        return "No matching inventory item."

    def line(r: dict) -> str:
        return f"{'⚠️ ' if r.get('low') else ''}{esc(r['item'])}: {r['stock']} · {r['last_counted']}"

    groups = [("Ingredients", "ingredient"), ("Packaging", "packaging")]
    present = [(title, [r for r in rows if r["kind"] == kind]) for title, kind in groups]
    present = [(title, rs) for title, rs in present if rs]
    if len(present) == 1:
        return "\n".join(line(r) for r in present[0][1])
    return "\n\n".join(f"{bold(title)}\n" + "\n".join(line(r) for r in rs) for title, rs in present)


def week_summary(sales: list[Sale], purchases: list[Purchase], days: int) -> dict:
    """Plain totals for the last `days` days, today included. Reversal rows are negative, so sums hold."""
    since = clock.today() - timedelta(days=days - 1)
    by_product: dict[str, list[Decimal]] = {}
    for s in sales:
        if s.sale_date >= since:
            qty_total = by_product.setdefault(s.product_id, [Decimal(0), Decimal(0)])
            qty_total[0] += s.qty
            qty_total[1] += s.total
    by_category: dict[str, Decimal] = {}
    for p in purchases:
        if p.purchase_date >= since:
            by_category[p.category or "uncategorised"] = by_category.get(p.category or "uncategorised", Decimal(0)) + p.line_total
    return {
        "from": since.isoformat(),
        "to": clock.today().isoformat(),
        "sales_by_product_id": {k: {"qty": float(v[0]), "revenue": float(v[1])} for k, v in by_product.items()},
        "sales_total": float(sum((v[1] for v in by_product.values()), Decimal(0))),
        "expenses_by_category": {k: float(v) for k, v in by_category.items()},
        "expenses_total": float(sum(by_category.values(), Decimal(0))),
    }


# ---------- stock adjustment draft ----------


@dataclass
class AdjustmentDraft:
    item: InventoryItem
    delta_base: Decimal
    reason: Literal["adjustment", "count_correction", "experiment"]
    effective_date: date
    before: Decimal
    counted: Decimal | None = None  # set in count mode: the new stock level
    note: str = ""
    warnings: list[str] = field(default_factory=list)


def make_adjustment_draft(
    args: ProposeAdjustment, items: list[InventoryItem], movements: list[StockMovement]
) -> AdjustmentDraft | str:
    day = args.date or clock.today()
    if day > clock.today():
        return f"{day.isoformat()} is in the future. Ask the user which date they mean."
    item, exact = match_item(args.item, items)
    if item is None:
        return f"No inventory item matches '{args.item}'. Known items: {', '.join(i.name for i in items)}."
    if not exact:
        return (
            f"No exact match for '{args.item}'. Closest is '{item.name}'. Ask the user if they mean it; "
            f"don't guess. Known items: {', '.join(i.name for i in items)}."
        )
    if args.qty == 0:
        qty_base = Decimal(0)
        if args.mode != "count":
            return "Quantity must be more than zero."
    else:
        line = ReceiptLine(description=item.name, qty=args.qty, unit=args.unit, line_total=0, category="other")
        converted = to_base(line, item)
        if converted is None:
            return f"Can't convert '{args.unit or 'no unit'}' to {item.base_unit} for {item.name}. Ask the user for grams, ml or pieces."
        qty_base = converted
    before = stock_levels(movements).get(item.item_id, Decimal(0))
    if args.mode == "count":
        draft = AdjustmentDraft(item, qty_base - before, "count_correction", day, before, qty_base, args.note)
    else:
        delta = qty_base if args.mode == "add" else -qty_base
        draft = AdjustmentDraft(item, delta, args.reason, day, before, None, args.note)
        if before + delta < 0:
            draft.warnings.append(
                f"Records show only {fmt_qty(before, item.base_unit)}, so stock would go below zero. "
                "If that's not right, Cancel and log a count or the missing purchase first."
            )
    draft.warnings += _old_date_warning(day)
    return draft


def refresh_count(draft: AdjustmentDraft, movements: list[StockMovement]) -> bool:
    """A count means "stock is now X". If other movements landed since the card was made, redo the
    difference against today's records. Returns True if it changed."""
    if draft.counted is None:
        return False
    before = stock_levels(movements).get(draft.item.item_id, Decimal(0))
    if before == draft.before:
        return False
    draft.before, draft.delta_base = before, draft.counted - before
    return True


def render_adjustment(draft: AdjustmentDraft) -> str:
    unit = draft.item.base_unit
    sign = "+" if draft.delta_base >= 0 else "−"
    change = f"{sign}{fmt_qty(abs(draft.delta_base), unit)}"
    if draft.counted is not None:
        head = f"{bold(f'Stock count · {_when(draft.effective_date)}')}\n{esc(draft.item.name)}: counted {fmt_qty(draft.counted, unit)}"
        head += f" (records had {fmt_qty(draft.before, unit)}) → {change}"
    else:
        head = f"{bold(f'Stock adjustment · {_when(draft.effective_date)}')}\n{esc(draft.item.name)}: {change} ({draft.reason})"
        head += f"\nNow {fmt_qty(draft.before + draft.delta_base, unit)} (was {fmt_qty(draft.before, unit)})"
    out = head + (f"\nNote: {esc(draft.note)}" if draft.note else "")
    return out + "".join(f"\n⚠️ {esc(w)}" for w in draft.warnings)


def build_adjustment_rows(
    draft: AdjustmentDraft, user_id: int
) -> tuple[list[StockMovement], list[RowUpdate]]:
    movements = []
    if draft.delta_base != 0:
        movements.append(
            StockMovement(
                effective_date=draft.effective_date,
                item_id=draft.item.item_id,
                qty_delta_base=draft.delta_base,
                reason=draft.reason,
                ref_type="adjustment",
                note=draft.note,
                user_id=user_id,
            )
        )
    updates = []
    if draft.counted is not None:  # a count, even one that matches the records, resets "last counted"
        updates.append(RowUpdate(InventoryItem, draft.item.item_id, {"last_counted_at": clock.now()}))
    return movements, updates


# ---------- what the model sees about a draft it is asked to correct ----------

def describe(draft: SaleDraft | AdjustmentDraft) -> str:
    """The card text, flattened, for the model to read when the user taps Edit."""
    text = render_sale(draft) if isinstance(draft, SaleDraft) else render_adjustment(draft)
    return " ".join(plain(text).split())
