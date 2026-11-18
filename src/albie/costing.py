"""Recipe costing and scaling, all plain code. Nothing here writes to the Sheet.

Cost uses the most recent purchase price of each ingredient (what it costs to replace it today).
An item never bought through the bot falls back to its `inventory.pack_price` (÷ `pack_size_base`), if both are filled in.
Amounts come from `inventory.expand`, so preps, packaging and the loop/depth checks all apply.
Costs cover ingredients and packaging only: no labour, gas or electricity.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from albie.entries import fmt_qty, match_product, sellable_names, stock_levels
from albie.fmt import bold, esc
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
class CostResult:
    product: Product
    qty: Decimal
    lines: list[CostLine]
    total: Decimal
    missing: list[str]  # names of items with no price yet; the total leaves them out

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
) -> dict[str, Decimal] | str:
    if not has_recipe(product.product_id, recipes):
        return f"{product.name} has no recipe rows yet. Add them in the recipes tab."
    used, problems = expand(product.product_id, qty, recipes, products, items)
    if problems:
        return f"{product.name}: {'; '.join(problems)}. Fix it in the recipes tab."
    return used


def cost_product(
    product: Product,
    qty: Decimal,
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    prices: dict[str, Decimal],
) -> CostResult | str:
    used = _raw_amounts(product, qty, recipes, products, items)
    if isinstance(used, str):
        return used
    by_id = {i.item_id: i for i in items}
    lines: list[CostLine] = []
    for item_id, amount in used.items():
        item = by_id[item_id]
        price = prices.get(item_id)
        from_sheet = price is None and pack_price_per_base(item) is not None
        if from_sheet:
            price = pack_price_per_base(item)
        lines.append(CostLine(item, amount, price, None if price is None else amount * price, from_sheet))
    lines.sort(key=lambda ln: (ln.cost is None, -(ln.cost or Decimal(0))))
    total = sum((ln.cost for ln in lines if ln.cost is not None), Decimal(0))
    return CostResult(product, qty, lines, total, [ln.item.name for ln in lines if ln.cost is None])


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


def scale_product(
    product: Product,
    qty: Decimal,
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    movements: list[StockMovement],
) -> ScaleResult | str:
    used = _raw_amounts(product, qty, recipes, products, items)
    if isinstance(used, str):
        return used
    by_id = {i.item_id: i for i in items}
    levels = stock_levels(movements)
    lines = [ScaleLine(by_id[i], amount, levels.get(i, Decimal(0))) for i, amount in used.items()]
    lines.sort(key=lambda ln: (ln.item.kind != "ingredient", ln.item.name.casefold()))
    return ScaleResult(product, qty, lines)


def render_scale(r: ScaleResult) -> str:
    out = [bold(f"For {_qty(r.qty)} × {r.product.name}:")]
    for ln in r.lines:
        unit = ln.item.base_unit
        line = f"• {esc(ln.item.name)}: {fmt_qty(ln.needed, unit)}"
        if ln.short > 0:
            line += f" ⚠️ short by {fmt_qty(ln.short, unit)} (have {fmt_qty(max(ln.have, Decimal(0)), unit)})"
        out.append(line)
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
