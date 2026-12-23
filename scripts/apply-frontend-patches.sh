#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCMOST_DIR="${1:-$ROOT_DIR/docmost}"
PATCH_DIR="$ROOT_DIR/patches/frontend"
MANIFEST="$ROOT_DIR/patches/frontend-manifest.txt"

if [[ ! -f "$MANIFEST" ]]; then
  echo "Missing manifest: $MANIFEST" >&2
  exit 1
fi

if [[ ! -d "$DOCMOST_DIR" ]]; then
  echo "Docmost source directory not found: $DOCMOST_DIR" >&2
  exit 1
fi

count=0
while IFS= read -r rel_path || [[ -n "$rel_path" ]]; do
  [[ -z "$rel_path" ]] && continue
  src="$PATCH_DIR/$rel_path"
  dst="$DOCMOST_DIR/$rel_path"

  if [[ ! -f "$src" ]]; then
    echo "Missing patch file: $src" >&2
    exit 1
  fi
  if [[ ! -f "$dst" ]]; then
    echo "Missing target file in Docmost source: $dst" >&2
    exit 1
  fi

  install -D -m 0644 "$src" "$dst"
  count=$((count + 1))
done < "$MANIFEST"

EXTRA_DIR="$ROOT_DIR/patches/frontend-extra"
if [[ -d "$EXTRA_DIR" ]]; then
  cp -a "$EXTRA_DIR/." "$DOCMOST_DIR/"
  echo "Applied extra frontend assets from $EXTRA_DIR"
fi

echo "Applied $count frontend patch file(s) to $DOCMOST_DIR"
