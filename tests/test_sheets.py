import asyncio
from datetime import date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from albie.clock import TZ
from albie.sheets import RowUpdate, SchemaMismatch, SheetsClient
from albie.sheets.models import (
    ALL_ROWS,
    DailyStatus,
    InventoryItem,
    Meta,
    Order,
    Product,
    Purchase,
    RecipeLine,
    Sale,
    StockMovement,
)
from tests.fake_sheets import FakeSpreadsheet


@pytest.fixture
async def ss_client():
    ss = FakeSpreadsheet()
    client = SheetsClient(ss)
    await client.bootstrap()
    ss.calls.clear()
    return ss, client


def _sale(**kw):
    fields = dict(sale_date=date(2026, 11, 14), product_id="ensaymada", qty=Decimal("12"),
                  unit_price=Decimal("45"), total=Decimal("540"), source="text", user_id=111)
    return Sale(**(fields | kw))


# ---------- bootstrap ----------


async def test_bootstrap_creates_all_tabs_with_headers_in_one_call():
    ss = FakeSpreadsheet()
    await SheetsClient(ss).bootstrap()
    assert set(ss.sheets) == {m.TAB for m in ALL_ROWS}
    for m in ALL_ROWS:
        assert ss.grid(m.TAB)[0] == m.headers()
    assert ss.calls.count("batch_update") == 1


async def test_bootstrap_is_idempotent():
    ss = FakeSpreadsheet()
    await SheetsClient(ss).bootstrap()
    ss.calls.clear()
    await SheetsClient(ss).bootstrap()
    assert "batch_update" not in ss.calls


async def test_bootstrap_fills_empty_header_and_keeps_existing_tabs():
    ss = FakeSpreadsheet()
    ss.add_tab("products", [], sheet_id=7)
    ss.add_tab("Sheet1", [["my", "notes"]], sheet_id=0)
    await SheetsClient(ss).bootstrap()
    assert ss.grid("products")[0] == Product.headers()
    assert ss.sheets["products"]["id"] == 7
    assert ss.grid("Sheet1") == [["my", "notes"]]


async def test_bootstrap_adds_new_trailing_columns_without_touching_data():
    ss = FakeSpreadsheet()
    old_headers = Product.headers()[:-1]
    ss.add_tab("products", [old_headers, ["ensaymada", "Ensaymada", "", 45]])
    await SheetsClient(ss).bootstrap()
    assert ss.grid("products")[0] == Product.headers()
    assert ss.grid("products")[1][:4] == ["ensaymada", "Ensaymada", "", 45]


async def test_bootstrap_refuses_changed_headers():
    ss = FakeSpreadsheet()
    ss.add_tab("products", [["id", "name"]])
    with pytest.raises(SchemaMismatch, match="products"):
        await SheetsClient(ss).bootstrap()
    assert "batch_update" not in ss.calls
    assert ss.grid("products") == [["id", "name"]]


# ---------- writes and reads ----------


async def test_round_trip_keeps_types(ss_client):
    ss, client = ss_client
    created = datetime(2026, 11, 15, 9, 30, tzinfo=TZ)
    await client.commit(appends=[_sale(created_at=created)])
    [row] = await client.read(Sale)
    assert row.qty == Decimal("12") and row.total == Decimal("540")
    assert row.sale_date == date(2026, 11, 14)
    assert row.created_at == created
    assert row.user_id == 111
    assert ss.grid("sales")[1][1] == "2026-11-15 09:30:00"  # human-readable Manila time


async def test_decimal_values_have_no_float_noise(ss_client):
    _, client = ss_client
    await client.commit(appends=[_sale(unit_price=Decimal("45.10"), total=Decimal("541.20"))])
    [row] = await client.read(Sale)
    assert row.unit_price == Decimal("45.1") and str(row.total) == "541.2"


async def test_multi_tab_commit_is_one_request(ss_client):
    ss, client = ss_client
    purchase = Purchase(purchase_date=date(2026, 11, 14), item_id="flour", line_total=Decimal("1200"))
    move = StockMovement(effective_date=date(2026, 11, 14), item_id="flour",
                         qty_delta_base=Decimal("25000"), reason="purchase",
                         ref_type="purchase", ref_id=purchase.purchase_id)
    await client.commit(appends=[purchase, move])
    assert ss.calls == ["batch_update"]
    got = await client.read_many([Purchase, StockMovement])
    assert got[StockMovement][0].ref_id == got[Purchase][0].purchase_id


