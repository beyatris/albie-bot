from datetime import timedelta
from decimal import Decimal as D

import pytest

from albie import chat_flow, clock, entries, inventory
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Product, RecipeLine, Sale, StockMovement
from tests.fake_sheets import FakeSpreadsheet
from tests.test_chat import cards, ctx, final, make_llm, say, tap, tools


def recipe(product, item, qty):
    return RecipeLine(product_id=product, item_id=item, qty_base_per_unit=D(qty))


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    today = clock.today()
    await client.commit(appends=[
        Product(product_id="ensaymada", name="Ensaymada", default_price=D(45)),
        Product(product_id="pandesal", name="Pandesal", default_price=D(5)),
        Product(product_id="cheese-filling", name="Cheese filling", kind="prep"),
        InventoryItem(item_id="flour", name="Flour", base_unit="g", reorder_level=D(5000)),
        InventoryItem(item_id="cheese", name="Cheese", base_unit="g"),
        InventoryItem(item_id="eggs", name="Eggs", base_unit="pcs"),
        StockMovement(effective_date=today, item_id="flour", qty_delta_base=D(6000), reason="purchase"),
        StockMovement(effective_date=today, item_id="cheese", qty_delta_base=D(1000), reason="purchase"),
        recipe("ensaymada", "flour", 50),
        recipe("ensaymada", "eggs", "0.35"),
        recipe("ensaymada", "cheese-filling", 20),  # 20 g of the prep per ensaymada
        recipe("cheese-filling", "cheese", "0.5"),  # prep recipe is per 1 g of prep
    ])
    return client


async def sale_card(sheets, product="ensaymada", qty=12, **extra):
    llm, _ = make_llm(sheets, tools(("propose_sale", {"lines": [{"product": product, "qty": qty}], **extra})), final(""))
    c = ctx(sheets, llm)
    reply = await say(c, "sold")
    (text, buttons), = cards(reply)
    return c, text, buttons


async def deltas(sheets):
    out: dict[str, D] = {}
    for m in await sheets.read(StockMovement):
        if m.reason == "sale":
            out[m.item_id] = out.get(m.item_id, D(0)) + m.qty_delta_base
    return out


async def test_confirmed_sale_deducts_ingredients_including_preps(sheets):
    c, _, buttons = await sale_card(sheets)
    await tap(c, buttons[0])
    # 12 ensaymada: flour 600 g, eggs 4.2, cheese filling 240 g -> cheese 120 g
    assert await deltas(sheets) == {"flour": D(-600), "eggs": D("-4.2"), "cheese": D(-120)}
    sale, = await sheets.read(Sale)
    moves = [m for m in await sheets.read(StockMovement) if m.reason == "sale"]
    assert {m.ref_id for m in moves} == {sale.sale_id} and {m.ref_type for m in moves} == {"sale"}
    assert all(m.effective_date == sale.sale_date and m.user_id == 111 for m in moves)


async def test_backdated_sale_deducts_on_the_sale_date(sheets):
    yesterday = clock.today() - timedelta(days=1)
    c, _, buttons = await sale_card(sheets, date=yesterday.isoformat())
    await tap(c, buttons[0])
    assert {m.effective_date for m in await sheets.read(StockMovement) if m.reason == "sale"} == {yesterday}


async def test_sale_and_deductions_land_in_one_write(sheets):
    c, _, buttons = await sale_card(sheets)
    before = sheets._ss.calls.count("batch_update")
    await tap(c, buttons[0])
    assert sheets._ss.calls.count("batch_update") == before + 1


async def test_failed_write_deducts_nothing_and_keeps_the_draft(sheets):
    c, _, buttons = await sale_card(sheets)
    sheets._ss.fail_next_batch_update = True
    await tap(c, buttons[0])
    assert await sheets.read(Sale) == [] and await deltas(sheets) == {}
    await tap(c, buttons[0])
    assert len(await sheets.read(Sale)) == 1 and await deltas(sheets)


async def test_product_without_recipe_warns_on_the_card_and_saves_the_sale(sheets):
    c, text, buttons = await sale_card(sheets, product="pandesal", qty=10)
    assert "No recipe for Pandesal" in text
    await tap(c, buttons[0])
    assert len(await sheets.read(Sale)) == 1 and await deltas(sheets) == {}


async def test_card_has_no_recipe_warning_when_there_is_one(sheets):
    _, text, _ = await sale_card(sheets)
    assert "No recipe" not in text


