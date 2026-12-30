#!/usr/bin/env bash
# Install parlaybot on the VPS. Run from the unpacked folder:
#   sudo bash deploy/install.sh
# Safe to re-run. Does not touch any other service on the box.
set -euo pipefail

DEST=/opt/parlaybot
RUN_USER="${SUDO_USER:-$(whoami)}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

echo "Installing to $DEST as user $RUN_USER"
mkdir -p "$DEST"
if [ "$SRC" != "$DEST" ]; then
  rsync -a --exclude '.env' --exclude 'data/' --exclude 'KILL' --exclude '.venv/' \
        --exclude '__pycache__/' "$SRC/" "$DEST/"
fi
mkdir -p "$DEST/data"

if [ ! -d "$DEST/.venv" ]; then
  python3 -m venv "$DEST/.venv"
fi
"$DEST/.venv/bin/pip" install -q --upgrade pip
"$DEST/.venv/bin/pip" install -q -r "$DEST/requirements.txt"

if [ ! -f "$DEST/.env" ]; then
  cp "$DEST/.env.example" "$DEST/.env"
  echo ">>> Created $DEST/.env from the example. Fill it in before starting."
else
  # Add any setting names introduced by an update, empty, without touching existing values.
  added=0
  while IFS= read -r line; do
    case "$line" in ''|\#*) continue ;; esac
    name="${line%%=*}"
    if ! grep -qE "^${name}=" "$DEST/.env"; then
      printf '%s\n' "$line" >> "$DEST/.env"; added=1
      echo ">>> Added new setting to .env: $name"
    fi
  done < "$DEST/.env.example"
  [ "$added" = 1 ] && echo ">>> Review the new settings above in $DEST/.env"
fi
chmod 600 "$DEST/.env"
chown -R "$RUN_USER":"$RUN_USER" "$DEST"

for f in parlaybot-bot.service parlaybot-slate.service parlaybot-slate.timer parlaybot-dashboard.service; do
  sed "s|__USER__|$RUN_USER|g; s|__DEST__|$DEST|g" "$DEST/deploy/$f" > "/etc/systemd/system/$f"
done
systemctl daemon-reload

echo
echo "Installed. Next:"
echo "  1. Edit $DEST/.env"
echo "  2. $DEST/.venv/bin/python -m parlaybot check"
echo "  3. sudo systemctl enable --now parlaybot-bot.service parlaybot-dashboard.service parlaybot-slate.timer"
echo "Nothing was started automatically."
