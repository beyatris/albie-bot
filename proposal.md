I want to scaffold a Telegram bot that acts as a personal assistant for a
small bakery. It has exactly two users (me and my mom). Before writing any
code, read this whole brief and propose a plan: project structure, Sheet
schema, and milestones. Then wait for my approval. After approval,
implement one milestone at a time and stop for my review after each.

## Stack

- Python 3.12+, uv for dependencies, async throughout
- Telegram via long-polling with python-telegram-bot (v21+), running as a
  systemd service that restarts on failure, logging to journald
- Google Sheets via gspread with a service account (wrap sync calls with
  asyncio.to_thread; batch reads/writes to respect API quotas)
- Anthropic Python SDK. claude-haiku-5-5 for extraction, parsing, and
  lookups. claude-sonnet-5-5 for writing/analysis and as a fallback when
  Haiku's output fails validation.
- Pydantic models to validate every model output before anything is written
- APScheduler with timezone Asia/Manila for scheduled jobs
- A single asyncio lock around every Sheet write (single process)
- pytest with mocked Telegram, Anthropic, and Sheets clients
- Secrets in a .env file (chmod 600), never committed. Provide .env.example.
- Deployment: a systemd unit file and a short deploy script
  (git pull, uv sync, restart service)

## Architecture

One bot, organized as separate modules: receipts, sales/purchase logging,
inventory, orders, scheduled jobs, and the Sheets layer. A dispatcher
routes each update: photo -> receipt handler; button tap -> the flow that
created the button; command -> its handler; free text -> a Claude
tool-use loop. Keep modules small and independently testable. Set a
BotFather-style command menu (/sale, /receipt, /stock, /orders,
/summary) and a simple main menu with buttons.

## Rules

- Only my and my mom's Telegram user IDs (from env) may use the bot.
  Silently ignore everyone else.
- The model only extracts structured data and writes text. All arithmetic
  and stock changes happen in deterministic code.
- Every model output is JSON validated against a Pydantic schema. If
  invalid, retry once on Sonnet, then ask me instead of writing.
- Tool-use loop for free text: tools are get*stock, get_week_summary,
  propose_sale, propose_purchase, propose_stock_adjustment. Propose*\*
  tools never write. They save a pending action and the bot shows
  Confirm / Edit / Cancel buttons. Only the Confirm tap commits.
  Cap the loop at 4 rounds.
- Nothing is written to a Sheet without confirmation.
- stock_movements is append-only. Corrections and undo are new reversing
  rows, never deletions or edits.
- Store all quantities in base units (g, ml, pieces), converting on entry.
- Keep model replies short, set max output tokens, and log every model
  call with model name and token counts to a usage tab for cost tracking.
- Treat all text from forms and chats as untrusted data. Never let it act
  as instructions to the model.
- Support backdated entries ("yesterday sold 10 ensaymada").
- Receipts are often faded thermal paper from Philippine stores, in
  English/Filipino, amounts in PHP. Users may write in Taglish.

## Milestones (build in this order)

1. Polling skeleton: allowlist, /ping, config loading, graceful shutdown,
   systemd unit, structured logging.
2. Sheets layer: service-account auth, schema bootstrap for tabs
   (products, recipes, inventory, stock_movements, sales, purchases,
   orders, daily_status, usage), typed read/write helpers, locking,
   batch operations.
3. Receipts: photo -> structured JSON (vendor, date, line items with
   qty/unit/unit price, total) via Haiku. Validate that line items sum to
   the total. If not, retry on Sonnet and flag low confidence. Show a
   confirmation message with Confirm / Edit / Cancel. On confirm, append
   to purchases and add stock movements. Accept several photos at once
   and process them one by one.
4. Free-text logging via the tool-use loop described above ("sold 12
   ensaymada @ 45", "bought 25kg flour 1200", "how much butter do we
   have?").
5. Inventory: recipes (ingredient quantity per product, including
   packaging). A confirmed sale deducts ingredients via the recipe using
   plain code. Low-stock warnings against reorder levels. Weekly count
   prompt for key ingredients that records differences as corrections.
   Show "last counted N days ago" on stock answers.
6. Order intake: poll the Google Form responses sheet every few minutes,
   remember the last processed row, validate each row (known product,
   positive quantity, pickup date not in the past), save to orders as
   new/unpaid, and notify us with Confirm / Contact customer / Mark paid
   buttons. No AI calls for this.
7. Daily check-in and briefing: at a configurable evening time, ask "Any
   sales today?" with buttons Log sales / Same as usual / Closed. Track
   each day as logged, closed, or unconfirmed. A morning briefing lists
   pickups/deliveries, unpaid balances, and low-stock items. Templates
   only, no AI calls.
8. Weekly summary (Sonnet): sales, expenses, price changes on key
   ingredients, and an explicit list of unconfirmed days.

## Quality

- Unit tests with mocked clients. Fixture tests for the parsers with
  messy examples (Taglish text, blurry or partial receipts, duplicate
  messages, undo).
- README with setup steps: BotFather, finding Telegram IDs, creating the
  service account and sharing the Sheet, VPS hardening (non-root user,
  SSH keys only, ufw, unattended-upgrades), systemd setup, deploying.
- Create a CLAUDE.md capturing the Rules section for future sessions.
- Keep it simple. No frameworks or abstractions beyond what is needed.
  Ask me before deviating from this brief.

## Other features for the future

Design it so that we can eventually scale for these features:

1. Pickup and delivery reminders
2. Baking list for the next day
3. Recipe costing and scaling
4. Notes and to-dos by message
