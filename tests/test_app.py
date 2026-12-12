from unittest.mock import AsyncMock

import pytest
from telegram.ext import ApplicationHandlerStop, CommandHandler, TypeHandler

from albie.app import (
    COMMANDS,
    build_application,
    make_allowlist_gate,
    not_yet_built,
    on_error,
    ping,
    set_commands,
)
from albie.config import load_settings
from tests.conftest import ALLOWED, make_update


async def test_gate_passes_allowed_user(context):
    gate = make_allowlist_gate(ALLOWED)
    await gate(make_update(111), context)  # no exception


async def test_gate_stops_stranger_silently(context):
    gate = make_allowlist_gate(ALLOWED)
    update = make_update(999)
    with pytest.raises(ApplicationHandlerStop):
        await gate(update, context)
    update.effective_message.reply_text.assert_not_called()


async def test_gate_stops_update_without_user(context):
    gate = make_allowlist_gate(ALLOWED)
    with pytest.raises(ApplicationHandlerStop):
        await gate(make_update(None), context)


async def test_ping_replies_pong(context):
    update = make_update(111)
    await ping(update, context)
    update.effective_message.reply_text.assert_awaited_once_with("pong")


async def test_unbuilt_command_says_so(context):
    update = make_update(111, "/sale")
    await not_yet_built(update, context)
    update.effective_message.reply_text.assert_awaited_once()


async def test_set_commands_registers_menu():
    bot = AsyncMock()
    await set_commands(bot)
    names = [c.command for c in bot.set_my_commands.await_args.args[0]]
    assert names == ["sale", "receipt", "stock", "order", "orders", "summary", "count", "cost", "scale"]


async def test_error_handler_logs_and_replies(context, caplog):
    from telegram import Update

    update = make_update(111)
    update.__class__ = Update  # make isinstance() checks pass on the mock
    context.error = RuntimeError("boom")
    await on_error(update, context)
    update.effective_message.reply_text.assert_awaited_once()
    assert any(r.levelname == "ERROR" and r.exc_info for r in caplog.records)


def test_build_application_wires_gate_first(env):
    app = build_application(load_settings(env))
    gate_group = app.handlers[-1]
    assert len(gate_group) == 1 and isinstance(gate_group[0], TypeHandler)
    commands = set().union(*(h.commands for h in app.handlers[0] if isinstance(h, CommandHandler)))
    assert {"ping", "start", "help"} | {c.command for c in COMMANDS} <= commands
    assert app.error_handlers
