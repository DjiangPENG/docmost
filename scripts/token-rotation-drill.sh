#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export MCP_TOKEN_FILE="$WORK/tokens.json"
export MCP_TOKEN_SECRET="drill-secret-only-in-temp"
OLD_TOKEN_FILE="$WORK/old-token.txt"
NEW_TOKEN_FILE="$WORK/new-token.txt"
cd "$ROOT/mcp-service"

echo "DIAG step=1 issue-old-token-and-new-token"
PYTHONPATH=. .venv/bin/python -m app.token_cli create-team --name drill-team-old --out "$OLD_TOKEN_FILE"
PYTHONPATH=. .venv/bin/python -m app.token_cli create-team --name drill-team-new --out "$NEW_TOKEN_FILE"
NEW_TOKEN="$(cat "$NEW_TOKEN_FILE")"
OLD_TOKEN="$(cat "$OLD_TOKEN_FILE")"
[ -s "$NEW_TOKEN_FILE" ]
[ "$(stat -c %a "$NEW_TOKEN_FILE")" = "600" ]
echo "DIAG step=2 list-without-plaintext"
LIST_OUT="$(PYTHONPATH=. .venv/bin/python -m app.token_cli list)"
echo "$LIST_OUT"
if echo "$LIST_OUT" | grep -qF "$NEW_TOKEN" || echo "$LIST_OUT" | grep -qF "$OLD_TOKEN"; then
  echo "DIAG fail=plaintext-leaked" >&2
  exit 1
fi
OLD_ID="$(echo "$LIST_OUT" | awk '$2=="drill-team-old"{print $1}')"
echo "DIAG step=3 revoke-old-token id=$OLD_ID"
PYTHONPATH=. .venv/bin/python -m app.token_cli revoke "$OLD_ID"
echo "DIAG step=4 restart-confirm-old-invalid"
PYTHONPATH=. .venv/bin/python - "$NEW_TOKEN_FILE" "$OLD_TOKEN_FILE" <<'PY'
import os, sys
from pathlib import Path
from app.tokens import TokenStore
new_raw = Path(sys.argv[1]).read_text().strip()
old_raw = Path(sys.argv[2]).read_text().strip()
store = TokenStore(os.environ["MCP_TOKEN_FILE"], secret="drill-secret-only-in-temp")
active = store.authenticate(new_raw)
revoked = store.authenticate(old_raw)
assert active is not None, "active token should remain valid after restart"
assert revoked is None, "revoked token must be rejected after restart"
print(f"DIAG drill=passed active={active.token_id} old_rejected=true")
PY
