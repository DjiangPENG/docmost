#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="$ROOT_DIR/deploy"
ENV_FILE="$DEPLOY_DIR/.env"
STATE_FILE="$DEPLOY_DIR/.last-release-tag"
TAG="${1:-}"

if [[ -z "$TAG" ]]; then
  echo "Usage: $0 <image-tag>" >&2
  if [[ -f "$STATE_FILE" ]]; then
    echo "Current release tag: $(cat "$STATE_FILE")" >&2
  fi
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE; copy deploy/.env.example and fill values first." >&2
  exit 1
fi

if [[ "${SKIP_IMAGE_BUILD:-0}" != "1" ]]; then
  "$ROOT_DIR/scripts/build-patch-image.sh" "$TAG"
fi

IMAGE="${PATCH_IMAGE_REPO:-docmost-patch}:${TAG}"
previous_tag=""
if [[ -f "$STATE_FILE" ]]; then
  previous_tag="$(cat "$STATE_FILE")"
fi

python3 - "$ENV_FILE" "$IMAGE" <<'PY'
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
image = sys.argv[2]
lines = env_path.read_text().splitlines()
found = False
for i, line in enumerate(lines):
    if line.startswith("DOCMOST_IMAGE="):
        lines[i] = f"DOCMOST_IMAGE={image}"
        found = True
        break
if not found:
    lines.append(f"DOCMOST_IMAGE={image}")
env_path.write_text("\n".join(lines) + "\n")
PY
chmod 600 "$ENV_FILE"

compose() {
  docker compose --env-file "$ENV_FILE" -f "$DEPLOY_DIR/docker-compose.yml" "$@"
}

echo "Releasing tag $TAG ($IMAGE)..."
compose up -d

for _ in $(seq 1 60); do
  if "$ROOT_DIR/scripts/healthcheck.sh" >/dev/null 2>&1; then
    printf '%s\n' "$TAG" > "$STATE_FILE"
    echo "Release $TAG is healthy."
    if [[ -n "$previous_tag" && "$previous_tag" != "$TAG" ]]; then
      echo "Previous tag: $previous_tag (rollback: $0 $previous_tag)"
    fi
    exit 0
  fi
  sleep 2
done

echo "Release $TAG failed health checks; re-run with the previous tag to roll back." >&2
if [[ -n "$previous_tag" ]]; then
  echo "Rollback command: $0 $previous_tag" >&2
fi
exit 1
