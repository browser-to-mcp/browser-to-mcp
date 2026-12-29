#!/usr/bin/env bash
# Hosted runners usually have the libraries needed by the headless shell.
set -euo pipefail

uv run --locked playwright install --only-shell chromium
log="$RUNNER_TEMP/chromium-check.log"
if uv run --locked python scripts/check_chromium_sandbox.py 2>&1 | tee "$log"; then
  exit 0
fi

# Repair only a missing library. Never retry a sandbox or other launch failure.
grep -q '^chromium_dependencies ' "$log" || exit 1
uv run --locked playwright install-deps chromium
uv run --locked python scripts/check_chromium_sandbox.py
