import json
from datetime import timedelta
from decimal import Decimal as D

import pytest

from albie import chat_flow, clock, costing
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Product, Purchase, RecipeLine, StockMovement
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet
from tests.test_chat import cards, ctx, final, make_llm, say, tools


def recipe(product, item, qty):
    return RecipeLine(product_id=product, item_id=item, qty_base_per_unit=D(qty))


def buy(item, qty, total, days_ago=0, **extra):
    day = clock.today() - timedelta(days=days_ago)
    return Purchase(purchase_date=day, item_id=item, qty_base=D(qty), line_total=D(total), **extra)


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    today = clock.today()
    await client.commit(appends=[
        Product(product_id="ensaymada", name="Ensaymada", aliases="ensay", default_price=D(40)),
        Product(product_id="plain", name="Plain bun"),
        Product(product_id="empty", name="Empty", default_price=D(10)),
        Product(product_id="cheese-filling", name="Cheese filling", kind="prep"),
        InventoryItem(item_id="flour", name="Flour", base_unit="g"),
        InventoryItem(item_id="cheese", name="Cheese", base_unit="g"),
        InventoryItem(item_id="box", name="Box", base_unit="pcs", kind="packaging"),
        StockMovement(effective_date=today, item_id="flour", qty_delta_base=D(1000), reason="purchase"),
        recipe("ensaymada", "flour", 50),
        recipe("ensaymada", "box", 1),
        recipe("ensaymada", "cheese-filling", 20),
        recipe("cheese-filling", "cheese", "0.5"),
        recipe("plain", "flour", 40),
        buy("flour", 25000, 1200),  # 0.048 per g
        buy("cheese", 1000, 400),  # 0.4 per g
        buy("box", 10, 30),  # 3 per piece
    ])
    return client


async def run(handler, sheets, *args):
    llm, client = make_llm(sheets)
    c = ctx(sheets, llm)
    c.args = list(args)
    update = make_update(111)
    await handler(update, c)
    client.messages.create.assert_not_called()  # commands never call the model
    return update.effective_message.reply_text.call_args.args[0]


# ---------- prices ----------

def test_latest_purchase_sets_the_price():
    prices = costing.item_prices([buy("flour", 1000, 50, days_ago=10), buy("flour", 1000, 60, days_ago=1)])
    assert prices == {"flour": D("0.06")}


def test_reversed_purchases_and_expense_only_lines_are_ignored():
    old = buy("flour", 1000, 50, days_ago=10)
    newer = buy("flour", 1000, 80, days_ago=1)
    reversal = buy("flour", -1000, -80, days_ago=0, reverses_purchase_id=newer.purchase_id)
    expense = Purchase(purchase_date=clock.today(), line_total=D(99))
    assert costing.item_prices([old, newer, reversal, expense]) == {"flour": D("0.05")}


# ---------- cost ----------

async def test_cost_includes_packaging_and_preps_and_margin(sheets):
    text = await run(chat_flow.on_cost_command, sheets, "ensaymada")
    # flour 50 g x 0.048 = 2.40, cheese 20 g x 0.5 x 0.4 = 4.00, box 3.00
    assert "• Cheese: 10 g = ₱4.00" in text
    assert "• Flour: 50 g = ₱2.40" in text
    assert "• Box: 1 pcs = ₱3.00" in text
    assert "Total ₱9.40" in text
    assert "margin 77%" in text  # (40 - 9.4) / 40
    assert "No labour" in text


async def test_cost_for_a_quantity_and_by_alias(sheets):
    text = await run(chat_flow.on_cost_command, sheets, "ensay", "50")
    assert text.startswith("<b>Ensaymada × 50</b>\n")
    assert "Total ₱470.00 · ₱9.40 each" in text