async def test_crossing_the_reorder_level_is_reported_after_confirm(sheets):
    c, _, buttons = await sale_card(sheets, qty=30)  # flour 6000 - 1500 = 4500 <= 5000
    q = await tap(c, buttons[0])
    done = q.edit_message_text.call_args.args[0]
    assert "Low stock" in done and "Flour: 4.5 kg (reorder at 5 kg)" in done


async def test_no_low_stock_note_when_still_above_reorder_level(sheets):
    c, _, buttons = await sale_card(sheets, qty=2)
    q = await tap(c, buttons[0])
    assert "Low stock" not in q.edit_message_text.call_args.args[0]


async def test_stock_can_go_below_zero_and_says_so(sheets):
    c, _, buttons = await sale_card(sheets, qty=200)  # flour needs 10000 g, only 6000 recorded
    q = await tap(c, buttons[0])
    assert "Flour: -4 kg" in q.edit_message_text.call_args.args[0]


# ---------- expand(): the pure logic ----------

def products(*prep_ids):
    return [Product(product_id=p, name=p, kind="prep") for p in prep_ids]


ITEMS = [InventoryItem(item_id="flour", name="Flour", base_unit="g")]


def test_nested_preps_expand_to_raw_ingredients():
    recipes = [recipe("cake", "glaze", 10), recipe("glaze", "syrup", 2), recipe("syrup", "flour", "0.5")]
    used, problems = inventory.expand("cake", D(3), recipes, products("glaze", "syrup"), ITEMS)
    assert used == {"flour": D(30)} and problems == []  # 3 cakes * 10 g glaze * 2 g syrup * 0.5


def test_a_recipe_that_loops_deducts_nothing():
    recipes = [recipe("cake", "flour", 100), recipe("cake", "a", 1), recipe("a", "b", 1), recipe("b", "a", 1)]
    used, problems = inventory.expand("cake", D(1), recipes, products("a", "b"), ITEMS)
    assert used == {} and any("loops" in p for p in problems)


def test_depth_cap():
    chain = [recipe("cake", "p0", 1)] + [recipe(f"p{i}", f"p{i + 1}", 1) for i in range(6)] + [recipe("p6", "flour", 1)]
    used, problems = inventory.expand("cake", D(1), chain, products(*[f"p{i}" for i in range(7)]), ITEMS)
    assert used == {} and any("deep" in p for p in problems)


def test_unknown_ingredient_drops_the_whole_product():
    recipes = [recipe("cake", "flour", 100), recipe("cake", "mystery", 1)]
    used, problems = inventory.expand("cake", D(1), recipes, [], ITEMS)
    assert used == {} and "'mystery'" in problems[0]


async def test_a_bad_recipe_still_saves_the_sale_and_says_why(sheets):
    await sheets.commit(appends=[recipe("pandesal", "mystery", 1)])
    c, _, buttons = await sale_card(sheets, product="pandesal", qty=4)
    q = await tap(c, buttons[0])
    assert "mystery" in q.edit_message_text.call_args.args[0] and "Stock not deducted" in q.edit_message_text.call_args.args[0]
    assert len(await sheets.read(Sale)) == 1 and await deltas(sheets) == {}


# ---------- "counted N days ago" on stock answers ----------

def test_counted_ago_text():
    item = InventoryItem(item_id="x", name="X", base_unit="g")
    assert entries.counted_ago(item) == "never counted"
    item.last_counted_at = clock.now()
    assert entries.counted_ago(item) == "counted today"
    item.last_counted_at = clock.now() - timedelta(days=1)
    assert entries.counted_ago(item) == "counted 1 day ago"
    item.last_counted_at = clock.now() - timedelta(days=9)
    assert entries.counted_ago(item) == "counted 9 days ago"


def test_expand_reports_how_much_of_each_prep_was_used_without_changing_the_result(sheets_data=None):
    products = [Product(product_id="top", name="Top", kind="prep"), Product(product_id="fill", name="Fill", kind="prep"),
                Product(product_id="bun", name="Bun")]
    items = [InventoryItem(item_id="cheese", name="Cheese", base_unit="g")]
    recipes = [recipe("bun", "top", 10), recipe("top", "fill", 2), recipe("fill", "cheese", "0.5")]
    plain, _ = inventory.expand("bun", D(3), recipes, products, items)
    preps: dict[str, D] = {}
    with_preps, problems = inventory.expand("bun", D(3), recipes, products, items, preps)
    assert problems == [] and with_preps == plain == {"cheese": D(30)}  # 3 x 10 x 2 x 0.5
    assert preps == {"top": D(30), "fill": D(60)}
