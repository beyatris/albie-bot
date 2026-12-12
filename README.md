# Albie bot

A Telegram assistant for a small bakery: logs sales and purchases, reads
receipts, tracks inventory and orders, and sends daily/weekly summaries.
Data lives in a Google Sheet.

## Local development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env && chmod 600 .env   # then fill it in
uv run pytest
uv run --env-file .env python -m albie
```

Send `/ping` to the bot. It should reply `pong`. Send a photo of a receipt to try receipts, or type things like `sold 12 ensaymada @ 45`, `bought 25kg flour 1200` or `how much butter do we have?`.

## 1. Create the bot (BotFather)

1. In Telegram, open `@BotFather` and send `/newbot`.
2. Pick a display name and a username ending in `bot`.
3. Copy the token into `TELEGRAM_TOKEN` in `.env`. Treat it like a password.
   If it ever leaks, use `/revoke` in BotFather.
4. Optional: `/setprivacy` → Enable, and `/setjoingroups` → Disable, so the bot can't be added to groups.

The command menu (/sale, /receipt, ...) is set automatically when the bot starts.

## 2. Google Sheet and service account

The bot reads and writes one Google Sheet using a service account (a robot
Google account). Only the Sheet you share with it is accessible.

1. Go to <https://console.cloud.google.com/>, create a project (e.g. "albie-bot").
2. **APIs & Services → Library**, search **Google Sheets API**, click **Enable**.
3. **IAM & Admin → Service Accounts → Create service account.** Name it `albie-bot`.
   Skip the optional role and user-access steps.
4. Open the new service account → **Keys → Add key → Create new key → JSON**.
   A `.json` file downloads. This is a credential: don't email it or commit it.
5. Move it outside the repo and lock it down:
   ```bash
   mkdir -p ~/.config/albie && mv ~/Downloads/<file>.json ~/.config/albie/service-account.json
   chmod 600 ~/.config/albie/service-account.json
   ```
   Set `GOOGLE_SA_JSON_PATH` in `.env` to that absolute path.
6. Create a blank Google Sheet. Copy its ID from the URL
   (`docs.google.com/spreadsheets/d/<SHEET_ID>/edit`) into `SHEET_ID`.
7. Click **Share** on the Sheet, paste the service account's email
   (the `client_email` in the JSON, ending in `iam.gserviceaccount.com`),
   give it **Editor**, untick "Notify people", and share.

On first start the bot creates its tabs and header rows: products, inventory,
recipes, stock_movements, sales, purchases, orders, daily_status, usage and meta.
You fill in **products**, **inventory** and **recipes** by hand. The other tabs are
written by the bot. See [docs/sheet-guide.md](docs/sheet-guide.md) for what goes in
each column, with examples.

### Orders

Add an order either way:

- Type a row in the **orders** tab and leave `order_id` blank. Fill `customer_name`,
  `product_id` (the id, name or alias), `qty` and `pickup_date` (e.g. 2026-11-20 or
  "20 nov"). Within a few minutes the bot fills in the rest and sends you both an order
  card with Confirm / Contacted / Mark paid. A row it can't accept gets one message
  saying why; fix the row and it is checked again.
- Or message `/order Maria | ensaymada 12 | fri | 0917 123 4567 | optional address`.
  The bot shows a card first; nothing is saved until you tap Confirm.

`/orders` lists upcoming orders. How often the tab is checked is `ORDERS_POLL_MINUTES`.

### Daily check-in and morning briefing

At `CHECKIN_TIME` (default 20:00, Manila time) the bot asks both of you "Any sales today?"
with Log sales / Same as usual / Closed, unless the day already has sales or is closed.
Same as usual shows a normal sale card copied from the same weekday last week; nothing is
saved until Confirm. Closed writes a `closed` row to **daily_status**. A day with neither
sales nor a Closed row counts as unconfirmed (worked out when needed, never stored).
At `BRIEFING_TIME` (default 07:00) it sends today's pickups and deliveries, unpaid
balances and low-stock items. Both are plain templates with no model calls.

Rules for editing the Sheet by hand:

- Don't rename tabs, or rename or reorder header columns. The bot refuses to start
  (exit code 2, with a log message saying which tab) rather than guess.
- You may add your own extra tabs, and your own columns to the **right** of the bot's
  columns in any tab. If a later version adds a column, the bot will ask you to move
  yours one place to the right.
- Typing dates by hand is fine (e.g. changing an order's pickup date).
- Don't edit or delete rows in **stock_movements**, **sales** or **purchases**. To fix
  a mistake, use the bot's undo/correction, which adds a reversing row.
- Rows the bot can't understand (e.g. a unit of `kilos` instead of `g`) are skipped and
  logged with the tab, row number and column, so you can fix them.

## 2b. Anthropic API key

Create a key at <https://console.anthropic.com/> (Settings → API keys), put it in
`ANTHROPIC_API_KEY` in `.env`, and set a monthly spend limit in the Console. Every model
call is logged to the Sheet's `usage` tab with token counts and its cost in USD
(`cost_usd`, computed from the token counts and the price table in `src/albie/llm.py`; update
that table if Anthropic changes prices). Sum the column for the total spend.

## 3. Find your Telegram user IDs

`ALLOWED_USER_IDS` can't be empty, so start with a placeholder:

1. Set `ALLOWED_USER_IDS=0` in `.env` (0 matches nobody) and start the bot.
2. Each person opens the bot and sends `/start`. The bot doesn't reply, but it logs:
   ```
   {"level": "INFO", "msg": "ignored update from non-allowlisted user", "user_id": 123456789, ...}
   ```
   On the server: `journalctl -u albie-bot | grep non-allowlisted`
3. Put the IDs, comma-separated, in `ALLOWED_USER_IDS` and restart. `/ping` should reply `pong`.

## 4. Server setup (Ubuntu VPS)

Run as root on a fresh server, replacing `you` with your admin username.

**Admin user with SSH keys only:**

```bash
adduser you && usermod -aG sudo you
mkdir -p /home/you/.ssh && cp ~/.ssh/authorized_keys /home/you/.ssh/
chown -R you:you /home/you/.ssh && chmod 700 /home/you/.ssh && chmod 600 /home/you/.ssh/authorized_keys
```

Log in as `you` in a second terminal to confirm keys work, then edit
`/etc/ssh/sshd_config`:

```
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
```

`sudo systemctl restart ssh`

**Firewall.** The bot uses long-polling, so it only needs outbound traffic.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw enable
```

