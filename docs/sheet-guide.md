# Filling in the Sheet

You fill in three tabs by hand: **products**, **inventory** and **recipes**. The bot
writes every other tab. Start the bot once first so it creates the tabs and header rows,
then fill them in this order: products → inventory → recipes.

## General rules

- Row 1 is the header. Don't rename, reorder or delete header columns, and don't rename tabs.
- One thing per row. Leave a cell blank if it doesn't apply.
- IDs are short codes you make up, like `ensaymada` or `flour-ap`. Use lowercase, no spaces,
  and never reuse or change an ID once the bot has logged anything with it (old sales and
  stock rows point at it). To retire something, mark it inactive instead of deleting it.
- Numbers are plain numbers: `25000`, not `25 kg` or `25,000g`. Prices are in pesos with no
  `₱` sign: `45` or `45.50`.
- Yes/no columns accept a checkbox, or `TRUE` / `FALSE`.
- You can add your own columns to the **right** of the bot's columns, e.g. a "supplier"
  column. The bot ignores them.
- If a row has a mistake (a unit of `kg`, a word in a number column), the bot skips that row
  and logs the tab, row number and column so you can fix it. The rest of the tab still works.

## products

What you sell. One row per product.

| column | what to put | example |
|---|---|---|
| product_id | short code | `ensaymada` |
| name | the name you use | `Ensaymada` |
| aliases | other names people type, comma-separated | `ensay, ensaymada classic` |
| default_price | usual selling price per piece, in PHP | `45` |
| active | tick it while you still sell it | ☑ |
| kind | `product` (or blank) for things you sell, `prep` for fillings and toppings | `product` |
| batch_yield | preps only: grams of finished prep one batch makes. Lets `/scale` and `/cost` talk in batches | `1250` |

Fillings, toppings and doughs you make to use in other recipes go here too, with kind `prep`
and no price. Put the weight of one finished batch in `batch_yield` (weigh it once). Then
`/scale 100 crinkles` says "Choco crinkle dough: 4 kg = 3.2 batches of 1.25 kg" and lists what
one batch holds, and `/cost` shows what one batch costs. Leave it blank and the bot shows grams only. The bot never logs them as sales. See "Fillings and toppings" below.

Aliases help the bot understand Taglish and short names ("10 ensay kahapon"). Add spellings as
you notice them.

## inventory

Ingredients and packaging. One row per thing you buy and use up.

| column | what to put | example |
|---|---|---|
| item_id | short code | `flour-bread` |
| name | the name you use | `Bread flour` |
| aliases | names on receipts and in chat, comma-separated | `first class flour, harina` |
| base_unit | `g`, `ml` or `pcs` only | `g` |
| kind | `ingredient` or `packaging` | `ingredient` |
| pack_size_base | how much one pack/sack/box holds, in the base unit | `25000` (a 25 kg sack) |
| reorder_level | warn when stock falls to this or below, in the base unit. Albie mentions it after a sale that uses the item | `10000` |
| is_key | tick for items in the weekly count (`/count`) | ☑ |
| last_counted_at | leave blank; the bot fills it in | |
| density_g_per_ml | grams per millilitre, only for liquids kept in `g` (see below) | `1.03` |
| pack_price | what one pack (the `pack_size_base` above) costs in pesos. `/cost` uses it only until you've logged a purchase of the item | `1200` |

**Base units.** Everything is stored in grams, millilitres or pieces so the arithmetic is
exact. Pick the unit you'd weigh or count it in:

- solids (flour, sugar, butter, cheese): `g` — 1 kg = 1000 g
- liquids (milk, oil, evaporated milk): if your recipes give them in grams, use `g` and fill
  `density_g_per_ml` (below). Use `ml` only if your recipes for that item are in ml.
- things you count (eggs, boxes, paper bags, labels): `pcs`

