#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER_NAME="docmost-db-proxy"

if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
  echo "$CONTAINER_NAME already running"
  exit 0
fi

docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true

docker run -d \
  --name "$CONTAINER_NAME" \
  --restart unless-stopped \
  --network deploy_default \
  -p 127.0.0.1:5432:5432 \
  -e LISTEN_HOST=0.0.0.0 \
  -e LISTEN_PORT=5432 \
  -e TARGET_HOST=db \
  -e TARGET_PORT=5432 \
  -v "$ROOT_DIR/scripts/db-port-proxy.py:/app/proxy.py:ro" \
  python:3.12-slim python /app/proxy.py
