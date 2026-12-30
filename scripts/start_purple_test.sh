#!/usr/bin/env bash
# Runs the tier parity check, then locks the rules and turns the timers on. Stops at the first step that fails.
set -euo pipefail
cd /opt/parlaybot
.venv/bin/python scripts/check_tier_parity.py
.venv/bin/python -m parlaybot.purple_test lock
systemctl enable --now parlaybot-purple-test.timer parlaybot-purple-settle.timer
systemctl list-timers --no-pager 'parlaybot-purple-*'
