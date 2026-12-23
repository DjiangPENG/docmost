#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${DOCMOST_URL:-http://127.0.0.1:3000}"
: "${DOCMOST_ADMIN_EMAIL:?DOCMOST_ADMIN_EMAIL is required}"
: "${DOCMOST_ADMIN_PASSWORD:?DOCMOST_ADMIN_PASSWORD is required}"
ADMIN_NAME="${DOCMOST_ADMIN_NAME:-Administrator}"
WORKSPACE_NAME="${DOCMOST_WORKSPACE_NAME:-Docmost}"

WORK_DIR="$(mktemp -d)"
COOKIE_JAR="$WORK_DIR/cookies.txt"
trap 'rm -rf "$WORK_DIR"' EXIT

json_field() {
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); d=d.get("data", d); print(d[sys.argv[2]])' "$1" "$2"
}

post_json() {
  local path="$1" payload="$2" out="$3"
  curl -sS -o "$out" -w "%{http_code}" \
    -b "$COOKIE_JAR" -c "$COOKIE_JAR" \
    -H 'Content-Type: application/json' \
    -X POST --data "$payload" \
    "$BASE_URL$path"
}

setup_payload="$(ADMIN_NAME="$ADMIN_NAME" ADMIN_EMAIL="$DOCMOST_ADMIN_EMAIL" ADMIN_PASSWORD="$DOCMOST_ADMIN_PASSWORD" WORKSPACE_NAME="$WORKSPACE_NAME" python3 - <<'PY'
import json, os
print(json.dumps({
    "name": os.environ["ADMIN_NAME"],
    "email": os.environ["ADMIN_EMAIL"],
    "password": os.environ["ADMIN_PASSWORD"],
    "workspaceName": os.environ["WORKSPACE_NAME"],
}))
PY
)"

status="$(post_json "/api/auth/setup" "$setup_payload" "$WORK_DIR/setup.json")"
if [[ "$status" == "200" ]]; then
  echo "Initialized workspace with first admin account (owner)."
elif [[ "$status" == "403" ]]; then
  echo "Workspace already initialized; logging in with provided admin credentials."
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
    echo "Login failed with HTTP $status: $(cat "$WORK_DIR/login.json")" >&2
    exit 1
  fi
else
  echo "Setup failed with HTTP $status: $(cat "$WORK_DIR/setup.json")" >&2
  exit 1
fi

# Reuse an existing smoke space or create one.
status="$(post_json "/api/spaces/" '{"limit":100,"offset":0}' "$WORK_DIR/spaces.json")"
if [[ "$status" != "200" ]]; then
  echo "Failed to list spaces with HTTP $status: $(cat "$WORK_DIR/spaces.json")" >&2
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
    echo "Failed to create space with HTTP $status: $(cat "$WORK_DIR/space-create.json")" >&2
    exit 1
  fi
  space_id="$(json_field "$WORK_DIR/space-create.json" id)"
  echo "Created space smoke-space ($space_id)."
else
  echo "Using existing space smoke-space ($space_id)."
fi

page_payload="$(SPACE_ID="$space_id" python3 - <<'PY'
import json, os
print(json.dumps({
    "spaceId": os.environ["SPACE_ID"],
    "title": "Initialization Check",
    "format": "markdown",
    "content": "# Initialization Check\n\nWorkspace setup and page creation verified.",
}))
PY
)"
status="$(post_json "/api/pages/create" "$page_payload" "$WORK_DIR/page-create.json")"
if [[ "$status" != "200" ]]; then
  echo "Failed to create page with HTTP $status: $(cat "$WORK_DIR/page-create.json")" >&2
  exit 1
fi
page_id="$(json_field "$WORK_DIR/page-create.json" id)"
echo "Created page Initialization Check ($page_id)."

info_payload="$(PAGE_ID="$page_id" python3 - <<'PY'
import json, os
print(json.dumps({"pageId": os.environ["PAGE_ID"]}))
PY
)"
status="$(post_json "/api/pages/info" "$info_payload" "$WORK_DIR/page-info.json")"
if [[ "$status" != "200" ]]; then
  echo "Failed to read created page with HTTP $status: $(cat "$WORK_DIR/page-info.json")" >&2
  exit 1
fi
if ! python3 - "$WORK_DIR/page-info.json" <<'PY'
import json, sys
page = json.load(open(sys.argv[1]))
page = page.get("data", page)
assert page.get("title") == "Initialization Check", page.get("title")
content = json.dumps(page.get("content", {}), ensure_ascii=False)
assert "Workspace setup and page creation verified." in content
PY
then
  echo "Page content verification failed." >&2
  exit 1
fi

echo "Initialization verification passed: admin owner login and page creation work."
