# Decisions so far

Design decisions made while building, beyond the brief in `proposal.md`. Add new ones at the end.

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
- Model calls go through `albie/llm.py`: structured outputs (`output_config.format` json_schema from the Pydantic model; forced tool_choice is rejected by the newer models), validated, Haiku then one Sonnet retry, every call logged to `usage`. Callers can pass a `check` (receipts: lines must sum to total within ₱0.05); a failed check also goes to Sonnet and, if still wrong, the draft is flagged low confidence.
- Receipts (`receipts.py` pure logic, `receipt_flow.py` Telegram): lines matched to inventory by name/alias; exact matches apply silently, closest guesses are marked ≈ with a per-line veto button (veto = expense only). Unconvertible units = expense only with a note. Discount lines are negative purchases with no stock effect. A same vendor+date+total receipt shows a duplicate warning but isn't blocked. Missing or future dates become today, with a note on the card.
- Drafts live in `pending.py`; either allowed user can tap Confirm. Edit state is per user; a new Edit reply replaces the card and kills the old one.
- Receipt photos are not copied anywhere: `purchases.photo` holds Telegram's file reference (`photo:<id>` / `doc:<id>`), only for confirmed receipts. `/receipt <receipt id>` sends it back. Telegram may eventually drop old files; if that matters, copy to Drive/disk at confirm time.
- Egg yolks/whites: no separate stock. Recipes deduct fractions of an egg (about 0.35 per yolk, 0.65 per white, medium egg, user may tune) from the one `eggs` item, so the total over time is right even when the excess is stored. Stored halves count as eggs at stock count (about 3 yolks or 1.5 whites per egg). Add tracked yolk/white items only if drift becomes real.
- Dropping lines in an Edit: if the edit removed lines and the model left the total unchanged, code sets the total to the sum of the kept lines (`retotal_if_dropped`). A total the user states explicitly is kept as given.
- Liquids used in grams: the item's `base_unit` is `g` and the optional last inventory column `density_g_per_ml` lets receipts printed in mL/L convert (`receipts._in_item_unit`, also g to ml for ml items). No density means a mismatched-dimension line is expense only. Recipes and stock stay in each item's base unit.
- Free text (M4): `chat.py` runs the tool loop (Haiku, then the whole run once more on Sonnet if it fails; max 4 rounds), `entries.py` holds the deterministic sale/adjustment drafts, `chat_flow.py` is the Telegram side (`ch:` buttons). The final answer is JSON `{"reply": ...}` validated by Pydantic like every other output. Tool inputs are validated too; an invalid or unresolvable input goes back to the model as a tool error so it can fix it or ask the user. Drafts from a failed run are dropped, never shown.
- `propose_purchase` builds a `ReceiptExtraction` and reuses the receipt card, matching, unit conversion, Edit and `rc:` buttons. A typed purchase is therefore a receipt with no photo (R- id, total = sum of the lines).
- Edit on a sale or adjustment card: the model gets the card text plus the correction and proposes a replacement draft; the old card dies once a new draft exists.
- `propose_stock_adjustment` has modes add / remove / count. Count mode computes the difference to the recorded stock in code, writes a `count_correction` movement and sets `inventory.last_counted_at`. Other reasons: `adjustment`, `experiment`.
- Sales need a known active product (not a prep). Price = what the user said, else `products.default_price`, else the model must ask. Unknown names list the known products back to the model. Future dates are refused. A sale identical to one logged in the last 10 minutes gets a warning on the card (not blocked).
- M4 sales write only the `sales` row. Ingredient deduction through recipes arrives with M5.
- `/stock [item]` answers straight from the Sheet with no model call. `/sale` only shows examples. `get_week_summary` returns plain totals; the written summary is M8.
- Chat memory: `chat.History` keeps each user's last 6 messages (text only: what they typed and what Albie replied) for 10 minutes, in memory, so an answer to a follow-up question makes sense. Per user, never shared; a restart or 10 quiet minutes clears it. Failed runs are not remembered. Tool calls and results are not replayed, so drafts are not in it; Edit still sends the card text.
- Matching on typed sales/adjustments is strict: exact name/alias, or a typo-level guess only when the digits agree ("10pcs" is never read as "35pcs") and no other product is within 0.05. Anything else goes back to the model as "closest is X, ask the user". Receipts keep their veto buttons.
- Warnings on sale/adjustment cards (never block): same sale in the last 10 min, dated over 30 days back, a line over 5x the biggest earlier sale of that product, and stock that would go below zero.
- A count means "stock is now X": at Confirm the difference is recomputed against current records, and the confirmation says so if it changed.
- Chat memory is cleared when a card is confirmed or cancelled. When a user taps Edit and the model asks a question instead, the draft text stays in memory for the answer.
- Voice notes, stickers and non-image files get a short "text and photos only" reply. Edited messages are still not delivered (ALLOWED_UPDATES). Not done on purpose: partial sale cards when one line fails (a half-right card is too easy to confirm), and undo (not in the brief's tool list).
- Sale deduction (M5, `inventory.py`): a confirmed sale appends its `sales` rows and one `sale` movement per ingredient per row (ref_type `sale`, ref_id = sale_id, effective_date = sale date) in the same atomic commit. Recipes are read fresh at Confirm. Preps expand recursively down to raw items (depth cap 5, cycle check). Any problem in a product's recipe (loop, too deep, unknown item_id) means that product deducts nothing and the confirmation says why; the sale is still saved.
- A product with no recipe lines saves the sale with a warning on the card ("ingredients won't be deducted"). Amounts are rounded to 0.001 base units. Stock may go below zero; it is reported, never blocked.
- Low-stock warnings: after a confirmed sale, only the items that sale touched and that are now at or below `reorder_level` are listed. `/stock` already marks every low item.
- Stock answers say "counted N days ago", "counted today" or "never counted" (`entries.counted_ago`); the model gets the same text.
- Weekly count (`count_flow.py`, no model calls): scheduled prompt (`COUNT_DAY` default sun, `COUNT_TIME` default 18:00, Manila) to every allowed user, or `/count`. Items are `inventory.is_key` rows. One blind question per item, answers parsed by regex and converted with `receipts.to_base` (a blank unit on a g/ml item is refused, `0` is fine). Skip and Stop buttons; one Confirm/Cancel card at the end. Sessions are per user, in memory, 30 minutes idle expiry; while one is active that user's text is read as an answer, not chat. At Confirm each count is recomputed against current records (`refresh_count`) and written as `count_correction` movements; items that match still get `last_counted_at`, skipped ones don't.
- Scheduling uses PTB's JobQueue (`python-telegram-bot[job-queue]`, which brings in APScheduler). M7 reuses it. `/count` is added to the command menu after the brief's five.
- Still open: pydantic-settings, Google Form layout (M6), "Same as usual" meaning (M7).
- Order change: recipe costing and scaling (`costing.py`) were built before M6 and M7, which are postponed. Order is now costing/scaling, M6, M7, M8.
- Costing uses the latest purchase price per base unit of each item (`line_total / qty_base`, newest `purchase_date`, then `created_at`). Reversal rows, the purchases they cancel and expense-only lines are ignored. Latest, not an average, because costing asks what it costs to replace stock today. An item with no purchase yet and no usable `pack_price` is listed as "no price yet", left out of the total, and hides the margin. Ingredients and packaging only; labour, gas and electricity are excluded, and every cost reply says so.
- `/cost <product> [qty]` and `/scale <product> <qty>` answer from the Sheet with no model call, using `inventory.expand` so preps, loops and depth limits behave exactly as in sale deduction. A trailing number is the quantity, so a product whose name ends in a bare number needs a quantity too. Scale means "N sold units of a product" and compares against recorded stock; it writes nothing.
- Two read-only chat tools, `get_recipe_cost` and `scale_recipe`, extend the brief's tool list so free text works. They return the same rendered report as the commands and never create a draft.
- `inventory.pack_price` (last inventory column, optional, PHP per `pack_size_base`) is the costing fallback for an item with no purchase price: price per base unit = pack_price / pack_size_base. A purchase always wins. It counts only when both numbers are above zero. Lines using it are marked "(set price)". Only costing reads it; receipts and stock never do. (It replaced a per-base-unit `price_per_base` column before release; a user column of that name is just ignored.)
- Read-only report tools (`get_recipe_cost`, `scale_recipe`): the rendered report is collected in `ToolBox.reports` and sent to the user as its own message, exactly as written. The model's JSON `reply` can't keep line breaks and is capped at 800 characters, so it only adds at most one short line (or nothing). The report is also what goes into chat memory for follow-up questions. Reports from a failed run are dropped with its drafts.
