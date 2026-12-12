"""Builds the Telegram Application: allowlist, handlers, command menu, shutdown hooks."""

import asyncio
import logging

from telegram import Bot, BotCommand, Update
from anthropic import AsyncAnthropic
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from albie import chat_flow, count_flow, daily_flow, order_flow, receipt_flow
from albie.chat import History
from albie.clock import TZ
from albie.config import DAYS, Settings
from albie.llm import LLM
from albie.pending import PendingStore
from albie.sheets import SheetsClient

log = logging.getLogger(__name__)

# Updates we ask Telegram for. Everything else is never delivered.
ALLOWED_UPDATES = [Update.MESSAGE, Update.CALLBACK_QUERY]

COMMANDS = [
    BotCommand("sale", "Log a sale"),
    BotCommand("receipt", "Log a purchase receipt"),
    BotCommand("stock", "Check stock levels"),
    BotCommand("order", "Add an order"),
    BotCommand("orders", "Upcoming orders"),
    BotCommand("summary", "Weekly summary"),
    BotCommand("count", "Weekly stock count"),
    BotCommand("cost", "Cost of a recipe"),
    BotCommand("scale", "Ingredients for a batch"),
]

# Commands in the menu that later milestones will implement.
NOT_YET_BUILT = {c.command for c in COMMANDS} - {"receipt", "sale", "stock", "count", "cost", "scale", "order", "orders"}


def make_allowlist_gate(allowed: frozenset[int]):
    async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user is None or user.id not in allowed:
            # Logged at INFO so a new user can find their ID in journalctl.
            log.info(
                "ignored update from non-allowlisted user",
                extra={"user_id": user.id if user else None, "update_id": update.update_id},
            )
            raise ApplicationHandlerStop

    return gate


async def ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("pong")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lines = ["Hi! Here's what I can do:"] + [f"/{c.command} - {c.description}" for c in COMMANDS]
    await update.effective_message.reply_text("\n".join(lines))


async def not_yet_built(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("That isn't built yet. Coming soon.")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    update_id = update.update_id if isinstance(update, Update) else None
    log.error("unhandled error", exc_info=context.error, extra={"update_id": update_id})
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Sorry, something went wrong. Please try again.")
        except Exception:
            log.exception("failed to send error reply")


async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands(COMMANDS)


def make_post_init(settings: Settings):
    async def post_init(app: Application) -> None:
        sheets = await asyncio.to_thread(
            SheetsClient.connect, str(settings.google_sa_json_path), settings.sheet_id
        )
        await sheets.bootstrap()
        app.bot_data["sheets"] = sheets
        app.bot_data["llm"] = LLM(AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value()), sheets)
        await set_commands(app.bot)
        log.info("bot started", extra={"bot_username": app.bot.username})

    return post_init


async def _post_shutdown(app: Application) -> None:
    log.info("bot stopped")


def build_application(settings: Settings) -> Application:
    app = (
        ApplicationBuilder()
        .token(settings.telegram_token.get_secret_value())
        .post_init(make_post_init(settings))
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.bot_data["pending"] = PendingStore()
    app.bot_data["history"] = History()
    # Group -1 runs before every other handler; raising ApplicationHandlerStop drops the update.
    app.add_handler(TypeHandler(Update, make_allowlist_gate(settings.allowed_user_ids)), group=-1)
    app.add_handler(CommandHandler("ping", ping))
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("receipt", receipt_flow.on_receipt_command))
    app.add_handler(CommandHandler("sale", chat_flow.on_sale_command))
    app.add_handler(CommandHandler("stock", chat_flow.on_stock_command))
    app.add_handler(CommandHandler("count", count_flow.on_count_command))
    app.add_handler(CommandHandler("cost", chat_flow.on_cost_command))
    app.add_handler(CommandHandler("scale", chat_flow.on_scale_command))
    app.add_handler(CommandHandler("order", order_flow.on_order_command))
    app.add_handler(CommandHandler("orders", order_flow.on_orders_command))
    app.add_handler(CommandHandler(sorted(NOT_YET_BUILT), not_yet_built))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, receipt_flow.on_photo))
    app.add_handler(CallbackQueryHandler(receipt_flow.on_callback, pattern=r"^rc:"))
    app.add_handler(CallbackQueryHandler(chat_flow.on_callback, pattern=r"^ch:"))
    app.add_handler(CallbackQueryHandler(count_flow.on_callback, pattern=r"^cn:"))
    app.add_handler(CallbackQueryHandler(order_flow.on_callback, pattern=r"^or:"))
    app.add_handler(CallbackQueryHandler(daily_flow.on_callback, pattern=r"^dy:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, chat_flow.on_text))
    app.add_handler(MessageHandler(
        ~filters.TEXT & ~filters.COMMAND & ~filters.PHOTO & ~filters.Document.IMAGE & ~filters.StatusUpdate.ALL,
        chat_flow.on_unsupported,
    ))
    app.add_error_handler(on_error)
    app.job_queue.run_daily(
        count_flow.make_scheduled_prompt(settings.allowed_user_ids),
        time=settings.count_time.replace(tzinfo=TZ),
        days=(DAYS.index(settings.count_day),),
        name="weekly_count",
    )
    app.job_queue.run_repeating(
        order_flow.make_poll(settings.allowed_user_ids),
        interval=settings.orders_poll_minutes * 60,
        first=30,
        name="orders_poll",
    )
    app.job_queue.run_daily(
        daily_flow.make_checkin(settings.allowed_user_ids),
        time=settings.checkin_time.replace(tzinfo=TZ),
        name="daily_checkin",
    )
    app.job_queue.run_daily(
        daily_flow.make_briefing(settings.allowed_user_ids),
        time=settings.briefing_time.replace(tzinfo=TZ),
        name="morning_briefing",
    )
    return app
