"""Recipe deduction and low-stock checks, all plain code.

A sale deducts ingredients through `recipes`. A recipe line's item_id is either an inventory
item (deducted directly) or a prep's product_id (a filling/topping: its own recipe is per 1 g of
finished prep, and the line's qty is grams of it). Preps hold no stock, so they expand down to
raw ingredients at sale time.
"""

from decimal import Decimal

from albie.sheets.models import InventoryItem, Product, RecipeLine, Sale, StockMovement
from albie.entries import fmt_qty, stock_levels

MAX_DEPTH = 5
PRECISION = Decimal("0.001")


def _expand(
    product_id: str,
    qty: Decimal,
    by_product: dict[str, list[RecipeLine]],
    item_ids: set[str],
    preps: set[str],
    path: tuple[str, ...],
    out: dict[str, Decimal],
    problems: list[str],
    used_preps: dict[str, Decimal] | None = None,
) -> None:
    if product_id in path:
        problems.append(f"recipe loops back on itself ({' > '.join((*path, product_id))})")
        return
    if len(path) >= MAX_DEPTH:
        problems.append(f"recipe is nested more than {MAX_DEPTH} levels deep ({' > '.join(path)})")
        return
    for line in by_product.get(product_id, []):
        amount = qty * line.qty_base_per_unit
        if line.item_id in item_ids:
            out[line.item_id] = out.get(line.item_id, Decimal(0)) + amount
        elif line.item_id in preps:
            if used_preps is not None:
                used_preps[line.item_id] = used_preps.get(line.item_id, Decimal(0)) + amount
            _expand(line.item_id, amount, by_product, item_ids, preps, (*path, product_id), out, problems, used_preps)
        else:
            problems.append(f"'{line.item_id}' is not an inventory item or prep")


def expand(
    product_id: str,
    qty: Decimal,
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    used_preps: dict[str, Decimal] | None = None,
) -> tuple[dict[str, Decimal], list[str]]:
    """Raw ingredients used by `qty` of a product: {item_id: base units}, plus problems found.
    With any problem the amounts are dropped: a half-deducted sale is worse than none.
    If `used_preps` is given, it is filled with how much of each prep was used along the way."""
    by_product: dict[str, list[RecipeLine]] = {}
    for line in recipes:
        by_product.setdefault(line.product_id, []).append(line)
    out: dict[str, Decimal] = {}
    problems: list[str] = []
    _expand(
        product_id, qty, by_product, {i.item_id for i in items},
        {p.product_id for p in products if p.kind == "prep"}, (), out, problems, used_preps,
    )
    return ({}, list(dict.fromkeys(problems))) if problems else (out, [])


def has_recipe(product_id: str, recipes: list[RecipeLine]) -> bool:
    return any(r.product_id == product_id for r in recipes)


def deduction_movements(
    sales: list[Sale],
    recipes: list[RecipeLine],
    products: list[Product],
    items: list[InventoryItem],
    user_id: int,
) -> tuple[list[StockMovement], list[str]]:
    """One negative movement per ingredient per sale row, plus plain-language problems."""
    names = {p.product_id: p.name for p in products}
    movements: list[StockMovement] = []
    problems: list[str] = []
    for sale in sales:
        if not has_recipe(sale.product_id, recipes):
            continue  # already warned about on the card
        used, found = expand(sale.product_id, sale.qty, recipes, products, items)
        problems += [f"{names.get(sale.product_id, sale.product_id)}: {p}. Stock not deducted." for p in found]
        for item_id, amount in used.items():
            amount = amount.quantize(PRECISION)
            if amount == 0:
                continue
            movements.append(
                StockMovement(
                    effective_date=sale.sale_date,
                    item_id=item_id,
                    qty_delta_base=-amount,
                    reason="sale",
                    ref_type="sale",
                    ref_id=sale.sale_id,
                    user_id=user_id,
                )
            )
    return movements, list(dict.fromkeys(problems))


def low_stock_lines(
    new: list[StockMovement], items: list[InventoryItem], before: list[StockMovement]
) -> list[str]:
    """Items this sale touched that are now at or below their reorder level."""
    touched = {m.item_id for m in new}
    levels = stock_levels([*before, *new])
    out = []
    for item in items:
        if item.item_id in touched and item.reorder_level is not None and levels.get(item.item_id, Decimal(0)) <= item.reorder_level:
            out.append(
                f"{item.name}: {fmt_qty(levels.get(item.item_id, Decimal(0)), item.base_unit)} "
                f"(reorder at {fmt_qty(item.reorder_level, item.base_unit)})"
            )
    return out
