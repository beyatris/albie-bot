# Albie: user guide

Albie is our bakery's Telegram assistant. Talk to it like a person, in English, Filipino or Taglish. It writes things down in our Google Sheet, but **only after you tap Confirm**.

## The golden rule

Whenever Albie wants to record something, it shows a card with three buttons:

- ✅ **Confirm**: save it.
- ✏️ **Edit**: tell Albie what to change ("10 lang pala", "total is 1450"). You get a new card.
- ✖️ **Cancel**: throw it away. Nothing is saved.

Read the card before you tap Confirm. Albie can misread a photo or a message. Either of us can tap Confirm on a card the other one started.

Cards that are not confirmed disappear after 24 hours, or if the bot restarts. Just send the message again.

## Commands

| Command | What it does |
| --- | --- |
| `/sale` | Shows examples of what to type |
| `/receipt` | How to send a receipt. `/receipt R-1a2b3c4d` shows a saved receipt and its photo |
| `/stock` | Everything in stock. `/stock butter` for one item |
| `/count` | Start the weekly stock count now |
| `/cost ensaymada 50` | What 50 ensaymada cost to make. Quantity is optional (default 1) |
| `/scale ensaymada 100` | Ingredients needed for 100, and what you're short of |
| `/ping` | Replies "pong" if the bot is alive |
| `/order Maria \| ensaymada 12 \| fri \| 0917` | Add an order (contact and delivery address are optional). Shows a card; tap Confirm to save |
| `/orders` | Upcoming orders. You can also type an order row in the orders tab (leave `order_id` blank) |
| `/summary` | Not built yet |

You don't need commands for most things. Just type.

## Logging a sale

Type what you sold:

- `sold 12 ensaymada @ 45`
- `nakabenta ako ng 20 pandesal`
- `yesterday sold 10 ensaymada`

Several items can go in one message, one per line:

```
sold:
12 ensaymada @ 45
10 pandesal @ 5
```

- If you don't give a price, Albie uses the product's usual price from the Sheet. If there isn't one, it asks.
- Say a date ("yesterday", "last Friday") to record a sale for a past day. Future dates are refused.
- Products sold in different box sizes are separate products. "15 10pc crinkles" means 15 of the 10-piece product.
- If a name is close to a product but not the same, Albie asks which one you mean instead of guessing.
- A ⚠️ on the card means check it: a date over 30 days back, or a quantity far bigger than you've ever sold at once. Typo? Cancel and resend.
- If you send the same sale twice within 10 minutes, the second card shows a warning. It is not blocked, so cancel it if it's a repeat.

## Logging a purchase

Type it: `bought 25kg flour 1200`. Albie shows the same kind of card it uses for receipts. When you confirm, the expense is saved and the ingredient's stock goes up.

## Receipts (photos)

1. Send a photo of the receipt. You can send several at once. Albie reads them one by one.
2. Check the card: vendor, date, each line, and the total.
3. Confirm, Edit or Cancel.

Good to know:

- Faded thermal paper is fine, but a flat, well-lit photo works best. Photos must be under 5 MB.
- Each line shows what it does to stock, for example `→ Bread flour: +25000 g`. A line with `expense only` is saved as a cost but doesn't change stock.
- A line marked **≈** is Albie's best guess at which ingredient it is. If it's wrong, tap the "Line N isn't ..." button under the card and that line becomes expense only.
- A ⚠️ warning means the lines don't add up to the total, or Albie wasn't sure about the reading. Check it, or tap Edit.
- A missing or future date is replaced by today, and the card says so.
- A receipt with the same store, date and total as one already saved gets a duplicate warning.
- To fix a card, tap Edit and write the change: `total is 1450`, `line 2 is bread flour`, `date is Nov 12`, `vendor is Puregold`, `drop line 3`.
- Later, `/receipt R-1a2b3c4d` (the ID is on the saved message) brings back the receipt and its photo.

## Checking stock

- Type `how much butter do we have?` or use `/stock butter`.
- `/stock` alone lists everything. Items at or below their reorder level are marked ⚠️.
- Stock is purchases added up, minus what's been adjusted. It goes up when you confirm a purchase or receipt. Confirming a sale takes the ingredients out through the product's recipe. Each line also says when the item was last counted.

