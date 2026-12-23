#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/drawio-render"
if [[ ! -d node_modules/playwright-core ]]; then
  npm install --no-audit --no-fund
fi
exec node server.mjs