async def test_failed_commit_writes_nothing(ss_client):
    ss, client = ss_client
    ss.fail_next_batch_update = True
    with pytest.raises(RuntimeError):
        await client.commit(appends=[_sale(), _sale()])
    assert await client.read(Sale) == []


async def test_formula_text_is_stored_literally(ss_client):
    ss, client = ss_client
    await client.commit(appends=[_sale(note='=IMPORTXML("http://x", "//a")')])
    assert ss.grid("sales")[1][Sale.headers().index("note")] == '=IMPORTXML("http://x", "//a")'
    # and it went in as a stringValue, which Sheets never evaluates
    [row] = await client.read(Sale)
    assert row.note.startswith("=")


async def test_update_by_key(ss_client):
    _, client = ss_client
    order = Order(customer_name="A", product_id="ensaymada", qty=Decimal("6"),
                  pickup_date=date(2026, 11, 20))
    await client.commit(appends=[order])
    await client.commit(updates=[RowUpdate(Order, order.order_id, {"payment_status": "paid"})])
    [row] = await client.read(Order)
    assert row.payment_status == "paid" and row.customer_name == "A"


async def test_update_unknown_key_raises(ss_client):
    _, client = ss_client
    with pytest.raises(KeyError):
        await client.commit(updates=[RowUpdate(Order, "O-missing", {"status": "confirmed"})])


async def test_update_value_is_validated(ss_client):
    _, client = ss_client
    order = Order(customer_name="A", product_id="x", qty=Decimal("1"), pickup_date=date(2026, 11, 20))
    await client.commit(appends=[order])
    with pytest.raises(ValidationError):
        await client.commit(updates=[RowUpdate(Order, order.order_id, {"status": "lost"})])


async def test_update_cannot_change_key_or_unknown_column(ss_client):
    _, client = ss_client
    await client.set_meta("a", "1")
    with pytest.raises(ValueError):
        await client.commit(updates=[RowUpdate(Meta, "a", {"key": "b"})])
    with pytest.raises(ValueError):
        await client.commit(updates=[RowUpdate(Meta, "a", {"nope": "x"})])


async def test_meta_get_and_set(ss_client):
    _, client = ss_client
    assert await client.get_meta("form_last_row") is None
    await client.set_meta("form_last_row", "41")
    await client.set_meta("form_last_row", "42")
    assert await client.get_meta("form_last_row") == "42"
    assert len(await client.read(Meta)) == 1


async def test_duplicate_keys_are_refused(ss_client):
    ss, client = ss_client
    ss.grid("meta").extend([["a", "1"], ["a", "2"]])
    with pytest.raises(SchemaMismatch, match="duplicate"):
        await client.set_meta("a", "3")


async def test_invalid_hand_edited_rows_are_skipped_and_logged(ss_client, caplog):
    ss, client = ss_client
    ss.grid("inventory").extend([
        ["flour", "Flour", "harina", "g", "ingredient", 25000, 5000, True],
        ["butter", "Butter", "", "kilos", "ingredient"],  # bad unit
        [],
    ])
    rows = await client.read(InventoryItem)
    assert [r.item_id for r in rows] == ["flour"]
    assert rows[0].pack_size_base == Decimal("25000") and rows[0].is_key is True
    [warning] = [r for r in caplog.records if r.msg == "skipping invalid row"]
    assert warning.row == 3 and warning.fields == ["base_unit"]
    assert "kilos" not in str(warning.__dict__)


async def test_read_detects_header_edits(ss_client):
    ss, client = ss_client
    ss.grid("products")[0][1] = "product name"
    with pytest.raises(SchemaMismatch):
        await client.read(Product)


async def test_writes_are_serialised_by_the_lock(ss_client):
    ss, client = ss_client
    active = peak = 0
    real = ss.batch_update

    def slow_batch_update(body):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        import time
        time.sleep(0.02)
        real(body)
        active -= 1

    ss.batch_update = slow_batch_update
    await asyncio.gather(*(client.commit(appends=[_sale()]) for _ in range(5)))
    assert peak == 1
    assert len(await client.read(Sale)) == 5


async def test_write_before_bootstrap_is_an_error():
    client = SheetsClient(FakeSpreadsheet())
    with pytest.raises(RuntimeError, match="bootstrap"):
        await client.commit(appends=[_sale()])


# ---------- models ----------


def test_money_rejects_fractions_of_a_centavo():
    with pytest.raises(ValidationError):
        _sale(total=Decimal("540.005"))


