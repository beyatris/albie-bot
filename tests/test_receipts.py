from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from albie import clock, receipts
from albie.receipts import ReceiptExtraction, ReceiptLine
from albie.sheets.models import InventoryItem, Purchase, StockMovement

ITEMS = [
    InventoryItem(item_id="choco", name="Chocolate powder", aliases="milo choco, milo", base_unit="g"),
    InventoryItem(item_id="flour-bread", name="Bread flour", aliases="first class flour, harina",
                  base_unit="g", pack_size_base=D(25000)),
    InventoryItem(item_id="butter", name="Butter", aliases="buttercup", base_unit="g"),
    InventoryItem(item_id="eggs", name="Eggs", aliases="itlog", base_unit="pcs"),
    InventoryItem(item_id="eggs-tray", name="Eggs tray", base_unit="pcs", pack_size_base=D(30)),
    InventoryItem(item_id="milk", name="Fresh milk", base_unit="ml"),
    InventoryItem(item_id="oil", name="Cooking oil", base_unit="g", density_g_per_ml=D("0.92")),
    InventoryItem(item_id="box-s", name="Small box", base_unit="pcs", kind="packaging"),
]


def line(desc, qty=1, unit="", total=100, size=None, size_unit="", category="ingredients", **kw):
    return ReceiptLine(description=desc, qty=D(qty), unit=unit, line_total=D(total),
                       size=D(size) if size else None, size_unit=size_unit, category=category, **kw)


def ext(lines, total=None, vendor="Puregold", when=date(2026, 11, 10)):
    total = sum(l.line_total for l in lines) if total is None else D(total)
    return ReceiptExtraction(is_receipt=True, vendor=vendor, date=when, lines=lines, total=total)


def draft(e, **kw):
    return receipts.make_draft(e, ITEMS, flagged=False, existing=[], **kw)


# ---------- matching ----------

@pytest.mark.parametrize("text,item,exact", [
    ("FIRST CLASS FLOUR 25KG", "flour-bread", True),   # alias inside a longer description
    ("HARINA", "flour-bread", True),                    # Filipino alias
    ("Itlog Medium", "eggs", True),
    ("BUTER 225G", "butter", False),                    # faded print: close, not exact
    ("Fresh Mik 1L", "milk", False),
    ("LPG REFILL", None, False),                        # nothing close
])
def test_match(text, item, exact):
    found, is_exact = receipts.match_item(text, ITEMS)
    assert (found.item_id if found else None) == item
    assert is_exact == exact


# ---------- unit conversion ----------

@pytest.mark.parametrize("l,item,expected", [
    (line("flour", 2, "kg"), "flour-bread", 2000),
    (line("flour", 1, "sack"), "flour-bread", 25000),                       # pack size from the Sheet
    (line("butter", 4, "pack", size=225, size_unit="g"), "butter", 900),
    (line("eggs", 2, "dozen"), "eggs", 24),
    (line("eggs", 30, ""), "eggs", 30),
    (line("eggs", 2, "tray"), "eggs-tray", 60),                              # tray size from the Sheet
    (line("eggs", 30, ""), "eggs-tray", 30),                                 # no unit: pieces, not 30 trays
    (line("milk", 2, "L"), "milk", 2000),
    (line("butter", 1, "kg"), "butter", 1000),
    (line("butter", 1, "L"), "butter", None),                                # wrong dimension
    (line("butter", 1, "pack"), "butter", None),                             # no pack size known
    # size printed in the description, model reported it as pieces
    (line("MILO CHOCO 1KG", 1, "pc"), "choco", 1000),
    (line("MILO CHOCO 1KG", 3, "pcs"), "choco", 3000),
    (line("MILO CHOCO 1KG", 2, ""), "choco", 2000),
    (line("MILO CHOCO 500g", 2, "pack"), "choco", 1000),
    (line("MILO CHOCO 1.5 KG", 1, "pc"), "choco", 1500),
    (line("MILO CHOCO 1KG", 1, "kg"), "choco", 1000),                        # unit already says kg: no double count
    (line("MILO CHOCO 1KG", 1, "pc", size=1, size_unit="kg"), "choco", 1000),  # model read the size itself
    (line("MILO CHOCO", 1, "pc"), "choco", None),                            # nothing to go on: no stock change
    (line("flour", 1, "pc"), "flour-bread", 25000),                          # a piece of a pack-sized item = one pack
])
def test_to_base(l, item, expected):
    got = receipts.to_base(l, next(i for i in ITEMS if i.item_id == item))
    assert got == (None if expected is None else D(expected))


# ---------- sums ----------

def test_sums():
    assert receipts.sums_ok(ext([line("a", total=100), line("b", total=50)]))
    assert not receipts.sums_ok(ext([line("a", total=100)], total=120))
    assert receipts.sum_problem(ext([line("a", total=100)], total=120))
    # a discount line is negative
    assert receipts.sums_ok(ext([line("a", total=100), line("disc", total=-10)], total=90))


# ---------- drafts ----------

def test_future_and_missing_dates_become_today_with_a_note():
    d = draft(ext([line("a")], when=clock.today() + timedelta(days=3)))
    assert d.receipt_date == clock.today() and d.notes
    d = draft(ext([line("a")], when=None))
    assert d.receipt_date == clock.today() and d.notes


def test_backdated_receipt_keeps_its_date():
    assert draft(ext([line("a")], when=date(2026, 10, 1))).receipt_date == date(2026, 10, 1)


