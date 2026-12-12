from datetime import time, timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock, MagicMock

import pytest

from albie import clock, daily, daily_flow, entries
from albie.app import build_application
from albie.chat import History
from albie.config import ConfigError, load_settings
from albie.pending import PendingStore
from albie.sheets import SheetsClient
from albie.sheets.models import (
    DailyStatus, InventoryItem, Order, Product, RecipeLine, Sale, StockMovement,
)
from tests.conftest import make_update
from tests.fake_sheets import FakeSpreadsheet

ALLOWED = frozenset({111, 222})
TODAY = clock.today()
LAST_WEEK = TODAY - timedelta(days=7)


def sale(day, product="ensaymada", qty=10, price=45, **kw):
    return Sale(sale_date=day, product_id=product, qty=D(qty), unit_price=D(price), total=D(qty) * D(price),
                source="text", **kw)


@pytest.fixture
async def sheets():
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    await client.commit(appends=[
        Product(product_id="ensaymada", name="Ensaymada", default_price=D(45)),
        Product(product_id="pandesal", name="Pandesal", default_price=D(5)),
        Product(product_id="old", name="Old Loaf", default_price=D(30), active=False),
        RecipeLine(product_id="ensaymada", item_id="flour", qty_base_per_unit=D(50)),
        InventoryItem(item_id="flour", name="Flour", base_unit="g", reorder_level=D(5000)),
        InventoryItem(item_id="eggs", name="Eggs", base_unit="pcs", reorder_level=D(10)),
        StockMovement(effective_date=TODAY, item_id="flour", qty_delta_base=D(1200), reason="purchase"),
        StockMovement(effective_date=TODAY, item_id="eggs", qty_delta_base=D(30), reason="purchase"),
    ])
    return client


def ctx(sheets):
    c = MagicMock()
    c.bot_data = {"sheets": sheets, "pending": PendingStore(), "history": History()}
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
    await daily_flow.on_callback(update, c)
    return q


# ---------- day status ----------


def test_a_day_with_sales_is_logged_closed_needs_a_tap_and_the_rest_is_unconfirmed():
    closed = DailyStatus(date=TODAY, status="closed")
    assert daily.day_status(TODAY, [], [sale(TODAY)]) == "logged"
    assert daily.day_status(TODAY, [closed], []) == "closed"
    assert daily.day_status(TODAY, [], []) == "unconfirmed"
    assert daily.day_status(TODAY, [DailyStatus(date=LAST_WEEK, status="closed")], []) == "unconfirmed"


def test_sales_win_over_a_closed_mark_and_reversed_sales_do_not_count():
    closed = DailyStatus(date=TODAY, status="closed")
    assert daily.day_status(TODAY, [closed], [sale(TODAY)]) == "logged"
    s = sale(TODAY)
    undo = sale(TODAY, reverses_sale_id=s.sale_id)
    assert daily.day_status(TODAY, [closed], [s, undo]) == "closed"
    assert daily.day_status(TODAY, [], [s, undo]) == "unconfirmed"


# ---------- same as usual ----------


def test_usual_copies_the_same_weekday_last_week_with_its_prices():
    sales = [sale(LAST_WEEK, qty=10), sale(LAST_WEEK, qty=5), sale(LAST_WEEK, "pandesal", qty=40, price=6),
             sale(TODAY - timedelta(days=1), qty=99)]
    products = [Product(product_id="ensaymada", name="Ensaymada"), Product(product_id="pandesal", name="Pandesal")]
    recipes = [RecipeLine(product_id="ensaymada", item_id="flour", qty_base_per_unit=D(50))]
    draft = daily.usual_draft(TODAY, sales, products, recipes)
    assert [(ln.product.product_id, ln.qty, ln.unit_price) for ln in draft.lines] == [
        ("ensaymada", D(15), D(45)), ("pandesal", D(40), D(6))]
    assert draft.sale_date == TODAY and draft.source == "checkin" and "Same as" in draft.note
    assert any("No recipe for Pandesal" in w for w in draft.warnings)
    assert entries.build_sale_rows(draft, 111)[0].source == "checkin"


def test_usual_without_a_sale_last_week_says_so():
    msg = daily.usual_draft(TODAY, [sale(TODAY - timedelta(days=1))], [], [])
    assert isinstance(msg, str) and "no usual to repeat" in msg


def test_usual_leaves_out_products_no_longer_sold_and_warns_if_today_has_sales():
    products = [Product(product_id="ensaymada", name="Ensaymada"),
                Product(product_id="old", name="Old Loaf", active=False),
                Product(product_id="filling", name="Filling", kind="prep")]
    sales = [sale(LAST_WEEK), sale(LAST_WEEK, "old"), sale(LAST_WEEK, "gone"), sale(TODAY, qty=3)]
    draft = daily.usual_draft(TODAY, sales, products, [])
    assert [ln.product.product_id for ln in draft.lines] == ["ensaymada"]
    text = " ".join(draft.warnings)
    assert "Old Loaf" in text and "gone" in text and "already logged" in text


