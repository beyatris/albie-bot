from decimal import Decimal as D
from unittest.mock import AsyncMock

import re

import pytest
from telegram.error import BadRequest

from albie import chat_flow, clock, costing, entries, fmt
from albie.count_flow import render_card
from albie.entries import AdjustmentDraft, ProposeSale, SaleLineIn, make_sale_draft
from albie.receipts import ReceiptExtraction, ReceiptLine, make_draft, render
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Product, Purchase, RecipeLine, StockMovement
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet
from tests.test_chat import cards, ctx, final, make_llm, say, tools

NASTY = "Mac & Cheese <b>x</b> <3"


# ---------- the helpers ----------

def test_esc_bold_and_plain():
    assert fmt.esc("a & b <c>") == "a &amp; b &lt;c&gt;"
    assert fmt.bold("Total <1>") == "<b>Total &lt;1&gt;</b>"
    assert fmt.plain(f"<b>Title</b>\n{fmt.esc(NASTY)}") == f"Title\n{NASTY}"


async def test_send_uses_html():
    method = AsyncMock()
    await fmt.send(method, "<b>x</b>", reply_markup="kb")
    method.assert_awaited_once_with("<b>x</b>", parse_mode="HTML", reply_markup="kb")


async def test_send_falls_back_to_plain_text_when_telegram_cannot_parse_it():
    method = AsyncMock(side_effect=[BadRequest("Can't parse entities: unsupported start tag"), None])
    await fmt.send(method, f"<b>Title</b>\n{fmt.esc('a & b')}", reply_markup="kb")
    assert method.await_args_list[1].args == ("Title\na & b",)
    assert method.await_args_list[1].kwargs == {"reply_markup": "kb"}  # no parse_mode, buttons kept


async def test_send_does_not_swallow_other_bad_requests():
    method = AsyncMock(side_effect=BadRequest("Message is not modified"))
    with pytest.raises(BadRequest):
        await fmt.send(method, "x")
    assert method.await_count == 1


# ---------- every card escapes what people typed ----------

@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    await client.commit(appends=[
        Product(product_id="mac", name=NASTY, default_price=D(40)),
        InventoryItem(item_id="flour", name=NASTY + " flour", base_unit="g"),
        StockMovement(effective_date=clock.today(), item_id="flour", qty_delta_base=D(1000), reason="purchase"),
        RecipeLine(product_id="mac", item_id="flour", qty_base_per_unit=D(50)),
        Purchase(purchase_date=clock.today(), item_id="flour", qty_base=D(1000), line_total=D(50)),
    ])
    return client


def assert_safe(text: str):
    """No raw '<' or '&' except our <b> tags and entities."""
    stripped = text.replace("<b>", "").replace("</b>", "")
    assert "<" not in stripped and ">" not in stripped
    assert not re.search(r"&(?!amp;|lt;|gt;)", stripped)


async def test_sale_card_escapes_names_and_notes(sheets):
    products = await sheets.read(Product)
    recipes = await sheets.read(RecipeLine)
    draft = make_sale_draft(ProposeSale(lines=[SaleLineIn(product=NASTY, qty=2)], note=NASTY), products, [], recipes)
    text = entries.render_sale(draft)
    assert text.startswith("<b>Sale · ") and "\n<b>Total ₱80.00</b>" in text
    assert_safe(text)
    assert fmt.plain(text).count(NASTY) == 2  # line and note, intact once unescaped


async def test_receipt_card_escapes_vendor_description_and_notes():
    ext = ReceiptExtraction(
        is_receipt=True, vendor=NASTY, date=clock.today(), total=D(100),
        lines=[ReceiptLine(description=NASTY, qty=1, unit="pc", line_total=100, category="other")],
    )
    text = render(make_draft(ext, [], flagged=False, existing=[]))
    assert text.startswith("<b>Receipt: Mac &amp; Cheese") and "<b>Total ₱100.00</b>" in text
    assert_safe(text)


async def test_adjustment_count_stock_and_cost_cards_escape_names(sheets):
    item = (await sheets.read(InventoryItem))[0]
    draft = AdjustmentDraft(item, D(5), "adjustment", clock.today(), D(0), None)
    draft.note = NASTY
    assert_safe(entries.render_adjustment(draft))
    assert_safe(render_card([AdjustmentDraft(item, D(5), "count_correction", clock.today(), D(0), D(5))]))
    assert_safe(entries.render_stock(entries.stock_report([item], [])))

    products, recipes, items, purchases = [await sheets.read(t) for t in (Product, RecipeLine, InventoryItem, Purchase)]
    cost = costing.cost_product(products[0], D(2), recipes, products, items, costing.item_prices(purchases))
    text = costing.render_cost(cost)
    assert text.startswith("<b>Mac &amp; Cheese") and "<b>Total" in text
    assert_safe(text)
    assert_safe(costing.render_scale(costing.scale_product(products[0], D(2), recipes, products, items, [])))


# ---------- what is sent as HTML and what is not ----------

async def test_cards_are_html_and_plain_replies_are_not(sheets):
    llm, _ = make_llm(sheets, tools(("propose_sale", {"lines": [{"product": NASTY, "qty": 1}]})), final("Please check."))
    c = ctx(sheets, llm)
    reply = await say(c, "sold 1")
    card, note = reply.call_args_list[-1], reply.call_args_list[0]
    assert card.kwargs["parse_mode"] == "HTML" and card.args[0].startswith("<b>Sale")
    assert "parse_mode" not in note.kwargs and note.args[0] == "Please check."  # the model's words stay plain


async def test_a_product_name_in_an_error_reply_stays_plain(sheets):
    llm, _ = make_llm(sheets)
    c = ctx(sheets, llm)
    c.args = ["a<b", "&", "co"]
    update = make_update(111)
    await chat_flow.on_cost_command(update, c)
    call = update.effective_message.reply_text.call_args
    assert "I don't know 'a<b & co'" in call.args[0] and "parse_mode" not in call.kwargs


async def test_edit_flow_gives_the_model_plain_card_text(sheets):
    products = await sheets.read(Product)
    recipes = await sheets.read(RecipeLine)
    draft = make_sale_draft(ProposeSale(lines=[SaleLineIn(product=NASTY, qty=2)]), products, [], recipes)
    described = entries.describe(draft)
    assert described.startswith("Sale · ") and "Total ₱80.00" in described  # no <b> wrapper, no &amp;
    assert "&amp;" not in described and f"2 × {NASTY} @" in described
