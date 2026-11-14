#!/usr/bin/env bash
# Run on the server as the `albie` user from /opt/albie-bot.
set -euo pipefail
cd "$(dirname "$0")/.."

git pull --ff-only
uv sync --frozen --no-dev
sudo systemctl restart albie-bot

sleep 5
if systemctl is-active --quiet albie-bot; then
  echo "albie-bot is running."
else
  echo "albie-bot failed to start. Recent logs:" >&2
  journalctl -u albie-bot -n 50 --no-pager >&2
  exit 1
fi