async def test_missing_price_is_flagged_and_hides_margin(sheets):
    await sheets.commit(appends=[InventoryItem(item_id="ube", name="Ube", base_unit="g"), recipe("plain", "ube", 10)])
    text = await run(chat_flow.on_cost_command, sheets, "plain bun")
    assert "• Ube: 10 g (no price yet)" in text
    assert "No price yet for Ube" in text
    assert "Total ₱1.92" in text and "margin" not in text and "Selling price" not in text  # plain has no price


async def test_set_price_is_the_fallback_when_nothing_was_bought(sheets):
    await sheets.commit(appends=[
        InventoryItem(item_id="ube", name="Ube", base_unit="g", pack_size_base=D(1000), pack_price=D(250)),
        InventoryItem(item_id="sugar", name="Sugar", base_unit="g", pack_size_base=D(1000), pack_price=D(60)),
        recipe("plain", "ube", 10), recipe("plain", "sugar", 5),
        buy("sugar", 1000, 80),  # a real purchase (0.08/g) beats the set price
    ])
    text = await run(chat_flow.on_cost_command, sheets, "plain bun")
    assert "• Ube: 10 g = ₱2.50 (set price)" in text
    assert "• Sugar: 5 g = ₱0.40\n" in text and "Sugar: 5 g = ₱0.40 (set price)" not in text
    assert "Total ₱4.82" in text  # 1.92 flour + 2.50 + 0.40
    assert "no purchase logged yet" in text and "No price yet" not in text


@pytest.mark.parametrize("pack_size,price", [(1000, 0), (1000, None), (None, 250), (0, 250)])
async def test_a_pack_price_needs_a_pack_size_and_a_positive_price(sheets, pack_size, price):
    await sheets.commit(appends=[
        InventoryItem(
            item_id="ube", name="Ube", base_unit="g",
            pack_size_base=None if pack_size is None else D(pack_size), pack_price=None if price is None else D(price),
        ),
        recipe("plain", "ube", 10),
    ])
    assert "• Ube: 10 g (no price yet)" in await run(chat_flow.on_cost_command, sheets, "plain bun")


async def test_recipe_problems_and_missing_recipe_give_a_message_not_a_cost(sheets):
    await sheets.commit(appends=[recipe("plain", "nope", 1)])
    text = await run(chat_flow.on_cost_command, sheets, "plain bun")
    assert "'nope' is not an inventory item or prep" in text and "Total" not in text
    assert "no recipe rows" in await run(chat_flow.on_cost_command, sheets, "empty")


async def test_unknown_product_lists_known_ones_and_a_prep_is_not_sellable(sheets):
    text = await run(chat_flow.on_cost_command, sheets, "croissant")
    assert "Ensaymada" in text and "Cheese filling" not in text
    assert "Did you mean Ensaymada?" in await run(chat_flow.on_cost_command, sheets, "enzaimada")


async def test_bad_quantities_and_usage(sheets):
    assert "between 1 and" in await run(chat_flow.on_cost_command, sheets, "ensaymada", "0")
    assert "between 1 and" in await run(chat_flow.on_scale_command, sheets, "ensaymada", "99999")
    assert "Usage" in await run(chat_flow.on_cost_command, sheets)
    assert "Usage" in await run(chat_flow.on_scale_command, sheets, "ensaymada")  # scale needs a quantity


# ---------- scale ----------

async def test_scale_lists_ingredients_and_what_is_short(sheets):
    text = await run(chat_flow.on_scale_command, sheets, "ensaymada", "100")
    # flour 5 kg needed vs 1 kg in stock; cheese 1 kg and boxes 100 have no stock rows
    assert "• Flour: 5 kg ⚠️ short by 4 kg (have 1 kg)" in text
    assert "• Cheese: 1 kg ⚠️ short by 1 kg (have 0 g)" in text
    assert "• Box: 100 pcs ⚠️ short by 100 pcs (have 0 pcs)" in text
    assert text.index("Flour") < text.index("Box")  # ingredients before packaging
    assert "3 item(s) short" in text


