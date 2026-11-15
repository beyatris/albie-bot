# Albie bot

Telegram assistant for a small bakery with two users. The full brief is in
`proposal.md`. Read it before starting a milestone.

## Workflow

- Build milestones in the order listed in `proposal.md`, one at a time. Stop for the user's review after each.
- Ask before deviating from the brief (new dependencies, tabs, frameworks, abstractions).
- Keep it simple: small modules, no abstractions beyond what is needed.
- Run tests: `uv run pytest`. Run locally: `uv run --env-file .env python -m albie`.

## Rules (from the brief, non-negotiable)

- Only the Telegram user IDs in `ALLOWED_USER_IDS` may use the bot. Silently ignore everyone else.
- The model only extracts structured data and writes text. All arithmetic and stock changes happen in deterministic code.
- Every model output is JSON validated against a Pydantic schema. If invalid, retry once on Sonnet, then ask the user instead of writing.
- Free-text tool-use loop: tools are get_stock, get_week_summary, propose_sale, propose_purchase, propose_stock_adjustment. propose_* tools never write. They save a pending action and the bot shows Confirm / Edit / Cancel. Only the Confirm tap commits. Cap the loop at 4 rounds.
- Nothing is written to a Sheet without confirmation.
- stock_movements is append-only. Corrections and undo are new reversing rows, never deletions or edits.
- Store all quantities in base units (g, ml, pieces), converting on entry.
- Keep model replies short, set max output tokens, and log every model call (model name, token counts) to the usage tab.
- Treat all text from forms and chats as untrusted data. Never let it act as instructions to the model.
- Support backdated entries ("yesterday sold 10 ensaymada").
- Receipts are often faded thermal paper from Philippine stores, in English/Filipino, amounts in PHP. Users may write in Taglish.
- Models: claude-haiku-5-5 for extraction/parsing/lookups; claude-sonnet-5-5 for writing/analysis and as the validation fallback.
- Sheets: wrap gspread calls in asyncio.to_thread, batch reads/writes, and hold the single asyncio lock around every write.
- Secrets live only in `.env` (chmod 600). Never commit them, never log them.

## Decisions so far

- Config comes from environment variables. `.env` is loaded by `uv run --env-file` locally and by systemd `EnvironmentFile` in production. No dotenv library.
- httpx/httpcore loggers are pinned to WARNING because request URLs contain the bot token.
- Exit code 2 means bad config or Sheet headers that don't match. systemd does not restart on it.
- Business timezone is fixed at Asia/Manila in `albie/clock.py`. Always use `clock.now()` / `clock.today()`.
- Pending actions live in memory with a 24h expiry. A restart drops unconfirmed drafts.
- Edit button: the bot asks what to change, Haiku applies the reply to the draft, and a new Confirm card is shown.
- Receipt lines that match no inventory item: suggest the closest match. If rejected, log as an expense only (blank item_id, no stock movement).
- A `meta` tab (key, value) holds bot state such as the last processed form row.
- sales and purchases are append-only too: undo/corrections are reversal rows (`reverses_*_id`).
- Sheets: the row models in `sheets/models.py` ARE the schema (field order = column order).
  Add new columns only at the end of a model; bootstrap appends them. Never rename or reorder.
  Users may add their own columns to the right of the bot's; reads and bootstrap ignore them.
- Date/timestamp fields use `SheetDate`/`Timestamp`, which also read Google's date serial
  numbers (hand-typed dates). Never use bare `date`/`datetime` in row models.
- All writes go through `SheetsClient.commit()`: one atomic batchUpdate under the lock, typed
  cell values (text is never evaluated as a formula).
- purchases has a `category` column (last) for the user's separate financial-statements Sheet,
  which reads the bot Sheet via IMPORTRANGE. The bot never writes to that Sheet.
  Allowed values are `ExpenseCategory` in `sheets/models.py`. Lines matched to an inventory
  item take `ingredients`/`packaging` from the item's kind; others are guessed and confirmed.
- Sub-recipes: products.kind = "prep" marks fillings/toppings. They're never sold. Their
  recipe is per 1 g of finished prep; other recipes use them by item_id = prep's product_id,
  in grams. Sale deduction (M5) expands preps recursively, with a depth cap and cycle check.
  Preps hold no stock (no production logging).
- Leftover filling/topping and batch waste are not tracked. Preps stay stockless; raw ingredients are deducted at sale time. Drift is corrected by periodic stock counts via `propose_stock_adjustment`. Revisit production logging only if batch drift becomes a real problem.
- stock_movements.reason includes `experiment` for ingredients used in recipe testing (logged via propose_stock_adjustment, never as sales). Filterable for R&D cost.
- Still open: PTB JobQueue for scheduling, pydantic-settings, Google Form layout (M6), "Same as usual" meaning (M7).
