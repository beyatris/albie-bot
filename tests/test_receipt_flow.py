import json
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from albie import receipt_flow
from albie.llm import HAIKU, SONNET, LLM
from albie.pending import PendingStore
from albie.receipts import ReceiptExtraction
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, Purchase, StockMovement, Usage
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet


def reply(payload, stop="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason=stop,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0),
    )


GOOD = {"is_receipt": True, "vendor": "Puregold", "date": "2026-11-10", "total": 1500,
        "lines": [
            {"description": "FIRST CLASS FLOUR", "qty": 1, "unit": "sack", "line_total": 1200, "category": "ingredients"},
            {"description": "LPG", "qty": 1, "unit": "", "line_total": 300, "category": "fuel"},
        ]}
BAD_SUM = {**GOOD, "total": 1700}


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    await client.commit(appends=[
        InventoryItem(item_id="flour-bread", name="Bread flour", aliases="first class flour",
                      base_unit="g", pack_size_base=D(25000))])
    return client


def make_llm(sheets, *replies):
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=list(replies))
    return LLM(client, sheets), client


def models_called(client):
    return [c.kwargs["model"] for c in client.messages.create.call_args_list]


# ---------- LLM wrapper ----------

async def extract(llm, **kw):
    from albie import receipts
    return await llm.extract(ReceiptExtraction, purpose="t", system="s", content=[{"type": "text", "text": "x"}],
                             check=receipts.sum_problem, **kw)


async def test_haiku_success_is_one_call_and_logged(sheets):
    llm, client = make_llm(sheets, reply(GOOD))
    out = await extract(llm)
    assert out.model == HAIKU and not out.flagged and models_called(client) == [HAIKU]
    usage, = await sheets.read(Usage)
    assert (usage.model, usage.input_tokens, usage.output_tokens, usage.ok) == (HAIKU, 1000, 200, True)
    assert usage.cost_usd == D("0.000200")  # 1000 * $0.10/M + 200 * $0.50/M
    assert client.messages.create.call_args.kwargs["max_tokens"] > 0


def test_cost_per_model():
    from albie.llm import cost_usd
    assert cost_usd(SONNET, 1000, 200) == D("0.004000")
    assert cost_usd(SONNET, 1000, 0, cache_read_tokens=10_000) == D("0.003000")
    assert cost_usd(HAIKU, 200_000, 0) == D("0.100000")  # long-prompt rate
    assert cost_usd("claude-unknown", 1, 1) is None


async def test_invalid_json_retries_once_on_sonnet(sheets):
    llm, client = make_llm(sheets, reply("not json"), reply(GOOD))
    out = await extract(llm)
    assert out.model == SONNET and not out.flagged and models_called(client) == [HAIKU, SONNET]
    assert [u.ok for u in await sheets.read(Usage)] == [False, True]


async def test_two_invalid_outputs_return_none(sheets):
    llm, client = make_llm(sheets, reply("nope"), reply({"is_receipt": "maybe"}))
    assert await extract(llm) is None
    assert len(models_called(client)) == 2


async def test_sum_mismatch_goes_to_sonnet_and_is_flagged_if_still_wrong(sheets):
    llm, client = make_llm(sheets, reply(BAD_SUM), reply(BAD_SUM))
    out = await extract(llm)
    assert out.model == SONNET and out.flagged


async def test_sonnet_fixes_a_sum_mismatch(sheets):
    llm, _ = make_llm(sheets, reply(BAD_SUM), reply(GOOD))
    out = await extract(llm)
    assert out.model == SONNET and not out.flagged


async def test_api_error_falls_back_then_gives_up(sheets):
    err = anthropic.APIConnectionError(request=MagicMock())
    llm, client = make_llm(sheets, err, err)
    assert await extract(llm) is None


async def test_truncated_output_is_invalid(sheets):
    llm, client = make_llm(sheets, reply(json.dumps(GOOD), stop="max_tokens"), reply(GOOD))
    assert (await extract(llm)).model == SONNET


# ---------- flow ----------

def photo_update(user_id=111):
    update = make_update(user_id, text=None)
    update.effective_message.photo = [MagicMock(file_id="small"), MagicMock(file_id="big")]
    file = MagicMock()
    file.download_as_bytearray = AsyncMock(return_value=bytearray(b"jpegbytes"))
    update.effective_message.photo[-1].get_file = AsyncMock(return_value=file)
    update.effective_message.document = None
    status = MagicMock()
    status.edit_text = AsyncMock()
    update.effective_message.reply_text = AsyncMock(return_value=status)
    return update, status