**Automatic security updates:**

```bash
sudo apt update && sudo apt install -y unattended-upgrades git
sudo dpkg-reconfigure -plow unattended-upgrades
```

**Service user (no login shell, no sudo except restarting the bot):**

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin albie
sudo mkdir -p /opt/albie-bot && sudo chown albie:albie /opt/albie-bot
echo 'albie ALL=(root) NOPASSWD: /usr/bin/systemctl restart albie-bot' | sudo tee /etc/sudoers.d/albie-bot
sudo chmod 440 /etc/sudoers.d/albie-bot
```

## 5. Install and run under systemd

```bash
sudo -u albie -s /bin/bash          # shell as the service user
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
git clone <repo-url> /opt/albie-bot && cd /opt/albie-bot
uv sync --frozen --no-dev
cp .env.example .env && chmod 600 .env && nano .env
# copy the service account JSON to the server (e.g. scp it to /opt/albie-bot/secrets/),
# chmod 600 it, and point GOOGLE_SA_JSON_PATH at it
exit

sudo cp /opt/albie-bot/deploy/albie-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now albie-bot
```

Check it's running:

```bash
systemctl status albie-bot
journalctl -u albie-bot -f            # live logs (JSON, one line per event)
journalctl -u albie-bot -p err        # errors only
```

The service restarts on failure. It does not restart on exit code 2 (invalid
`.env` or Sheet headers that don't match), because a person has to fix those.
Check the logs, fix it, then `sudo systemctl restart albie-bot`.

## 6. Deploying updates

```bash
sudo -u albie -s /bin/bash
cd /opt/albie-bot && PATH="$HOME/.local/bin:$PATH" ./deploy/deploy.sh
```

This pulls, syncs dependencies from `uv.lock`, restarts the service, and prints
recent logs if it fails to start.
