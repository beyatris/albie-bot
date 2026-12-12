from datetime import time, timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock, MagicMock

import pytest

from albie import chat_flow, clock, count_flow
from albie.app import build_application
from albie.chat import History
from albie.config import ConfigError, load_settings
from albie.pending import PendingStore
from albie.sheets import SheetsClient
from albie.sheets.models import InventoryItem, StockMovement
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    today = clock.today()
    await client.commit(appends=[
        InventoryItem(item_id="flour", name="Flour", base_unit="g", is_key=True),
        InventoryItem(item_id="eggs", name="Eggs", base_unit="pcs", is_key=True),
        InventoryItem(item_id="sugar", name="Sugar", base_unit="g"),  # not key
        InventoryItem(item_id="butter", name="Butter", base_unit="g", is_key=True),
        StockMovement(effective_date=today, item_id="flour", qty_delta_base=D(13200), reason="purchase"),
        StockMovement(effective_date=today, item_id="eggs", qty_delta_base=D(30), reason="purchase"),
        StockMovement(effective_date=today, item_id="butter", qty_delta_base=D(2000), reason="purchase"),
    ])
    return client


def make_ctx(sheets):
    c = MagicMock()
    c.bot_data = {"sheets": sheets, "llm": MagicMock(), "pending": PendingStore(), "history": History()}
    c.bot = MagicMock(send_message=AsyncMock())
    c.args = []
    return c


async def tap(c, data, user_id=111):
    update = make_update(user_id)
    q = MagicMock()
    q.data, q.answer = data, AsyncMock()
    q.edit_message_text, q.edit_message_reply_markup = AsyncMock(), AsyncMock()
    q.message.reply_text = AsyncMock()
    update.callback_query = q
    await count_flow.on_callback(update, c)
    return q


async def answer(c, text, user_id=111):
    update = make_update(user_id, text=text)
    await chat_flow.on_text(update, c)
    return update.effective_message.reply_text


async def start(c, user_id=111):
    """Tap Start and return the reply_text mock that receives the questions."""
    q = await tap(c, "cn:start", user_id)
    return q.message.reply_text


def last(reply_text):
    return reply_text.call_args.args[0]


