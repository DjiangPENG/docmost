#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${DOCMOST_URL:-http://127.0.0.1:3000}"
: "${DOCMOST_ADMIN_EMAIL:?DOCMOST_ADMIN_EMAIL is required}"
: "${DOCMOST_ADMIN_PASSWORD:?DOCMOST_ADMIN_PASSWORD is required}"

WORK_DIR="$(mktemp -d)"
COOKIE_JAR="$WORK_DIR/cookies.txt"
trap 'rm -rf "$WORK_DIR"' EXIT

# 1. Homepage must return HTTP 200 with an HTML content type.
headers="$WORK_DIR/home.headers"
body="$WORK_DIR/home.body"
code="$(curl -sS -D "$headers" -o "$body" -w "%{http_code}" "$BASE_URL/")"
if [[ "$code" != "200" ]] || ! grep -qi '^content-type:.*text/html' "$headers"; then
  echo "Homepage smoke check failed: HTTP $code, headers:" >&2
  cat "$headers" >&2
  exit 1
fi
echo "Homepage returned 200 with text/html."

post_json() {
  local path="$1" payload="$2" out="$3"
  curl -sS -o "$out" -w "%{http_code}" \
    -b "$COOKIE_JAR" -c "$COOKIE_JAR" \
    -H 'Content-Type: application/json' \
    -X POST --data "$payload" \
    "$BASE_URL$path"
}

# 2. Log in as admin.
login_payload="$(ADMIN_EMAIL="$DOCMOST_ADMIN_EMAIL" ADMIN_PASSWORD="$DOCMOST_ADMIN_PASSWORD" python3 - <<'PY'
import json, os
print(json.dumps({
    "email": os.environ["ADMIN_EMAIL"],
    "password": os.environ["ADMIN_PASSWORD"],
}))
PY
)"
status="$(post_json "/api/auth/login" "$login_payload" "$WORK_DIR/login.json")"
if [[ "$status" != "200" ]]; then
  echo "Smoke login failed with HTTP $status: $(cat "$WORK_DIR/login.json")" >&2
  exit 1
fi

# 3. Create (or reuse) a smoke space.
status="$(post_json "/api/spaces/" '{"limit":100,"offset":0}' "$WORK_DIR/spaces.json")"
if [[ "$status" != "200" ]]; then
  echo "Smoke space listing failed with HTTP $status: $(cat "$WORK_DIR/spaces.json")" >&2
  exit 1
fi
space_id="$(python3 - "$WORK_DIR/spaces.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
data = data.get("data", data)
items = data.get("items", data if isinstance(data, list) else [])
for item in items:
    if item.get("slug") == "smoke-space":
        print(item["id"])
        break
PY
)"
if [[ -z "$space_id" ]]; then
  status="$(post_json "/api/spaces/create" '{"name":"Smoke Space","slug":"smoke-space"}' "$WORK_DIR/space-create.json")"
  if [[ "$status" != "200" ]]; then
    echo "Smoke space creation failed with HTTP $status: $(cat "$WORK_DIR/space-create.json")" >&2
    exit 1
  fi
  space_id="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("data", d)["id"])' "$WORK_DIR/space-create.json")"
fi

# 4. Create a page with unique content and verify it persists across two reads.
marker="smoke-$(date +%s)-$RANDOM"
page_payload="$(SPACE_ID="$space_id" MARKER="$marker" python3 - <<'PY'
import json, os
print(json.dumps({
    "spaceId": os.environ["SPACE_ID"],
    "title": f"Smoke {os.environ['MARKER']}",
    "format": "markdown",
    "content": f"# Smoke Page\n\nPersistence marker: {os.environ['MARKER']}",
}))
PY
)"
status="$(post_json "/api/pages/create" "$page_payload" "$WORK_DIR/page-create.json")"
if [[ "$status" != "200" ]]; then
  echo "Smoke page creation failed with HTTP $status: $(cat "$WORK_DIR/page-create.json")" >&2
  exit 1
fi
page_id="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("data", d)["id"])' "$WORK_DIR/page-create.json")"
info_payload="$(PAGE_ID="$page_id" python3 - <<'PY'
import json, os
print(json.dumps({"pageId": os.environ["PAGE_ID"]}))
PY
)"

for attempt in 1 2; do
  status="$(post_json "/api/pages/info" "$info_payload" "$WORK_DIR/page-info-$attempt.json")"
  if [[ "$status" != "200" ]]; then
    echo "Smoke page read #$attempt failed with HTTP $status: $(cat "$WORK_DIR/page-info-$attempt.json")" >&2
    exit 1
  fi
done

if ! MARKER="$marker" python3 - "$WORK_DIR/page-info-1.json" "$WORK_DIR/page-info-2.json" <<'PY'
import json, os, sys
p1 = json.load(open(sys.argv[1]))
p2 = json.load(open(sys.argv[2]))
p1 = p1.get("data", p1)
p2 = p2.get("data", p2)
marker = os.environ["MARKER"]
assert p1.get("id") == p2.get("id")
assert p1.get("title") == p2.get("title")
c1 = json.dumps(p1.get("content", {}), ensure_ascii=False)
c2 = json.dumps(p2.get("content", {}), ensure_ascii=False)
assert marker in c1 and marker in c2
PY
then
  echo "Smoke page content did not persist across reads." >&2
  exit 1
fi

echo "Smoke check passed (page $page_id content persisted after refresh)."
