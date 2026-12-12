from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock, MagicMock

import pytest

from albie import clock, order_flow
from albie.chat import History
from albie.pending import PendingStore
from albie.sheets import SheetsClient
from albie.sheets.models import Order, Product
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet

ALLOWED = frozenset({111, 222})


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    await client.commit(appends=[
        Product(product_id="ensaymada", name="Ensaymada", aliases="ensy", default_price=D(45)),
    ])
    return client


def type_row(sheets, **kw):
    """Append a hand-typed orders row (blank order_id) straight into the fake Sheet."""
    base = dict(customer_name="Maria", product_id="ensy", qty=12,
                pickup_date=(clock.today() + timedelta(days=2)).isoformat())
    base |= kw
    sheets._ss.grid("orders").append([base.get(h, "") for h in Order.headers()])


def ctx(sheets):
    c = MagicMock()
    c.bot_data = {"sheets": sheets, "pending": PendingStore(), "history": History()}
    c.args = []
    return c


def sent(bot):
    return [call.args for call in bot.send_message.await_args_list]


async def test_poll_fills_the_row_once_and_notifies_both_users(sheets):
    type_row(sheets)
    bot = MagicMock(send_message=AsyncMock())
    await order_flow.check_new_rows(bot, sheets, ALLOWED, set())
    assert {uid for uid, _ in sent(bot)} == {111, 222}
    assert "Maria" in sent(bot)[0][1] and "540.00" in sent(bot)[0][1]
    row, = await sheets.read(Order)
    assert (row.product_id, row.status, row.payment_status, row.total) == ("ensaymada", "new", "unpaid", D(540))
    assert row.order_id.startswith("O-")
    bot.send_message.reset_mock()
    await order_flow.check_new_rows(bot, sheets, ALLOWED, set())  # nothing left to do
    bot.send_message.assert_not_awaited()
    assert (await sheets.read(Order))[0].order_id == row.order_id


async def test_invalid_row_is_reported_once_and_left_alone(sheets):
    type_row(sheets, qty=0)
    bot = MagicMock(send_message=AsyncMock())
    reported: set[str] = set()
    await order_flow.check_new_rows(bot, sheets, ALLOWED, reported)
    assert len(sent(bot)) == 2 and "Row 2" in sent(bot)[0][1] and "more than 0" in sent(bot)[0][1]
    assert sheets._ss.grid("orders")[1][0] == ""
    bot.send_message.reset_mock()
    await order_flow.check_new_rows(bot, sheets, ALLOWED, reported)
    bot.send_message.assert_not_awaited()
    sheets._ss.grid("orders")[1][Order.headers().index("qty")] = 5  # fixed by hand: picked up now
    await order_flow.check_new_rows(bot, sheets, ALLOWED, reported)
    assert len(sent(bot)) == 2 and (await sheets.read(Order))[0].qty == D(5)


async def test_one_blocked_user_does_not_stop_the_other(sheets):
    type_row(sheets)
    bot = MagicMock(send_message=AsyncMock(side_effect=[RuntimeError("blocked"), None]))
    await order_flow.check_new_rows(bot, sheets, ALLOWED, set())
    assert bot.send_message.await_count == 2


async def test_row_filled_in_meanwhile_is_not_overwritten(sheets):
    type_row(sheets)
    written = await sheets.fill_blank_key_rows(Order, {2: {"order_id": "O-first"}})
    again = await sheets.fill_blank_key_rows(Order, {2: {"order_id": "O-second"}})
    assert written == [2] and again == [] and sheets._ss.grid("orders")[1][0] == "O-first"


async def tap(c, data, user_id=111):
    update = make_update(user_id)
    q = MagicMock()
    q.data, q.answer = data, AsyncMock()
    q.edit_message_text, q.edit_message_reply_markup = AsyncMock(), AsyncMock()
    q.message.reply_text = AsyncMock()
    update.callback_query = q
    await order_flow.on_callback(update, c)
    return q


async def accepted(sheets):
    type_row(sheets)
    await order_flow.check_new_rows(MagicMock(send_message=AsyncMock()), sheets, ALLOWED, set())
    return (await sheets.read(Order))[0]


async def test_confirm_contacted_and_paid_buttons(sheets):
    c, order = ctx(sheets), await accepted(sheets)
    await tap(c, f"or:ok:{order.order_id}")
    await tap(c, f"or:ct:{order.order_id}")
    await tap(c, f"or:ct:{order.order_id}")  # double tap changes nothing
    q = await tap(c, f"or:pd:{order.order_id}")
    row, = await sheets.read(Order)
    assert (row.status, row.payment_status, row.amount_paid) == ("confirmed", "paid", D(540))
    assert row.notes.count("Contacted") == 1
    assert "paid" in q.edit_message_text.await_args.args[0]
    assert q.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text.endswith("Contacted")


async def test_buttons_on_a_cancelled_order_change_nothing(sheets):
    c, order = ctx(sheets), await accepted(sheets)
    from albie.sheets import RowUpdate
    await sheets.commit(updates=[RowUpdate(Order, order.order_id, {"status": "cancelled"})])
    q = await tap(c, f"or:pd:{order.order_id}")
    assert (await sheets.read(Order))[0].payment_status == "unpaid"
    assert "cancelled" in q.message.reply_text.await_args.args[0]


async def test_failed_write_tells_the_user_and_changes_nothing(sheets):
    c, order = ctx(sheets), await accepted(sheets)
    sheets._ss.fail_next_batch_update = True
    q = await tap(c, f"or:ok:{order.order_id}")
    assert "Nothing was changed" in q.message.reply_text.await_args.args[0]
    assert (await sheets.read(Order))[0].status == "new"


async def order_command(c, text):
    update = make_update(111, text=text)
    await order_flow.on_order_command(update, c)
    return update.effective_message.reply_text


async def test_order_command_writes_only_after_confirm(sheets):
    c = ctx(sheets)
    reply = await order_command(c, "/order Maria | ensaymada 12 | tomorrow | 0917")
    assert await sheets.read(Order) == []
    card = reply.await_args.args[0]
    assert "Maria" in card and "540.00" in card
    draft_id = reply.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data.split(":")[2]
    q = await tap(c, f"or:dok:{draft_id}")
    row, = await sheets.read(Order)
    assert (row.status, row.customer_name, row.contact) == ("confirmed", "Maria", "0917")
    assert "Maria" in q.edit_message_text.await_args.args[0]
    q = await tap(c, f"or:dok:{draft_id}")  # second tap cannot save twice
    assert len(await sheets.read(Order)) == 1
    assert "expired or was already handled" in q.message.reply_text.await_args.args[0]


async def test_order_command_cancel_and_errors(sheets):
    c = ctx(sheets)
    reply = await order_command(c, "/order Maria | ensaymada 12 | tomorrow")
    draft_id = reply.await_args.kwargs["reply_markup"].inline_keyboard[0][1].callback_data.split(":")[2]
    await tap(c, f"or:dno:{draft_id}")
    assert await sheets.read(Order) == []
    assert "don't know" in (await order_command(c, "/order Maria | croissant 3 | fri")).await_args.args[0]
    assert "/order customer" in (await order_command(c, "/order")).await_args.args[0]


async def test_orders_command_lists_upcoming(sheets):
    await accepted(sheets)
    update = make_update(111, text="/orders")
    await order_flow.on_orders_command(update, ctx(sheets))
    text = update.effective_message.reply_text.await_args.args[0]
    assert "Upcoming orders" in text and "Maria" in text and "not confirmed" in text
