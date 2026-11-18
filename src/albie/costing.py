"""Recipe costing and scaling, all plain code. Nothing here writes to the Sheet.

Cost uses the most recent purchase price of each ingredient (what it costs to replace it today).
An item never bought through the bot falls back to its `inventory.pack_price` (÷ `pack_size_base`), if both are filled in.
Amounts come from `inventory.expand`, so preps, packaging and the loop/depth checks all apply.
Costs cover ingredients and packaging only: no labour, gas or electricity.
"""

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from albie.fmt import bold, esc
from albie.entries import fmt_qty, match_product, sellable_names, stock_levels
from albie.inventory import expand, has_recipe
from albie.receipts import _money, _peso, _qty
from albie.sheets.models import InventoryItem, Product, Purchase, RecipeLine, StockMovement

MAX_QTY = Decimal(10_000)


def item_prices(purchases: list[Purchase]) -> dict[str, Decimal]:
    """Price per base unit of each item: line_total / qty_base of its latest purchase.

    Reversal rows and the purchases they cancel are ignored, as are expense-only lines.
    """
    reversed_ids = {p.reverses_purchase_id for p in purchases if p.reverses_purchase_id}
    latest: dict[str, Purchase] = {}
    for p in purchases:
        if p.reverses_purchase_id or p.purchase_id in reversed_ids:
            continue
        if not p.item_id or p.qty_base is None or p.qty_base <= 0 or p.line_total <= 0:
            continue
        best = latest.get(p.item_id)
        if best is None or (p.purchase_date, p.created_at) > (best.purchase_date, best.created_at):
            latest[p.item_id] = p
    return {item_id: p.line_total / p.qty_base for item_id, p in latest.items()}


def pack_price_per_base(item: InventoryItem) -> Decimal | None:
    """Price per base unit from the item's own pack price; None unless both numbers are positive."""
    if item.pack_price and item.pack_price > 0 and item.pack_size_base and item.pack_size_base > 0:
        return item.pack_price / item.pack_size_base
    return None


def find_product(name: str, products: list[Product]) -> Product | str:
    """The sellable product the user means, or a short message to show them."""
    found, near = match_product(name, products)
    if found is not None:
        return found
    if near is not None:
        return f"I don't know '{name}'. Did you mean {near.name}?"
    known = ", ".join(sellable_names(products)) or "none yet"
    return f"I don't know '{name}'. Products: {known}."


@dataclass
class CostLine:
    item: InventoryItem
    amount: Decimal  # base units, for the whole quantity
    price: Decimal | None  # per base unit; None = no purchase and no pack_price
    cost: Decimal | None
    from_sheet: bool = False  # price came from inventory.pack_price, not a purchase


@dataclass
class PrepLine:
    """A prep used along the way (a dough, a filling) and, if its batch yield is known, what one batch holds."""

    prep: Product
    amount: Decimal  # grams of the prep this order needs
    batch: dict[str, Decimal]  # raw item_id -> amount in ONE batch; empty without a batch yield
    batch_cost: Decimal | None = None  # cost of one batch; None when unknown
    batch_incomplete: bool = False  # some ingredient in the batch has no price

    @property
    def batch_yield(self) -> Decimal | None:
        y = self.prep.batch_yield
        return y if y is not None and y > 0 else None

    @property
    def batches(self) -> Decimal | None:
        return None if self.batch_yield is None else self.amount / self.batch_yield


@dataclass
class CostResult:
    product: Product
    qty: Decimal
    lines: list[CostLine]
    total: Decimal
    missing: list[str]  # names of items with no price yet; the total leaves them out
    preps: list[PrepLine] = field(default_factory=list)

    @property
    def each(self) -> Decimal:
        return self.total / self.qty

    @property
    def margin(self) -> Decimal | None:
        """Share of the selling price left after ingredient cost; None when it can't be said."""
        price = self.product.default_price
        if not price or self.missing:
            return None
        return (price - self.each) / price


def _raw_amounts(
    product: Product, qty: Decimal, recipes: list[RecipeLine], products: list[Product], items: list[InventoryItem]
) -> tuple[dict[str, Decimal], list[PrepLine]] | str:
    if not has_recipe(product.product_id, recipes):
        return f"{product.name} has no recipe rows yet. Add them in the recipes tab."
    used_preps: dict[str, Decimal] = {}
    used, problems = expand(product.product_id, qty, recipes, products, items, used_preps)
    if problems:
        return f"{product.name}: {'; '.join(problems)}. Fix it in the recipes tab."
    by_id = {p.product_id: p for p in products}
    preps = []
    for prep_id, amount in used_preps.items():
        line = PrepLine(by_id[prep_id], amount, {})
        if line.batch_yield is not None:
            line.batch, _ = expand(prep_id, line.batch_yield, recipes, products, items)
        preps.append(line)
    preps.sort(key=lambda p: p.prep.name.casefold())
    return used, preps


def _price(item: InventoryItem, prices: dict[str, Decimal]) -> tuple[Decimal | None, bool]:
    """(price per base unit, came from pack_price). Purchases win over the set price."""
    price = prices.get(item.item_id)
    if price is not None:
        return price, False
    fallback = pack_price_per_base(item)
    return fallback, fallback is not None