## Fixing stock

Tell Albie what happened, and it shows a card:

- **Counting:** `we have 3kg butter left`, `butter 1.2kg na lang`. Albie compares your count with its records and shows the difference. Confirming records the correction.
- **Using or wasting something:** `wasted 200g butter`.
- **Recipe testing:** `used 500g flour for ube testing`. This is saved with the reason "experiment", so test batches can be kept apart from normal costs.
- **Adding stock:** `add 2kg sugar` (use a purchase if you bought it, so the cost is recorded).

## Weekly count

Every Sunday at 6 pm, Albie asks both of you to count the key ingredients (the ones ticked `is_key` in the inventory tab). You can also send `/count` any time.

- Tap **Start**. Albie asks about one item at a time and does not show what it thinks you have.
- Type the amount with a unit: `12kg`, `800g`, `1.5L`. For items counted in pieces, just the number: `24`. `0` means none left.
- **Skip** leaves an item out. **Stop** ends early and shows what you counted so far.
- At the end you get one card with the differences. **Confirm** records them as corrections. Nothing is saved before that.
- If you don't answer for 30 minutes, the count ends. Start again with `/count`.

## Sales and ingredients

- When you confirm a sale, ingredients come out of stock using the product's recipe. A backdated sale takes them out on that date.
- If a product has no recipe, the card warns you and the sale is saved without taking anything out of stock.
- After a sale, Albie lists any ingredient it used that is now at or below its reorder level.
- Fillings and toppings count too: a sale uses the ingredients in their recipes.

## Recipe cost and batch sizes

- `/cost ensaymada` gives the ingredient and packaging cost of one piece, each ingredient's share, and the margin against the selling price. `/cost ensaymada 50` is for 50 pieces. Or just ask: `magkano cost ng 50 ensaymada?`
- `/scale ensaymada 100` (or `what do we need to bake 100 ensaymada?`) lists everything a batch of 100 uses and marks what your recorded stock doesn't cover. For fillings and doughs that have a `batch_yield`, it also says how many batches that is (for example "Choco crinkle dough: 4 kg = 3.2 batches of 1.25 kg") and what one batch holds, one ingredient per line, rounded to the nearest gram, ml or piece (anything under 1 shows as "<1"). `/cost` adds what one batch costs.
- Prices come from the most recent purchase of each ingredient, so a price rise shows up as soon as you log the receipt. An ingredient you haven't bought through Albie yet uses the `pack_price` you typed in the inventory tab (per `pack_size_base`) (marked "set price"). With neither, it's listed as "no price yet" and the cost is understated.
- Costs cover ingredients and packaging only, not labour, gas or electricity.
- Nothing is saved. These only read the Sheet.

## Evening check-in and morning briefing

- Every evening (8pm unless changed) Albie asks "Any sales today?" with three buttons:
  - **Log sales**: Albie tells you how to type them.
  - **Same as usual**: Albie shows a card with what you sold on the same weekday last week, at the same prices. Check it, then Confirm, Edit ("8 lang ensaymada") or Cancel as usual. Nothing is saved before Confirm.
  - **Closed**: marks the day as closed (no baking or selling). This saves straight away.
- If sales for the day are already logged, or it's already closed, Albie doesn't ask.
- Every morning (7am unless changed) Albie sends a briefing: pickups and deliveries today, unpaid balances (with the total owed), and items at or below their reorder level.
- A day with no sales and no Closed tap counts as unconfirmed. The weekly summary will list those days.

## Asking about the week

`how was the week?` gives sales and expense totals for the last 7 days. You can ask for a different range, such as `how were the last 14 days?`.

## Things Albie can't do yet

- Undo a saved entry. If something wrong was saved, tell the person who looks after the Sheet.
- Order intake from the Google Form (for now, type orders with `/order` or in the orders tab) and the written weekly summary.

## Tips

- Short, simple messages work best. One idea per line.
- If Albie asks a question, just answer it in plain words. It remembers your last few messages, but only for about 10 minutes, and only your own chat with it.
- If it says it couldn't work something out, nothing was saved. Say it again more simply.
- Nothing is ever saved without Confirm, so you can't break anything by trying.
