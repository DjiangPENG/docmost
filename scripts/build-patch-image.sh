#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TAG="${1:-0.98.1}"
IMAGE="${PATCH_IMAGE_REPO:-docmost-patch}:${TAG}"
DIST_SOURCE="${FRONTEND_DIST_DIR:-$ROOT_DIR/artifacts/frontend/dist}"

if [[ ! -d "$DIST_SOURCE" ]]; then
  echo "Frontend dist not found: $DIST_SOURCE (run scripts/build-frontend-patches.sh first)" >&2
  exit 1
fi

CONTEXT_DIR="$(mktemp -d)"
trap 'rm -rf "$CONTEXT_DIR"' EXIT
cp -a "$DIST_SOURCE" "$CONTEXT_DIR/dist"

echo "Building patch image $IMAGE from docmost/docmost:0.98.1 overlay..."
docker build \
  -f "$ROOT_DIR/deploy/Dockerfile.frontend-patch" \
  -t "$IMAGE" \
  "$CONTEXT_DIR"
echo "Built $IMAGE"