def cost_product(
    product: Product,
    qty: Decimal,
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    prices: dict[str, Decimal],
) -> CostResult | str:
    raw = _raw_amounts(product, qty, recipes, products, items)
    if isinstance(raw, str):
        return raw
    used, preps = raw
    by_id = {i.item_id: i for i in items}
    lines: list[CostLine] = []
    for item_id, amount in used.items():
        item = by_id[item_id]
        price, from_sheet = _price(item, prices)
        lines.append(CostLine(item, amount, price, None if price is None else amount * price, from_sheet))
    for p in preps:
        known = [(a, _price(by_id[i], prices)[0]) for i, a in p.batch.items()]
        if known:
            p.batch_cost = sum((a * pr for a, pr in known if pr is not None), Decimal(0))
            p.batch_incomplete = any(pr is None for _, pr in known)
    lines.sort(key=lambda ln: (ln.cost is None, -(ln.cost or Decimal(0))))
    total = sum((ln.cost for ln in lines if ln.cost is not None), Decimal(0))
    return CostResult(product, qty, lines, total, [ln.item.name for ln in lines if ln.cost is None], preps)


def render_cost(r: CostResult) -> str:
    out = [bold(f"{r.product.name} × {_qty(r.qty)}" if r.qty != 1 else r.product.name)]
    for ln in r.lines:
        what = fmt_qty(ln.amount, ln.item.base_unit)
        if ln.cost is None:
            out.append(f"• {esc(ln.item.name)}: {what} (no price yet)")
        else:
            out.append(f"• {esc(ln.item.name)}: {what} = {_peso(_money(ln.cost))}{' (set price)' if ln.from_sheet else ''}")
    summary = f"Total {_peso(_money(r.total))}"
    if r.qty != 1:
        summary += f" · {_peso(_money(r.each))} each"
    out.append(bold(summary))
    for p in r.preps:
        if p.batch_cost is not None:
            note = " (some prices missing)" if p.batch_incomplete else ""
            out.append(f"1 batch of {esc(p.prep.name)} ({fmt_qty(p.batch_yield, 'g')}): {_peso(_money(p.batch_cost))}{note}")
    if r.product.default_price:
        out.append(f"Selling price {_peso(r.product.default_price)}" + (f" · margin {(r.margin * 100).quantize(Decimal(1), ROUND_HALF_UP)}%" if r.margin is not None else ""))
    if r.missing:
        out.append(f"⚠️ No price yet for {esc(', '.join(r.missing))}, so the cost is understated.")
    if any(ln.from_sheet for ln in r.lines):
        out.append("(set price) = no purchase logged yet, so the pack_price from the inventory tab is used.")
    out.append("Ingredients and packaging at the latest purchase prices. No labour, gas or electricity.")
    return "\n".join(out)


@dataclass
class ScaleLine:
    item: InventoryItem
    needed: Decimal
    have: Decimal

    @property
    def short(self) -> Decimal:
        return max(self.needed - self.have, Decimal(0))


@dataclass
class ScaleResult:
    product: Product
    qty: Decimal
    lines: list[ScaleLine]
    preps: list[PrepLine] = field(default_factory=list)


def scale_product(
    product: Product,
    qty: Decimal,
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    movements: list[StockMovement],
) -> ScaleResult | str:
    raw = _raw_amounts(product, qty, recipes, products, items)
    if isinstance(raw, str):
        return raw
    used, preps = raw
    by_id = {i.item_id: i for i in items}
    levels = stock_levels(movements)
    lines = [ScaleLine(by_id[i], amount, levels.get(i, Decimal(0))) for i, amount in used.items()]
    lines.sort(key=lambda ln: (ln.item.kind != "ingredient", ln.item.name.casefold()))
    return ScaleResult(product, qty, lines, preps)


def _whole(amount: Decimal, unit: str) -> str:
    """A batch ingredient to the nearest whole g, ml or piece. Something tiny shows as <1, never 0."""
    whole = amount.quantize(Decimal(1), ROUND_HALF_UP)
    return fmt_qty(whole, unit) if whole > 0 or amount <= 0 else f"<1 {unit}"


def _batches(p: PrepLine) -> str:
    count = p.batches.quantize(Decimal("0.1"), ROUND_HALF_UP)
    return f"{_qty(count)} {'batch' if count == 1 else 'batches'} of {fmt_qty(p.batch_yield, 'g')}"


def render_scale(r: ScaleResult) -> str:
    out = [bold(f"For {_qty(r.qty)} × {r.product.name}:")]
    for ln in r.lines:
        unit = ln.item.base_unit
        line = f"• {esc(ln.item.name)}: {fmt_qty(ln.needed, unit)}"
        if ln.short > 0:
            line += f" ⚠️ short by {fmt_qty(ln.short, unit)} (have {fmt_qty(max(ln.have, Decimal(0)), unit)})"
        out.append(line)
    names = {ln.item.item_id: ln.item for ln in r.lines}
    for p in r.preps:
        out.append("")
        head = f"{esc(p.prep.name)}: {fmt_qty(p.amount, 'g')}"
        out.append(head + (f" = {_batches(p)}" if p.batches is not None else ""))
        if p.batch:
            out.append("  1 batch:")
            for i, a in sorted(((i, a) for i, a in p.batch.items() if i in names), key=lambda kv: names[kv[0]].name.casefold()):
                out.append(f"  • {esc(names[i].name)}: {_whole(a, names[i].base_unit)}")
    short = [ln for ln in r.lines if ln.short > 0]
    out.append("Stock covers all of it." if not short else f"{len(short)} item(s) short, based on recorded stock.")
    return "\n".join(out)


def parse_args(args: list[str]) -> tuple[str, Decimal | None]:
    """'/cost sweet bun 50' -> ('sweet bun', 50). A trailing number is the quantity."""
    words = list(args)
    qty: Decimal | None = None
    if len(words) > 1:
        try:
            qty = Decimal(words[-1].replace(",", "."))
            words.pop()
        except InvalidOperation:
            qty = None
    return " ".join(words), qty