async def test_scale_says_when_stock_covers_it(sheets):
    text = await run(chat_flow.on_scale_command, sheets, "plain bun", "10")
    assert "• Flour: 400 g" in text and "short" not in text
    assert "Stock covers all of it." in text


# ---------- chat tools ----------

async def test_chat_tools_are_read_only_and_return_the_report(sheets):
    cost = ("get_recipe_cost", {"product": "ensaymada", "qty": 50})
    scale = ("scale_recipe", {"product": "ensaymada", "qty": 10})
    llm, client = make_llm(sheets, tools(cost, scale), final("About ₱470."))
    c = ctx(sheets, llm)
    reply = await say(c, "magkano cost ng 50 ensaymada?")
    assert cards(reply) == []  # no draft card
    sent = [call.args[0] for call in reply.call_args_list]
    assert sent[0].startswith("<b>Ensaymada × 50</b>\n• ") and "\n<b>Total ₱470.00" in sent[0]  # line breaks kept
    assert sent[1].startswith("<b>For 10 × Ensaymada:</b>\n• ") and sent[2] == "About ₱470."
    assert reply.call_args_list[0].kwargs["parse_mode"] == "HTML" and "parse_mode" not in reply.call_args_list[2].kwargs
    assert c.bot_data["pending"]._drafts == {}
    results = client.messages.create.call_args_list[1].kwargs["messages"][-1]["content"]
    assert "Total ₱470.00" in json.loads(results[0]["content"])["report"] and not results[0]["is_error"]
    assert "<b>" not in results[0]["content"] and "<b>" not in results[1]["content"]
    assert "For 10 × Ensaymada" in json.loads(results[1]["content"])["report"]


async def test_a_report_is_kept_in_memory_for_follow_ups_and_dropped_if_the_run_fails(sheets):
    scale = ("scale_recipe", {"product": "plain bun", "qty": 10})
    llm, _ = make_llm(sheets, tools(scale), final(""))
    c = ctx(sheets, llm)
    reply = await say(c, "what do we need for 10 plain buns?")
    assert [call.args[0] for call in reply.call_args_list][0].startswith("<b>For 10 × Plain bun:</b>\n")  # empty reply not sent
    assert len(reply.call_args_list) == 1
    remembered = c.bot_data["history"].get(111)[-1]["content"]
    assert "• Flour: 400 g" in remembered and "<b>" not in remembered  # the model sees no tags


async def test_chat_tool_unknown_product_goes_back_as_an_error(sheets):
    llm, client = make_llm(sheets, tools(("get_recipe_cost", {"product": "croissant"})), final("Which one?"))
    await say(ctx(sheets, llm), "cost of croissant")
    result = client.messages.create.call_args_list[1].kwargs["messages"][-1]["content"][0]
    assert result["is_error"] and "Products:" in result["content"]


# ---------- prep batches ----------

@pytest.fixture
async def dough(sheets):
    """A dough prep (per 1 g of finished dough, 1000 g batch) used by a bun: 40 g per bun."""
    await sheets.commit(appends=[
        Product(product_id="dough", name="Bun dough", kind="prep", batch_yield=D(1000)),
        recipe("dough", "flour", "0.5"),  # 500 g flour per batch
        recipe("dough", "cheese", "0.1"),  # 100 g cheese per batch
        Product(product_id="bun", name="Bun", default_price=D(10)),
        recipe("bun", "dough", 40),
    ])
    return sheets


async def test_scale_shows_the_prep_in_batches_with_one_batch_recipe(dough):
    text = await run(chat_flow.on_scale_command, dough, "bun", "100")
    assert "Bun dough: 4 kg = 4 batches of 1 kg" in text
    assert "\n  1 batch:\n  • Cheese: 100 g\n  • Flour: 500 g\n" in text  # one ingredient per line
    assert "• Flour: 2 kg" in text  # raw ingredients are still listed, and checked against stock