def test_usual_ignores_last_weeks_reversed_sales():
    s = sale(LAST_WEEK)
    msg = daily.usual_draft(TODAY, [s, sale(LAST_WEEK, reverses_sale_id=s.sale_id)], [], [])
    assert isinstance(msg, str)


# ---------- briefing ----------


def order(**kw):
    base = dict(customer_name="Maria", product_id="ensaymada", qty=D(12), pickup_date=TODAY, total=D(540))
    return Order(**(base | kw))


def briefing(orders, items=(), moves=()):
    products = [Product(product_id="ensaymada", name="Ensaymada")]
    return daily.render_briefing(TODAY, list(orders), products, list(items), list(moves))


def test_briefing_lists_todays_pickups_unpaid_balances_and_low_stock():
    orders = [
        order(),
        order(customer_name="Ben", pickup_date=TODAY + timedelta(days=2), amount_paid=D(100), total=D(300)),
        order(customer_name="Cara", payment_status="paid"),
        order(customer_name="Dan", status="cancelled"),
    ]
    items = [InventoryItem(item_id="flour", name="Flour", base_unit="g", reorder_level=D(5000)),
             InventoryItem(item_id="eggs", name="Eggs", base_unit="pcs", reorder_level=D(10))]
    moves = [StockMovement(effective_date=TODAY, item_id="flour", qty_delta_base=D(1200), reason="purchase"),
             StockMovement(effective_date=TODAY, item_id="eggs", qty_delta_base=D(30), reason="purchase")]
    text = briefing(orders, items, moves)
    due = text.split("Unpaid balances")[0]
    assert "Maria" in due and "Cara" in due and "Ben" not in due and "Dan" not in due
    owed = text.split("Unpaid balances")[1].split("Low stock")[0]
    assert "Maria · ₱540.00" in owed and "Ben · ₱200.00" in owed and "Cara" not in owed and "Dan" not in owed
    assert "Total owed ₱740.00" in owed
    low = text.split("Low stock")[1]
    assert "Flour: 1.2 kg" in low and "Eggs" not in low


def test_briefing_says_so_when_there_is_nothing():
    text = briefing([])
    assert "Nothing due today." in text and "None." in text and "Nothing at or below" in text


def test_briefing_caps_the_unpaid_list_and_escapes_names():
    orders = [order(customer_name=f"C{i}", pickup_date=TODAY + timedelta(days=i)) for i in range(11)]
    orders.append(order(customer_name="<b>Eve</b>", pickup_date=TODAY + timedelta(days=30)))
    text = briefing(orders)
    assert "…and 4 more" in text
    assert "<b>Eve</b>" not in text.replace("<b>Good morning", "")  # never reaches the list, and never unescaped
    assert "&lt;b&gt;Eve" in briefing([order(customer_name="<b>Eve</b>")])


# ---------- the check-in job ----------


async def test_checkin_goes_to_both_users_with_three_buttons(sheets):
    c = ctx(sheets)
    await daily_flow.make_checkin(ALLOWED)(c)
    assert sorted(call.args[0] for call in c.bot.send_message.call_args_list) == [111, 222]
    call = c.bot.send_message.call_args
    assert "Any sales today?" in call.args[1]
    assert [b.callback_data.split(":")[1] for b in call.kwargs["reply_markup"].inline_keyboard[0]] == ["log", "usual", "closed"]


async def test_checkin_is_skipped_when_sales_are_in_or_the_day_is_closed(sheets):
    c = ctx(sheets)
    await sheets.commit(appends=[sale(TODAY)])
    await daily_flow.make_checkin(ALLOWED)(c)
    assert c.bot.send_message.await_count == 0
    c2 = ctx(await _fresh(closed=True))
    await daily_flow.make_checkin(ALLOWED)(c2)
    assert c2.bot.send_message.await_count == 0


async def _fresh(closed=False):
    client = SheetsClient(FakeSpreadsheet())
    await client.bootstrap()
    if closed:
        await client.commit(appends=[DailyStatus(date=TODAY, status="closed")])
    return client


async def test_a_failing_check_in_is_logged_not_raised(sheets):
    c = ctx(sheets)
    c.bot_data["sheets"] = MagicMock(read_many=AsyncMock(side_effect=RuntimeError("quota")))
    await daily_flow.make_checkin(ALLOWED)(c)
    assert c.bot.send_message.await_count == 0


# ---------- the buttons ----------


async def test_closed_writes_one_closed_row_and_a_second_tap_does_not_duplicate_it(sheets):
    c = ctx(sheets)
    q = await tap(c, f"dy:closed:{TODAY.isoformat()}", 222)
    assert "Marked" in q.edit_message_text.call_args.args[0]
    await tap(c, f"dy:closed:{TODAY.isoformat()}", 111)
    rows = await sheets.read(DailyStatus)
    assert [(r.date, r.status, r.user_id) for r in rows] == [(TODAY, "closed", 111)]