def ctx(sheets, llm):
    c = MagicMock()
    c.bot_data = {"sheets": sheets, "llm": llm, "pending": PendingStore()}
    return c


def callback(data, user_id=111):
    update = make_update(user_id)
    q = MagicMock()
    q.data, q.answer = data, AsyncMock()
    q.edit_message_text, q.edit_message_reply_markup = AsyncMock(), AsyncMock()
    q.message.reply_text, q.message.edit_text = AsyncMock(), AsyncMock()
    update.callback_query = q
    return update, q


def sent_card(status):
    args, kwargs = status.edit_text.call_args
    buttons = [b.callback_data for row in kwargs["reply_markup"].inline_keyboard for b in row]
    return args[0], buttons


async def test_photo_makes_a_card_and_writes_nothing(sheets):
    llm, client = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    text, buttons = sent_card(status)
    assert "Puregold" in text and "Bread flour: +25000 g" in text
    assert [b.split(":")[1] for b in buttons] == ["ok", "ed", "no"]
    assert await sheets.read(Purchase) == [] and await sheets.read(StockMovement) == []
    content = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert content[0]["type"] == "image"


async def test_confirm_commits_purchases_and_stock_once(sheets):
    llm, _ = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)

    up, q = callback(buttons[0], user_id=222)
    await receipt_flow.on_callback(up, c)
    purchases, moves = await sheets.read(Purchase), await sheets.read(StockMovement)
    assert len(purchases) == 2 and len(moves) == 1
    assert moves[0].qty_delta_base == D(25000) and moves[0].user_id == 222
    assert {p.user_id for p in purchases} == {222}

    # a second tap on the same button must not write again
    up2, q2 = callback(buttons[0])
    await receipt_flow.on_callback(up2, c)
    assert len(await sheets.read(Purchase)) == 2
    assert "expired or was already handled" in q2.message.reply_text.call_args.args[0]


async def test_cancel_writes_nothing(sheets):
    llm, _ = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)
    up, q = callback(buttons[2])
    await receipt_flow.on_callback(up, c)
    assert await sheets.read(Purchase) == []
    assert "Cancelled" in q.edit_message_text.call_args.args[0]


async def test_failed_write_keeps_the_draft_for_retry(sheets):
    llm, _ = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)
    sheets._ss.fail_next_batch_update = True
    up, q = callback(buttons[0])
    await receipt_flow.on_callback(up, c)
    assert "Nothing was written" in q.message.reply_text.call_args.args[0]
    up, q = callback(buttons[0])
    await receipt_flow.on_callback(up, c)
    assert len(await sheets.read(Purchase)) == 2


async def test_unreadable_receipt_asks_instead_of_writing(sheets):
    llm, _ = make_llm(sheets, reply("garbage"), reply("garbage"))
    update, status = photo_update()
    await receipt_flow.on_photo(update, ctx(sheets, llm))
    assert "couldn't read" in status.edit_text.call_args.args[0]
    assert await sheets.read(Purchase) == []


async def test_not_a_receipt(sheets):
    llm, _ = make_llm(sheets, reply({"is_receipt": False}))
    update, status = photo_update()
    await receipt_flow.on_photo(update, ctx(sheets, llm))
    assert "couldn't read" in status.edit_text.call_args.args[0]


async def test_suggestion_can_be_vetoed_then_logs_expense_only(sheets):
    faded = {**GOOD, "lines": [{"description": "FIRST CLAS FLOUR", "qty": 1, "unit": "sack",
                                "line_total": 1500, "category": "ingredients"}]}
    llm, _ = make_llm(sheets, reply(faded))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    text, buttons = sent_card(status)
    assert "closest match" in text and buttons[-1].startswith("rc:rj:")

    up, q = callback(buttons[-1])
    await receipt_flow.on_callback(up, c)
    text, buttons = sent_card(q.message)
    assert "expense only" in text and len(buttons) == 3
    up, q = callback(buttons[0])
    await receipt_flow.on_callback(up, c)
    assert len(await sheets.read(Purchase)) == 1 and await sheets.read(StockMovement) == []