**Liquids kept in grams.** Receipts print litres and millilitres, recipes use grams. With
`base_unit` `g` and a density filled in, the bot converts a receipt line like "1 L" to grams
(1 L of oil at 0.92 = 920 g). Without a density, a litre line is saved as an expense only, with
no stock change. Weigh a measured cup to check a density if you're unsure; roughly: water 1.0,
milk 1.03, oil 0.92, honey 1.4. Put `pack_size_base` and `reorder_level` in grams too (a 1 L
bottle of oil is `920`).

Butter bought in 225 g bars is still `g`; put `225` in pack_size_base. A tray of 30 eggs is
`pcs` with pack_size_base `30`.

**Different pack sizes.** Keep one item per ingredient, even if you buy it in more than one
pack size. A recipe row can point at only one item_id, so splitting an ingredient into
`oil-1l` and `oil-4l` would leave sales deducting from just one of them.

- Set `pack_size_base` to your usual pack (a 1 L bottle of oil is `920`). It's used only when a
  receipt line has no size on it.
- If the receipt prints the size ("4L", "500ml"), the bot uses that and ignores `pack_size_base`.
- If an odd pack has no size printed, tap Edit on the card and say something like "line 2 is
  4 L each", then check the quantity on the new card.
- Recipes never mention packs: `qty_base_per_unit` is always in the item's base unit.

**Aliases matter for receipts.** Receipts say things like "FC FLR 25KG" or "BUTTER UNSALTED".
Add the wording your suppliers print so the bot can match lines to the right item. If it
can't match a line it suggests the closest item and asks you.

## recipes

How much of each inventory item goes into **one** piece of each product, packaging included.
One row per product–item pair, so a product with six ingredients has six rows.

| column | what to put | example |
|---|---|---|
| product_id | a product_id from **products** | `ensaymada` |
| item_id | an item_id from **inventory** | `flour-bread` |
| qty_base_per_unit | amount per **one** piece, in that item's base unit | `40` |
| note | anything you want to remember | `includes dusting` |

To get per-piece amounts, divide your batch recipe by the yield. A batch that uses 1000 g
flour and makes 24 ensaymada is `1000 ÷ 24 = 41.67` g per piece. Decimals are fine.

Example for one ensaymada:

| product_id | item_id | qty_base_per_unit | note |
|---|---|---|---|
| ensaymada | flour-bread | 41.67 | |
| ensaymada | butter | 15 | |
| ensaymada | sugar | 10 | |
| ensaymada | egg | 0.25 | 6 eggs per 24 |
| ensaymada | cheese-quezo | 8 | topping |
| ensaymada | box-single | 1 | packaging |

When a sale is confirmed, the bot multiplies these amounts by the quantity sold and deducts
them from stock. A product with no recipe rows still logs sales but doesn't move stock.

### Fillings and toppings

Write a filling's recipe once, then use it in each bread like an ingredient.

1. Add the filling to **products** with kind `prep`, e.g. `filling-ube`.
2. In **recipes**, give its ingredients for **1 gram of finished filling**. Divide each
   ingredient by the weight of the cooked batch, not the raw ingredients, so the water lost
   in cooking is counted. The `batch_qty` / `batch_yield` columns below make this easy. Type the
   yield once, in `batch_yield` on the products tab, and point your recipes formula at it, for
   example `=IF(A2="","",E2/XLOOKUP(A2, products!A:A, products!G:G))`, instead of typing it on
   every row.
3. In each bread's recipe, add a line with the filling's id and the grams per piece.

| product_id | item_id | qty_base_per_unit | note |
|---|---|---|---|
| filling-ube | ube-purple-yam | 0.55 | 1100 g yam → 2000 g halaya |
| filling-ube | condensed-milk | 0.20 | |
| filling-ube | butter | 0.05 | |
| ube-pandesal | flour-bread | 35 | |
| ube-pandesal | filling-ube | 25 | 25 g filling per piece |

When ube pandesal is sold, the bot works out the filling's ingredients and deducts those.
If the filling recipe changes, edit only the filling rows. A prep can use another prep
(a cream inside a topping), but not itself.

Stock is deducted when the bread is sold, not when you cook the filling, so the bot doesn't
track how much filling you have in the chiller.