async def test_batch_ingredients_are_rounded_to_the_nearest_one(dough):
    await dough.commit(appends=[
        InventoryItem(item_id="soda", name="Soda", base_unit="g"),
        InventoryItem(item_id="egg", name="Egg", base_unit="pcs"),
        recipe("dough", "soda", "0.0004"),  # 0.4 g per batch: shown as <1, never 0
        recipe("dough", "egg", "0.0044"),  # 4.4 pcs per batch
    ])
    text = await run(chat_flow.on_scale_command, dough, "bun", "100")
    assert "  • Egg: 4 pcs\n" in text and "  • Soda: <1 g\n" in text and "  • Flour: 500 g\n" in text
    assert "• Egg: 17.6 pcs" in text  # the main list is not rounded: 100 x 40 g x 0.0044


async def test_batches_show_one_decimal_and_singular(dough):
    assert "Bun dough: 1.2 kg = 1.2 batches of 1 kg" in await run(chat_flow.on_scale_command, dough, "bun", "30")
    assert "Bun dough: 1 kg = 1 batch of 1 kg" in await run(chat_flow.on_scale_command, dough, "bun", "25")


@pytest.mark.parametrize("batch_yield", [None, 0, -5])
async def test_a_prep_without_a_usable_batch_yield_shows_no_batches(sheets, batch_yield):
    await sheets.commit(appends=[
        Product(product_id="dough", name="Bun dough", kind="prep", batch_yield=None if batch_yield is None else D(batch_yield)),
        recipe("dough", "flour", "0.5"),
        Product(product_id="bun", name="Bun"),
        recipe("bun", "dough", 40),
    ])
    text = await run(chat_flow.on_scale_command, sheets, "bun", "10")
    assert "Bun dough: 400 g\n" in text and "batch" not in text
    assert "batch" not in await run(chat_flow.on_cost_command, sheets, "bun")


async def test_cost_shows_what_one_batch_costs(dough):
    text = await run(chat_flow.on_cost_command, dough, "bun")
    # 500 g flour x 0.048 = 24.00, 100 g cheese x 0.4 = 40.00
    assert "1 batch of Bun dough (1 kg): ₱64.00" in text
    assert "some prices missing" not in text


async def test_a_batch_with_an_unpriced_ingredient_is_marked(dough):
    await sheets_add_unpriced(dough)
    text = await run(chat_flow.on_cost_command, dough, "bun")
    assert "1 batch of Bun dough (1 kg): ₱64.00 (some prices missing)" in text


async def sheets_add_unpriced(sheets):
    await sheets.commit(appends=[InventoryItem(item_id="ube", name="Ube", base_unit="g"), recipe("dough", "ube", "0.05")])


async def test_nested_preps_each_get_their_own_batches(dough):
    await dough.commit(appends=[
        Product(product_id="filled-bun", name="Filled bun"),
        Product(product_id="filling", name="Cheese filling", kind="prep", batch_yield=D(500)),
        recipe("filling", "cheese", "0.8"),
        recipe("filled-bun", "dough", 40),
        recipe("filled-bun", "filling", 25),
    ])
    text = await run(chat_flow.on_scale_command, dough, "filled bun", "20")
    assert "Bun dough: 800 g = 0.8 batches of 1 kg" in text
    assert "Cheese filling: 500 g = 1 batch of 500 g" in text
    assert text.index("Bun dough:") < text.index("Cheese filling:")  # alphabetical


async def test_a_prep_name_is_escaped(dough):
    await dough.commit(appends=[Product(product_id="x", name="Dough & <i>", kind="prep", batch_yield=D(100)), recipe("x", "flour", 1), recipe("bun", "x", 10)])
    text = await run(chat_flow.on_scale_command, dough, "bun", "1")
    assert "Dough &amp; &lt;i&gt;: 10 g = 0.1 batches of 100 g" in text