def final_card(reply_text):
    call = reply_text.call_args
    buttons = [b.callback_data for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
    return call.args[0], buttons


async def test_offer_lists_only_key_items_and_has_a_start_button(sheets):
    c = make_ctx(sheets)
    await count_flow.on_count_command(make_update(111), c)
    chat_id, text = c.bot.send_message.call_args.args
    assert "3 item(s)" in text
    assert c.bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "cn:start"


async def test_no_key_items_says_how_to_fix_it(sheets):
    c = make_ctx(sheets)
    for row in sheets._ss.grid("inventory")[1:]:
        row[InventoryItem.headers().index("is_key")] = False
    await count_flow.on_count_command(make_update(111), c)
    assert "is_key" in c.bot.send_message.call_args.args[1]


async def test_walk_through_then_confirm_writes_corrections_and_last_counted(sheets):
    c = make_ctx(sheets)
    ask = await start(c)
    assert "Count 1 of 3: Flour" in last(ask)
    assert "13" not in last(ask)  # blind count: records are not shown while counting

    reply = await answer(c, "12kg")  # records 13.2 kg -> -1.2 kg
    assert "Count 2 of 3: Eggs" in last(reply)
    reply = await answer(c, "30")  # pcs need no unit; matches
    assert "Count 3 of 3: Butter" in last(reply)
    reply = await answer(c, "2000 g")  # matches
    text, buttons = final_card(reply)
    assert "Flour: counted 12 kg (records 13.2 kg) → −1.2 kg" in text
    assert "Eggs: counted 30 pcs (records 30 pcs) → matches" in text
    assert [b.split(":")[1] for b in buttons] == ["ok", "no"]
    assert len([m for m in await sheets.read(StockMovement) if m.reason == "count_correction"]) == 0  # not yet

    q = await tap(c, buttons[0])
    fixes = [m for m in await sheets.read(StockMovement) if m.reason == "count_correction"]
    assert [(m.item_id, m.qty_delta_base) for m in fixes] == [("flour", D(-1200))]  # only real differences
    items = {i.item_id: i for i in await sheets.read(InventoryItem)}
    assert all(items[i].last_counted_at is not None for i in ("flour", "eggs", "butter"))  # a match still counts
    assert items["sugar"].last_counted_at is None
    assert "3 item(s) counted, 1 correction(s)" in q.edit_message_text.call_args.args[0]
    assert not count_flow.active(c, 111)


async def test_skip_leaves_the_item_alone(sheets):
    c = make_ctx(sheets)
    await start(c)
    q = await tap(c, "cn:skip")
    assert "Count 2 of 3: Eggs" in last(q.message.reply_text)
    await answer(c, "28")
    reply = await answer(c, "1.5kg")
    text, buttons = final_card(reply)
    assert "Flour" not in text and "Eggs" in text and "Butter" in text
    await tap(c, buttons[0])
    items = {i.item_id: i for i in await sheets.read(InventoryItem)}
    assert items["flour"].last_counted_at is None


async def test_stop_shows_what_was_counted_so_far(sheets):
    c = make_ctx(sheets)
    await start(c)
    await answer(c, "13.2kg")
    q = await tap(c, "cn:stop")
    text, _ = final_card(q.message.reply_text)
    assert "Flour" in text and "Eggs" not in text
    assert not count_flow.active(c, 111)


async def test_stopping_before_any_answer_saves_nothing(sheets):
    c = make_ctx(sheets)
    await start(c)
    q = await tap(c, "cn:stop")
    assert "Nothing counted" in last(q.message.reply_text)


@pytest.mark.parametrize("text, expected", [
    ("12kg", D(12000)), ("800 g", D(800)), ("1,5 kg", D(1500)), ("0", D(0)), ("0kg", D(0)),
])
def test_amounts_are_parsed_to_base_units(text, expected):
    item = InventoryItem(item_id="flour", name="Flour", base_unit="g")
    assert count_flow.parse_answer(text, item) == expected


def test_bad_answers_say_what_to_fix():
    grams = InventoryItem(item_id="flour", name="Flour", base_unit="g")
    pieces = InventoryItem(item_id="eggs", name="Eggs", base_unit="pcs")
    assert "what?" in count_flow.parse_answer("12", grams)  # blank unit on a weight item
    assert "Skip" in count_flow.parse_answer("a lot", grams)
    assert "Skip" in count_flow.parse_answer("sold 10 pandesal", grams)
    assert "can't turn" in count_flow.parse_answer("3 sacks", grams)  # no pack size on the item
    assert count_flow.parse_answer("24", pieces) == D(24)
    assert "too big" in count_flow.parse_answer("99999999999", pieces)


async def test_a_bad_answer_asks_again_for_the_same_item(sheets):
    c = make_ctx(sheets)
    await start(c)
    reply = await answer(c, "12")
    assert "12 what?" in last(reply)
    reply = await answer(c, "12kg")
    assert "Count 2 of 3: Eggs" in last(reply)


async def test_session_expires_after_quiet_time_and_text_goes_back_to_chat(sheets):
    c = make_ctx(sheets)
    await start(c)
    c.bot_data["counts"][111].touched = clock.now() - timedelta(minutes=31)
    assert not count_flow.active(c, 111)
    q = await tap(c, "cn:skip")
    assert "ended" in last(q.message.reply_text)


async def test_count_is_redone_against_current_records_at_confirm(sheets):
    c = make_ctx(sheets)
    await start(c)
    await answer(c, "13.2kg")  # matches at the time
    await answer(c, "30")
    reply = await answer(c, "2kg")
    _, buttons = final_card(reply)
    await sheets.commit(appends=[StockMovement(effective_date=clock.today(), item_id="flour", qty_delta_base=D(-1000), reason="sale")])
    await tap(c, buttons[0])
    fixes = [m for m in await sheets.read(StockMovement) if m.reason == "count_correction"]
    assert [(m.item_id, m.qty_delta_base) for m in fixes] == [("flour", D(1000))]  # counted 13.2 kg stays the truth


async def test_cancel_writes_nothing(sheets):
    c = make_ctx(sheets)
    await start(c)
    for a in ("1kg", "1", "1kg"):
        reply = await answer(c, a)
    _, buttons = final_card(reply)
    q = await tap(c, buttons[1])
    assert "Nothing was saved" in q.edit_message_text.call_args.args[0]
    assert [m for m in await sheets.read(StockMovement) if m.reason == "count_correction"] == []
    await tap(c, buttons[0])  # the card is gone: a late Confirm can't write
    assert [m for m in await sheets.read(StockMovement) if m.reason == "count_correction"] == []


async def test_failed_write_keeps_the_card_for_a_retry(sheets):
    c = make_ctx(sheets)
    await start(c)
    for a in ("1kg", "1", "1kg"):
        reply = await answer(c, a)
    _, buttons = final_card(reply)
    sheets._ss.fail_next_batch_update = True
    q = await tap(c, buttons[0])
    assert "Nothing was written" in last(q.message.reply_text)
    await tap(c, buttons[0])
    assert len([m for m in await sheets.read(StockMovement) if m.reason == "count_correction"]) == 3


async def test_sessions_are_per_user(sheets):
    c = make_ctx(sheets)
    await start(c, 111)
    assert count_flow.active(c, 111) and not count_flow.active(c, 222)


# ---------- the scheduled prompt ----------

async def test_scheduled_prompt_goes_to_every_allowed_user(sheets):
    c = make_ctx(sheets)
    await count_flow.make_scheduled_prompt(frozenset({111, 222}))(c)
    assert sorted(call.args[0] for call in c.bot.send_message.call_args_list) == [111, 222]


async def test_one_failed_send_does_not_stop_the_other_user(sheets):
    c = make_ctx(sheets)
    c.bot.send_message = AsyncMock(side_effect=[RuntimeError("blocked"), None])
    await count_flow.make_scheduled_prompt(frozenset({111, 222}))(c)
    assert c.bot.send_message.await_count == 2


def test_the_app_schedules_the_weekly_count(env):
    app = build_application(load_settings(env))
    job, = app.job_queue.get_jobs_by_name("weekly_count")
    trigger = job.job.trigger  # APScheduler cron trigger: Sunday 18:00 Manila by default
    fields = {f.name: str(f) for f in trigger.fields}
    assert (fields["day_of_week"], fields["hour"], fields["minute"]) == ("sun", "18", "0")
    assert str(trigger.timezone) == "Asia/Manila"


def test_count_day_and_time_come_from_the_environment(env):
    s = load_settings({**env, "COUNT_DAY": "Friday", "COUNT_TIME": "7:30"})
    assert (s.count_day, s.count_time) == ("fri", time(7, 30))
    default = load_settings(env)
    assert (default.count_day, default.count_time) == ("sun", time(18, 0))


@pytest.mark.parametrize("key, value", [("COUNT_DAY", "someday"), ("COUNT_TIME", "25:00"), ("COUNT_TIME", "evening")])
def test_bad_schedule_values_are_rejected(env, key, value):
    with pytest.raises(ConfigError, match=key):
        load_settings({**env, key: value})


def test_the_app_schedules_the_orders_poll(env):
    app = build_application(load_settings({**env, "ORDERS_POLL_MINUTES": "5"}))
    job, = app.job_queue.get_jobs_by_name("orders_poll")
    assert job.job.trigger.interval.total_seconds() == 300