If the loop or an item id is wrong, the sale is still saved but nothing is deducted for it, and
the confirmation says why. A prep can be nested up to 5 levels deep.

### Same product in different pack sizes (dough as a prep)

Each pack size is its own product (`crinkles-1pc`, `crinkles-10pcs`), and each needs its own
recipe rows, because a recipe row means "per one sold unit of this product". To avoid copying
the same ingredients into every size, make the dough a prep and use it in each size:

1. Add the dough to **products** with kind `prep`, e.g. `crinkle-dough`, no price.
2. In **recipes**, give its ingredients for **1 gram of finished dough**: weigh the whole
   batch, then divide each ingredient by that weight. A 1000 g batch with 500 g flour, 100 g
   cocoa, 300 g sugar and 4 eggs:

   | product_id | item_id | qty_base_per_unit |
   |---|---|---|
   | crinkle-dough | flour-ap | 0.5 |
   | crinkle-dough | cocoa | 0.1 |
   | crinkle-dough | sugar | 0.3 |
   | crinkle-dough | eggs | 0.004 |

3. In each sellable size, add a line with the dough's id and the grams of dough in one sold
   unit (40 g per crinkle). Packaging goes on the product's own rows.

   | product_id | item_id | qty_base_per_unit |
   |---|---|---|
   | crinkles-1pc | crinkle-dough | 40 |
   | crinkles-10pcs | crinkle-dough | 400 |
   | crinkles-10pcs | tub-10pc | 1 |

Selling `15 10pc crinkles` then takes 15 × 400 g = 6000 g of dough, which becomes 3000 g flour,
600 g cocoa, 1800 g sugar and 24 eggs. If the dough recipe changes, edit only the dough rows.
Copying the ingredient rows into each size (× the pieces in the pack) also works, and is simpler
if the recipe rarely changes.

### Keeping a lot of recipes tidy

Every recipe goes in this one tab. The bot ignores any other tab, so don't split recipes
across tabs. Even 30 products with 8 ingredients each is only about 240 rows.

- **Group by product.** Row order doesn't matter, so keep each product's rows together.
  Blank rows are skipped, so leave an empty row between products if it helps.
- **No heading rows.** A row with just "ENSAYMADA" in it isn't valid. The bot skips it and
  logs a warning every time it reads the tab. Use blank rows instead, or put labels in a
  column of your own to the right.
- **Let the Sheet do the dividing.** Add your own columns to the right, such as `batch_qty`
  (column E) and `batch_yield` (column F), and make `qty_base_per_unit` a formula: `=E2/F2`.
  Enter the batch recipe as you know it and the Sheet works out the amount per piece.
  The bot reads the calculated number.

  | product_id | item_id | qty_base_per_unit | note | batch_qty | batch_yield |
  |---|---|---|---|---|---|
  | ensaymada | flour-bread | `=E2/F2` | | 1000 | 24 |

- **Filter to one product.** Data → Create a filter, then filter `product_id` to see one
  recipe at a time.
- **One row per ingredient per product.** Don't list the same ingredient twice for a
  product. Add the amounts together into one row, or it may be deducted twice.

## Product costing

The bot works out cost for you: `/cost ensaymada` (or `/cost ensaymada 50`) in Telegram, using
the latest purchase price of each ingredient, fillings included. For an ingredient you haven't
bought through the bot yet, it uses the `pack_price` column of **inventory** divided by
`pack_size_base` (a ₱1,200 sack with pack_size_base 25000 is ₱0.048 per g) and marks the line
"(set price)". Both columns must be filled in and above zero, or the item counts as having no price.
Once a purchase is logged, that price wins. `/scale ensaymada 100` lists what a batch needs.
You don't need the formulas below. They are an optional alternative if you
want costing laid out in the Sheet, and they use the all-time average price instead of the latest.

