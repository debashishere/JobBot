#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${PYTHON_BIN:-python3}"

if ! "$PYTHON_BIN" -m playwright --version >/dev/null 2>&1; then
  echo "Playwright Python package is not installed. Run: $PYTHON_BIN -m pip install -e '.[dev]'" >&2
  exit 1
fi

"$PYTHON_BIN" -m playwright install chromium
