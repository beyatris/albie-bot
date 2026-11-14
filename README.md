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

Send `/ping` to the bot. It should reply `pong`.

## 1. Create the bot (BotFather)

1. In Telegram, open `@BotFather` and send `/newbot`.
2. Pick a display name and a username ending in `bot`.
3. Copy the token into `TELEGRAM_TOKEN` in `.env`. Treat it like a password.
   If it ever leaks, use `/revoke` in BotFather.
4. Optional: `/setprivacy` → Enable, and `/setjoingroups` → Disable, so the bot can't be added to groups.

The command menu (/sale, /receipt, ...) is set automatically when the bot starts.

## 2. Find your Telegram user IDs

Each user opens the bot and sends `/start`. The bot ignores users who aren't allowlisted,
but it logs their numeric ID:

```bash
# locally: watch the terminal output; on the server:
journalctl -u albie-bot | grep non-allowlisted
```

Put the IDs, comma-separated, in `ALLOWED_USER_IDS` and restart the bot.

## 3. Google Sheets service account

Covered in milestone 2.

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

The service restarts on failure. It does not restart if the config is invalid
(exit code 2), so check the logs and fix `.env`.

## 6. Deploying updates

```bash
sudo -u albie -s /bin/bash
cd /opt/albie-bot && PATH="$HOME/.local/bin:$PATH" ./deploy/deploy.sh
```

This pulls, syncs dependencies from `uv.lock`, restarts the service, and prints
recent logs if it fails to start.
