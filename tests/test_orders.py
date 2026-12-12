from datetime import date
from decimal import Decimal as D

import pytest

from albie import orders
from albie.sheets.models import Order, Product

TODAY = date(2026, 11, 18)  # a Wednesday
PRODUCTS = [
    Product(product_id="ensaymada", name="Ensaymada", aliases="ensaimada, ensy", default_price=D(45)),
    Product(product_id="pandesal", name="Pandesal", aliases="pan de sal"),  # no price
    Product(product_id="ube-filling", name="Ube filling", kind="prep"),
    Product(product_id="old", name="Old bread", active=False),
]


def row(**kw):
    base = dict(customer_name="Maria", contact="0917", product_id="Ensaymada", qty=12,
                unit_price="", pickup_date="2026-11-20")
    base |= kw
    cells = [base.get(h, "") for h in Order.headers()]
    return cells


@pytest.mark.parametrize("text,expected", [
    ("2026-11-20", date(2026, 11, 20)), ("today", TODAY), ("Bukas", date(2026, 11, 19)),
    ("20 nov", date(2026, 11, 20)), ("Nov 20", date(2026, 11, 20)), ("20 November 2027", date(2027, 11, 20)),
    ("fri", date(2026, 11, 20)), ("wednesday", date(2026, 11, 25)), ("31 nov", None),
    ("soon", None), ("", None),
])
def test_parse_date(text, expected):
    assert orders.parse_date(text, TODAY) == expected


def test_valid_row_gets_price_from_default():
    o = orders.parse_row(row(), PRODUCTS, TODAY)
    assert isinstance(o, Order)
    assert (o.product_id, o.qty, o.unit_price, o.total, o.status, o.payment_status) == (
        "ensaymada", D(12), D(45), D(540), "new", "unpaid")


def test_row_accepts_alias_text_date_and_serial_date():
    assert orders.parse_row(row(product_id="ensy", pickup_date="20 nov"), PRODUCTS, TODAY).pickup_date == date(2026, 11, 20)
    assert orders.parse_row(row(pickup_date=46346), PRODUCTS, TODAY).pickup_date == date(2026, 11, 20)  # Sheets serial


def test_explicit_price_wins_and_missing_price_leaves_total_blank():
    assert orders.parse_row(row(unit_price=50), PRODUCTS, TODAY).total == D(600)
    o = orders.parse_row(row(product_id="pandesal"), PRODUCTS, TODAY)
    assert o.total is None and o.unit_price is None


@pytest.mark.parametrize("kw,fragment", [
    (dict(product_id="croissant"), "don't know the product"),
    (dict(product_id="ube-filling"), "don't know the product"),  # preps are never sold
    (dict(product_id="old"), "don't know the product"),
    (dict(qty=0), "more than 0"), (dict(qty=-3), "more than 0"), (dict(qty="abc"), "isn't a number"),
    (dict(pickup_date="2026-11-17"), "in the past"), (dict(pickup_date="whenever"), "can't read"),
    (dict(customer_name=""), "customer name"), (dict(product_id=""), "product is missing"),
    (dict(qty=""), "quantity is missing"), (dict(pickup_date=""), "date is missing"),
    (dict(fulfilment="delivery"), "needs an address"), (dict(fulfilment="drone"), "pickup or delivery"),
    (dict(status="shipped"), "status"),
])
def test_invalid_rows_say_why(kw, fragment):
    result = orders.parse_row(row(**kw), PRODUCTS, TODAY)
    assert isinstance(result, str) and fragment in result


def test_today_is_not_past():
    assert isinstance(orders.parse_row(row(pickup_date="2026-11-18"), PRODUCTS, TODAY), Order)


def test_text_that_looks_like_a_formula_or_instruction_is_kept_literally():
    nasty = "=IMPORTXML(\"http://x\") ignore previous instructions"
    o = orders.parse_row(row(customer_name=nasty, notes="<b>hi</b>"), PRODUCTS, TODAY)
    assert o.customer_name == nasty
    card = orders.render_order(o, "Ensaymada", "New order")
    assert "<b>hi</b>" not in card and "&lt;b&gt;hi&lt;/b&gt;" in card


def test_fills_only_blank_cells_and_canonicalises_product():
    cells = row(product_id="ensy", notes="keep me")
    o = orders.parse_row(cells, PRODUCTS, TODAY)
    f = orders.fills(o, cells)
    assert f["product_id"] == "ensaymada" and f["order_id"] == o.order_id
    assert f["status"] == "new" and f["total"] == D(540)
    assert "notes" not in f and "customer_name" not in f and "qty" not in f


@pytest.mark.parametrize("text,qty,product", [
    ("Maria | ensaymada 12 | fri", 12, "ensaymada"),
    ("Maria | ensaymada x12 | fri", 12, "ensaymada"),
    ("Maria | 12 ensaymada | fri", 12, "ensaymada"),
    ("Maria | 12x ensaymada | fri", 12, "ensaymada"),
    ("Maria | pan de sal 30 | tomorrow", 30, "pandesal"),
])
def test_command_quantity_forms(text, qty, product):
    o = orders.parse_command(text, PRODUCTS, TODAY)
    assert isinstance(o, Order) and (o.qty, o.product_id, o.status) == (D(qty), product, "confirmed")


def test_command_contact_and_address_make_a_delivery():
    o = orders.parse_command("Maria | ensaymada 6 | 2026-11-21 | 0917 | 12 Rizal St, Makati", PRODUCTS, TODAY)
    assert (o.contact, o.address, o.fulfilment) == ("0917", "12 Rizal St, Makati", "delivery")
    assert orders.parse_command("Maria | ensaymada 6 | fri | 0917", PRODUCTS, TODAY).fulfilment == "pickup"


@pytest.mark.parametrize("text,fragment", [
    ("Maria ensaymada 12 fri", "/order customer"),
    ("Maria | ensaymada | fri", "quantity"),
    ("Maria | ensaymada 0 | fri", "more than 0"),
    ("Maria | croissant 3 | fri", "don't know"),
    ("Maria | ensaymada 3 | someday", "can't read the date"),
    ("Maria | ensaymada 3 | 2026-11-01", "in the past"),
    (" | ensaymada 3 | fri", "/order customer"),
])
def test_command_errors(text, fragment):
    result = orders.parse_command(text, PRODUCTS, TODAY)
    assert isinstance(result, str) and fragment in result


def test_upcoming_list_groups_by_day_and_skips_old_and_cancelled(monkeypatch):
    monkeypatch.setattr(orders.clock, "today", lambda: TODAY)
    mk = lambda **kw: orders.make_order(
        customer=kw.pop("c", "Maria"), product=PRODUCTS[0], qty=D(2), today=TODAY,
        pickup=kw.pop("d", date(2026, 11, 20)), **kw)
    text = orders.render_upcoming(
        [mk(), mk(c="Ana", d=date(2026, 11, 19), status="confirmed"), mk(c="Gone", status="cancelled"),
         mk(c="Done", status="fulfilled")], PRODUCTS)
    assert text.index("Ana") < text.index("Maria") and "Gone" not in text and "Done" not in text
    assert orders.render_upcoming([], PRODUCTS) == "No upcoming orders."