def test_purchase_category_must_be_a_known_category():
    base = dict(purchase_date=date(2026, 11, 14), line_total=Decimal("150"))
    assert Purchase(**base, category="fuel").category == "fuel"
    assert Purchase(**base).category == ""  # rows from before categories
    with pytest.raises(ValidationError):
        Purchase(**base, category="gasul")


def test_product_kind_defaults_to_product_and_accepts_prep():
    assert Product.from_cells(["pandesal", "Pandesal"]).kind == "product"
    assert Product.from_cells(["filling-ube", "Ube filling", "", "", True, "prep"]).kind == "prep"
    with pytest.raises(ValidationError):
        Product.from_cells(["x", "X", "", "", True, "filling"])


def test_blank_cells_use_defaults():
    p = Product.from_cells(["pandesal", "Pandesal", "", ""])
    assert p.default_price is None and p.active is True and p.aliases == ""


def test_ids_are_unique_and_prefixed():
    a, b = _sale(), _sale()
    assert a.sale_id != b.sale_id and a.sale_id.startswith("S-")


# ---------- hand edits: user columns, typed dates, numeric IDs ----------


async def test_bootstrap_allows_user_columns_to_the_right():
    ss = FakeSpreadsheet()
    before = [Product.headers() + ["my notes"], ["p1", "Pandesal", "", 5, True, "best seller"]]
    ss.add_tab("products", [list(r) for r in before])
    await SheetsClient(ss).bootstrap()  # creates the other tabs, leaves products untouched
    assert ss.grid("products") == before


async def test_user_columns_survive_reads_and_appends(ss_client):
    ss, client = ss_client
    ss.grid("meta")[0].append("my notes")
    ss.grid("meta").append(["a", "1", "keep me"])
    await client.set_meta("a", "2")
    await client.set_meta("b", "3")
    assert {m.key: m.value for m in await client.read(Meta)} == {"a": "2", "b": "3"}
    assert ss.grid("meta")[1] == ["a", "2", "keep me"]


async def test_new_bot_column_blocked_by_user_column_explains_fix():
    ss = FakeSpreadsheet()
    ss.add_tab("products", [Product.headers()[:-1] + ["my notes"]])
    with pytest.raises(SchemaMismatch, match="move your columns"):
        await SheetsClient(ss).bootstrap()


# Google stores a hand-typed 2026-11-20 as serial 46346, and 12:00 that day as 46346.5.
SERIAL_2026_11_20 = 46346


def test_serial_matches_google_epoch():
    from datetime import timedelta
    assert date(1899, 12, 30) + timedelta(days=SERIAL_2026_11_20) == date(2026, 11, 20)


async def test_hand_typed_dates_are_read_correctly(ss_client):
    ss, client = ss_client
    order = Order(customer_name="A", product_id="x", qty=Decimal("1"), pickup_date=date(2026, 11, 18))
    await client.commit(appends=[order])
    row = ss.grid("orders")[1]
    row[Order.headers().index("pickup_date")] = SERIAL_2026_11_20  # date typed into the cell
    row[Order.headers().index("updated_at")] = SERIAL_2026_11_20 + 0.5  # date+time typed
    [got] = await client.read(Order)
    assert got.pickup_date == date(2026, 11, 20)
    assert got.updated_at == datetime(2026, 11, 20, 12, 0, tzinfo=TZ)


async def test_text_dates_still_work_and_bad_dates_are_rejected(ss_client):
    ss, client = ss_client
    ss.grid("daily_status").extend([["2026-11-20", "closed"], ["next friday", "closed"]])
    rows = await client.read(DailyStatus)
    assert [r.date for r in rows] == [date(2026, 11, 20)]


async def test_update_finds_row_whose_date_key_was_typed_by_hand(ss_client):
    ss, client = ss_client
    ss.grid("daily_status").append([SERIAL_2026_11_20, "unconfirmed"])
    await client.commit(updates=[RowUpdate(DailyStatus, "2026-11-20", {"status": "logged"}, upsert=True)])
    rows = await client.read(DailyStatus)
    assert len(rows) == 1 and rows[0].status == "logged"


async def test_numeric_ids_typed_by_hand_are_accepted(ss_client):
    ss, client = ss_client
    ss.grid("products").append([1, "Pandesal", "", 5])
    ss.grid("recipes").append([1, 2, 30])
    got = await client.read_many([Product, RecipeLine])
    assert got[Product][0].product_id == "1"
    assert got[RecipeLine][0].item_id == "2" and got[RecipeLine][0].qty_base_per_unit == Decimal("30")
