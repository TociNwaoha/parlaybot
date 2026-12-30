#!/usr/bin/env bash
set -euo pipefail
cd /opt/parlaybot
if [ "${1:-}" = "--bet-pin" ]; then
  read -rsp "Choose a 4-digit betting PIN: " MANUAL_PIN
  echo
  if [[ ! "$MANUAL_PIN" =~ ^[0-9]{4}$ ]]; then
    unset MANUAL_PIN
    echo "PIN must be exactly four digits. Nothing changed."
    exit 1
  fi
  MANUAL_PIN="$MANUAL_PIN" .venv/bin/python -c "import os; from pathlib import Path; from parlaybot.config import set_env_value; set_env_value(Path('.env'), 'BET_PIN', os.environ['MANUAL_PIN'])"
  unset MANUAL_PIN
  chmod 600 .env
  echo "Betting PIN saved."
  exit 0
fi
if [ "${1:-}" = "--stats-key" ]; then
  read -rsp "Paste your BALLDONTLIE API key (hidden) and press Enter: " STATS_KEY
  echo
  if [[ ! "$STATS_KEY" =~ ^[A-Za-z0-9._-]{16,200}$ ]]; then
    unset STATS_KEY
    echo "That does not look like an API key. Nothing changed."
    exit 1
  fi
  STATS_KEY="$STATS_KEY" .venv/bin/python -c "import os; from pathlib import Path; from parlaybot.config import set_env_value; set_env_value(Path('.env'), 'BALLDONTLIE_API_KEY', os.environ['STATS_KEY'])"
  unset STATS_KEY
  chmod 600 .env
  echo "Saved. Testing..."
  .venv/bin/python -m parlaybot.stats_feed
  exit $?
fi
echo "Get these from polymarket.us/developer (sign in the same way as the app)."
read -rp  "Polymarket Key ID: " PM_KID
read -rsp "Polymarket Secret Key (hidden, paste and press Enter): " PM_SEC; echo
if [ -z "$PM_KID" ] || [ -z "$PM_SEC" ]; then echo "Empty value. Nothing changed."; exit 1; fi
PM_KID="$PM_KID" PM_SEC="$PM_SEC" .venv/bin/python -c "
import os; from pathlib import Path; from parlaybot.config import set_env_value as s
p = Path('.env'); s(p, 'POLYMARKET_KEY_ID', os.environ['PM_KID']); s(p, 'POLYMARKET_SECRET_KEY', os.environ['PM_SEC'])"
unset PM_KID PM_SEC
chmod 600 .env
echo "Saved. Testing..."
timedatectl show -p NTPSynchronized --value | grep -q yes && echo "clock: synced" || echo "clock: NOT synced (Polymarket needs the server clock within 30s)"
.venv/bin/python -m parlaybot check | grep -E "^mode|polymarket"