async def test_closed_on_a_day_with_sales_keeps_it_logged_and_writes_nothing(sheets):
    await sheets.commit(appends=[sale(TODAY)])
    c = ctx(sheets)
    q = await tap(c, f"dy:closed:{TODAY.isoformat()}")
    assert "stays logged" in q.edit_message_text.call_args.args[0]
    assert await sheets.read(DailyStatus) == []


async def test_log_sales_explains_how_and_writes_nothing(sheets):
    c = ctx(sheets)
    q = await tap(c, f"dy:log:{TODAY.isoformat()}")
    assert "sold 12 ensaymada @ 45" in q.message.reply_text.call_args.args[0]
    assert await sheets.read(Sale) == [] and await sheets.read(DailyStatus) == []


async def test_same_as_usual_shows_a_card_and_only_confirm_saves_it(sheets):
    await sheets.commit(appends=[sale(LAST_WEEK, qty=10)])
    c = ctx(sheets)
    q = await tap(c, f"dy:usual:{TODAY.isoformat()}")
    call = q.message.reply_text.call_args
    assert "10 × Ensaymada @ ₱45.00" in call.args[0] and "Same as" in call.args[0]
    assert len(await sheets.read(Sale)) == 1  # nothing written yet

    buttons = [b.callback_data for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
    confirm = next(b for b in buttons if b.startswith("ch:ok:"))
    from albie import chat_flow
    update = make_update(111)
    cq = MagicMock(data=confirm, answer=AsyncMock(), edit_message_text=AsyncMock())
    cq.message.reply_text = AsyncMock()
    update.callback_query = cq
    await chat_flow.on_callback(update, c)
    saved = [s for s in await sheets.read(Sale) if s.sale_date == TODAY]
    assert [(s.qty, s.source) for s in saved] == [(D(10), "checkin")]
    moves = [m for m in await sheets.read(StockMovement) if m.reason == "sale"]
    assert moves and moves[0].qty_delta_base == D(-500)  # recipe deduction ran


async def test_same_as_usual_with_nothing_last_week_says_so_and_saves_no_card(sheets):
    c = ctx(sheets)
    q = await tap(c, f"dy:usual:{TODAY.isoformat()}")
    assert "no usual to repeat" in q.message.reply_text.call_args.args[0]
    assert c.bot_data["pending"]._drafts == {}


async def test_a_prompt_for_yesterday_acts_on_yesterday(sheets):
    yesterday = TODAY - timedelta(days=1)
    await sheets.commit(appends=[sale(yesterday - timedelta(days=7), qty=7)])
    c = ctx(sheets)
    q = await tap(c, f"dy:usual:{yesterday.isoformat()}")
    card = q.message.reply_text.call_args.args[0]
    assert yesterday.isoformat() in card and "7 × Ensaymada" in card
    await tap(c, f"dy:closed:{yesterday.isoformat()}")
    assert [r.date for r in await sheets.read(DailyStatus)] == [yesterday]


@pytest.mark.parametrize("data", ["dy:usual:not-a-date", f"dy:closed:{(TODAY + timedelta(days=1)).isoformat()}"])
async def test_bad_or_future_dates_are_refused(sheets, data):
    c = ctx(sheets)
    q = await tap(c, data)
    assert "out of date" in q.message.reply_text.call_args.args[0]
    assert await sheets.read(DailyStatus) == [] and await sheets.read(Sale) == []


# ---------- the briefing job ----------


async def test_briefing_goes_to_both_users(sheets):
    await sheets.commit(appends=[order()])
    c = ctx(sheets)
    await daily_flow.make_briefing(ALLOWED)(c)
    assert sorted(call.args[0] for call in c.bot.send_message.call_args_list) == [111, 222]
    text = c.bot.send_message.call_args.args[1]
    assert "Good morning" in text and "Maria" in text and "Flour" in text


# ---------- scheduling and config ----------


def test_the_app_schedules_both_jobs_in_manila_time(env):
    app = build_application(load_settings(env))
    for name, hour in (("daily_checkin", "20"), ("morning_briefing", "7")):
        job, = app.job_queue.get_jobs_by_name(name)
        fields = {f.name: str(f) for f in job.job.trigger.fields}
        assert (fields["hour"], fields["minute"]) == (hour, "0")
        assert str(job.job.trigger.timezone) == "Asia/Manila"


def test_times_come_from_the_environment_and_bad_ones_are_rejected(env):
    s = load_settings({**env, "CHECKIN_TIME": "21:30", "BRIEFING_TIME": "6:15"})
    assert (s.checkin_time, s.briefing_time) == (time(21, 30), time(6, 15))
    with pytest.raises(ConfigError, match="CHECKIN_TIME"):
        load_settings({**env, "CHECKIN_TIME": "late"})