def test_duplicate_detected_by_vendor_date_total():
    e = ext([line("a", total=100)])
    old = Purchase(purchase_date=date(2026, 11, 10), vendor="PUREGOLD", line_total=D(100), receipt_total=D(100))
    assert receipts.make_draft(e, ITEMS, flagged=False, existing=[old]).duplicate
    reversed_ = old.model_copy(update={"reverses_purchase_id": "P-1"})
    assert not receipts.make_draft(e, ITEMS, flagged=False, existing=[reversed_]).duplicate


def test_categories_come_from_item_kind_else_model_guess():
    d = draft(ext([line("Small box", 10, "pc", category="supplies"), line("harina", 1, "sack", category="other"),
                   line("Gas", category="fuel")]))
    assert [l.category for l in d.lines()] == ["packaging", "ingredients", "fuel"]


def test_rejecting_a_suggestion_makes_it_expense_only():
    d = draft(ext([line("BUTER 225G", 1, "pc", size=225, size_unit="g", category="ingredients")]))
    assert d.lines()[0].item.item_id == "butter" and receipts.suggested_indices(d) == [(1, "Butter")]
    assert receipts.reject_line(d, 1)
    assert d.lines()[0].item is None and d.lines()[0].category == "ingredients"
    assert not receipts.reject_line(d, 5)


def test_unconvertible_unit_logs_expense_without_stock_change():
    d = draft(ext([line("butter", 1, "pack")]))
    ln = d.lines()[0]
    assert ln.item.item_id == "butter" and not ln.moves_stock and "no stock change" in ln.note
    purchase, = receipts.build_rows(d, 111)
    assert purchase.item_id == "" and purchase.qty_base is None


def test_discount_lines_never_touch_stock():
    d = draft(ext([line("flour", 1, "sack", total=1200), line("harina promo", 1, "", total=-50)]))
    rows = receipts.build_rows(d, 111)
    assert [type(r) for r in rows] == [Purchase, StockMovement, Purchase]
    assert rows[2].item_id == "" and rows[2].line_total == D("-50.00")


def test_build_rows_links_movements_to_purchases():
    d = draft(ext([line("First class flour", 2, "sack", total=2400), line("Gas", total=900, category="fuel")]))
    p1, m1, p2 = receipts.build_rows(d, 222)
    assert isinstance(m1, StockMovement)
    assert (m1.item_id, m1.qty_delta_base, m1.reason, m1.ref_id) == ("flour-bread", D(50000), "purchase", p1.purchase_id)
    assert m1.effective_date == p1.purchase_date == date(2026, 11, 10)
    assert p1.receipt_id == p2.receipt_id == d.receipt_id
    assert p1.unit_price == D("1200.00") and p1.receipt_total == D("3300.00") and p1.user_id == 222
    assert p2.item_id == "" and p2.category == "fuel" and p2.confidence == "high"


def test_low_confidence_when_sums_differ():
    d = draft(ext([line("a", total=100)], total=150))
    assert d.low_confidence
    assert receipts.build_rows(d, 1)[0].confidence == "low"
    assert "⚠️" in receipts.render(d)


def test_render_shows_matches_and_suggestions():
    text = receipts.render(draft(ext([line("HARINA", 1, "sack", total=1200), line("BUTER", 1, "kg", total=300)])))
    assert "Bread flour: +25000 g" in text and "≈ Butter: +1000 g (closest match)" in text


# ---------- retotal after dropping lines ----------

def test_dropping_a_line_retotals_to_kept_lines():
    old = ext([line("flour", total=700), line("bag", total=50), line("milk", total=250)])
    new = ext([old.lines[0], old.lines[2]], total=old.total)  # model left the total alone
    assert receipts.retotal_if_dropped(old, new).total == D(950)


def test_explicit_new_total_is_kept():
    old = ext([line("flour", total=700), line("bag", total=50)])
    new = ext([old.lines[0]], total=400)
    assert receipts.retotal_if_dropped(old, new).total == D(400)


def test_no_dropped_lines_leaves_total_alone():
    old = ext([line("flour", total=700), line("bag", total=50)], total=800)  # printed total differs
    new = ext(list(old.lines), total=800)
    assert receipts.retotal_if_dropped(old, new).total == D(800)


# ---------- liquids kept in grams ----------

@pytest.mark.parametrize("l,item,expected", [
    (line("cooking oil", 2, "bottle", size=500, size_unit="ml"), "oil", 920),   # 1000 ml * 0.92
    (line("cooking oil", 1, "L"), "oil", 920),
    (line("cooking oil 1L", 1, "pc"), "oil", 920),                                # size in the text
    (line("cooking oil", 500, "g"), "oil", 500),                                  # weight needs no density
    (line("milk", 1500, "g"), "milk", None),                                      # ml item, no density
    (line("flour", 1, "L"), "flour-bread", None),                                 # still refused
])
def test_to_base_crosses_g_and_ml_with_density(l, item, expected):
    found = next(i for i in ITEMS if i.item_id == item)
    got = receipts.to_base(l, found)
    assert got == (D(expected) if expected is not None else None)


def test_ml_item_with_density_converts_grams_back():
    item = InventoryItem(item_id="syrup", name="Syrup", base_unit="ml", density_g_per_ml=D("1.25"))
    assert receipts.to_base(line("syrup", 500, "g"), item) == D(400)


def test_litres_without_density_is_expense_only():
    oil = InventoryItem(item_id="oil2", name="Oil", base_unit="g")
    assert receipts.to_base(line("oil", 1, "L"), oil) is None