**1. A fallback price on inventory.** Add your own column **L** `price_per_base` to
**inventory** (the bot's `pack_price` is K): the price per gram, millilitre or piece. Or skip it
and use `=K2/F2` (pack_price ÷ pack_size_base) in this column. A ₱1,200 sack of 25,000 g is
`=1200/25000` (₱0.048 per g). This is used for items you haven't bought through the bot yet.

**2. A cost for each recipe line.** Add your own column **G** `line_cost` to **recipes**
(after `batch_qty` and `batch_yield` if you use them):

```
=C2 * IFERROR(
    SUMIFS(purchases!L:L, purchases!F:F, B2) / SUMIFS(purchases!J:J, purchases!F:F, B2),
    XLOOKUP(B2, inventory!A:A, inventory!L:L)
  )
```

This uses the average price per base unit from **purchases** (total paid ÷ total
quantity). If the item has no purchases yet, it uses `price_per_base` from **inventory**.

**3. A costing tab.** Create a tab named `costing` with one row per product:

| column | header | formula (row 2) |
|---|---|---|
| A | product_id | type it, e.g. `ensaymada` |
| B | name | `=XLOOKUP(A2, products!A:A, products!B:B)` |
| C | cost_per_piece | `=SUMIFS(recipes!G:G, recipes!A:A, A2)` |
| D | price | `=XLOOKUP(A2, products!A:A, products!D:D)` |
| E | margin | `=IFERROR((D2-C2)/D2, "")`, formatted as % |

Things to know:

- **The cost covers ingredients and packaging only.** Labour, gas and electricity aren't
  included. Add a fixed overhead per piece to column C if you want it.
- **Products with fillings show an error.** A line that uses a prep has no price in
  inventory, and working it out from the prep's own lines makes a circular formula. Use
  `/cost` for these.
- **The price is your all-time average.** Recent price increases show up gradually.
- **Only matched purchases count.** Receipt lines saved as expense only (blank item_id)
  aren't included.
- **Formulas use column letters.** If a later version of the bot adds a column to a tab,
  your columns move one to the right, so update the formulas when you move them.

## Tabs you don't edit

- **stock_movements, sales, purchases**: never delete rows. Fix mistakes through the
  bot's undo/correction, which adds a reversing row. Small fixes to the expense side of a
  purchase are the one exception; see "Correcting a purchase" below.
- **orders**: type a new order here with `order_id` left blank (fill `customer_name`, `product_id`, `qty`, `pickup_date`; the rest is optional) and the bot picks it up within a few minutes. You can also change things like the pickup date by hand. Typing dates is fine. See the README (Orders).
- **daily_status, usage, meta**: bot bookkeeping. Leave them alone. `daily_status` only gets a row when someone taps Closed on the evening check-in; other days are worked out from the sales.

## Starting stock

Current stock is the sum of rows in **stock_movements**, so don't type opening amounts there
by hand. Once inventory is filled in, record what you have on hand through the bot's stock
count (Milestone 5), which writes the starting amounts as count corrections.

## Correcting a purchase

Editing a row in **purchases** does not change stock. Stock is the sum of **stock_movements**,
and a confirmed receipt writes to both tabs. The rows are linked (the movement's `ref_id` is
the `purchase_id`), but nothing reads that link back.

**Safe to edit in purchases** (affects expense reports only, not stock): vendor, category,
purchase_date, line_total, raw_description.

**Not safe to edit in purchases:** `qty_entered`, `qty_base`, `item_id`. Changing them leaves
stock wrong, because the movement row still has the old number.

To fix a wrong quantity:

1. Leave the original stock_movements row alone.
2. Add a new row in stock_movements with `reason` = `adjustment`, the `item_id`, today's date
   as `effective_date`, and `qty_delta_base` set to the difference. If the receipt said
   1000 g and the bot recorded 1, add `+999`.
3. Optionally edit the quantity in purchases too, so it reads correctly. It's only a label;
   stock doesn't follow it.

To cancel a whole receipt, add a reversal: a negative stock_movements row with `reason` =
`reversal` and `reverses_movement_id` set to the original movement, plus a negative purchases
row with `reverses_purchase_id` set to the original. Then confirm the receipt again, correctly.

Typing these rows by hand is error-prone. A bot command for corrections and undo isn't built
yet. Spotting the mistake on the card before you tap Confirm and using Edit is much easier.