async def test_edit_flow_applies_reply_and_shows_new_card(sheets):
    fixed = {**GOOD, "total": 1500, "vendor": "SM Savemore"}
    llm, client = make_llm(sheets, reply(GOOD), reply(fixed))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)

    up, q = callback(buttons[1])
    await receipt_flow.on_callback(up, c)
    assert "What should I change" in q.message.reply_text.call_args.args[0]

    msg = make_update(111, text="vendor is SM Savemore")
    await receipt_flow.on_text(msg, c)
    card = msg.effective_message.reply_text.call_args
    assert "SM Savemore" in card.args[0]
    sent = json.loads(client.messages.create.call_args.kwargs["messages"][0]["content"][0]["text"])
    assert sent["correction_request"] == "vendor is SM Savemore"
    assert await sheets.read(Purchase) == []  # still nothing written
    # the old card is dead, the new one works
    up, q = callback(buttons[0])
    await receipt_flow.on_callback(up, c)
    assert await sheets.read(Purchase) == []
    new_ok = card.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    up, q = callback(new_ok)
    await receipt_flow.on_callback(up, c)
    assert {p.vendor for p in await sheets.read(Purchase)} == {"SM Savemore"}


async def test_dropping_a_line_in_an_edit_retotals_the_receipt(sheets):
    dropped = {**GOOD, "lines": GOOD["lines"][:1]}  # model removes a line but leaves the total
    llm, _ = make_llm(sheets, reply(GOOD), reply(dropped))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)
    up, q = callback(buttons[1])
    await receipt_flow.on_callback(up, c)
    msg = make_update(111, text="drop the second line")
    await receipt_flow.on_text(msg, c)
    card = msg.effective_message.reply_text.call_args
    up, q = callback(card.kwargs["reply_markup"].inline_keyboard[0][0].callback_data)
    await receipt_flow.on_callback(up, c)
    rows = await sheets.read(Purchase)
    assert len(rows) == 1
    assert rows[0].receipt_total == rows[0].line_total  # only the kept line is totaled


async def test_plain_text_without_pending_edit_is_ignored(sheets):
    llm, client = make_llm(sheets)
    msg = make_update(111, text="hello")
    await receipt_flow.on_text(msg, ctx(sheets, llm))
    msg.effective_message.reply_text.assert_not_called()
    client.messages.create.assert_not_called()


async def test_photo_reference_is_saved_and_survives_an_edit(sheets):
    llm, _ = make_llm(sheets, reply(GOOD), reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    _, buttons = sent_card(status)
    up, _ = callback(buttons[1])
    await receipt_flow.on_callback(up, c)
    msg = make_update(111, text="no change")
    await receipt_flow.on_text(msg, c)
    new_ok = msg.effective_message.reply_text.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    up, _ = callback(new_ok)
    await receipt_flow.on_callback(up, c)
    assert {p.photo for p in await sheets.read(Purchase)} == {"photo:big"}


async def test_cancelled_receipt_keeps_no_photo(sheets):
    llm, _ = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    up, _ = callback(sent_card(status)[1][2])
    await receipt_flow.on_callback(up, c)
    assert await sheets.read(Purchase) == []


def command(sheets, llm, *args):
    update = make_update(111, text="/receipt")
    update.effective_message.reply_photo = AsyncMock()
    update.effective_message.reply_document = AsyncMock()
    c = ctx(sheets, llm)
    c.args = list(args)
    return update, c


async def test_receipt_command_sends_back_the_photo(sheets):
    llm, _ = make_llm(sheets, reply(GOOD))
    c = ctx(sheets, llm)
    update, status = photo_update()
    await receipt_flow.on_photo(update, c)
    up, q = callback(sent_card(status)[1][0])
    await receipt_flow.on_callback(up, c)
    receipt_id = (await sheets.read(Purchase))[0].receipt_id

    cmd, cc = command(sheets, llm, receipt_id.upper())
    await receipt_flow.on_receipt_command(cmd, cc)
    args, kwargs = cmd.effective_message.reply_photo.call_args
    assert args[0] == "big" and "Puregold" in kwargs["caption"] and "₱1,500.00" in kwargs["caption"]


async def test_receipt_command_unknown_id_and_no_photo(sheets):
    llm, _ = make_llm(sheets)
    cmd, cc = command(sheets, llm, "R-nope")
    await receipt_flow.on_receipt_command(cmd, cc)
    assert "don't have" in cmd.effective_message.reply_text.call_args.args[0]

    await sheets.commit(appends=[Purchase(receipt_id="R-old", purchase_date=date(2026, 11, 1), line_total=D(10))])
    cmd, cc = command(sheets, llm, "R-old")
    await receipt_flow.on_receipt_command(cmd, cc)
    assert "No photo was saved" in cmd.effective_message.reply_text.call_args.args[0]
    cmd, cc = command(sheets, llm)
    await receipt_flow.on_receipt_command(cmd, cc)
    assert "Send me a photo" in cmd.effective_message.reply_text.call_args.args[0]
