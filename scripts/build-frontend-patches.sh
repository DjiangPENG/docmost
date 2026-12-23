#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCMOST_VERSION="${DOCMOST_VERSION:-v0.98.1}"
OUTPUT_DIR="${1:-$ROOT_DIR/artifacts/frontend}"
BUILD_DIR="${BUILD_DIR:-$(mktemp -d)}"

if [[ -z "${KEEP_BUILD_DIR:-}" ]]; then
  trap 'rm -rf "$BUILD_DIR"' EXIT
fi

mkdir -p "$BUILD_DIR" "$OUTPUT_DIR"

echo "Exporting Docmost $DOCMOST_VERSION into $BUILD_DIR..."
git -C "$ROOT_DIR/docmost" archive "$DOCMOST_VERSION" | tar -x -C "$BUILD_DIR"

echo "Applying frontend patches..."
"$ROOT_DIR/scripts/apply-frontend-patches.sh" "$BUILD_DIR"

export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
export NX_DAEMON=false
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmjs.org/}"

# Expose a pnpm binary on PATH for nx child processes.
mkdir -p "$BUILD_DIR/.bin"
cat > "$BUILD_DIR/.bin/pnpm" <<'EOF'
#!/usr/bin/env bash
exec corepack pnpm "$@"
EOF
chmod +x "$BUILD_DIR/.bin/pnpm"
export PATH="$BUILD_DIR/.bin:$PATH"

echo "Installing dependencies with pnpm (registry: $NPM_REGISTRY)..."
(cd "$BUILD_DIR" && corepack pnpm install --frozen-lockfile --registry "$NPM_REGISTRY")

echo "Building client..."
(cd "$BUILD_DIR" && corepack pnpm run client:build)

DIST_DIR="$BUILD_DIR/apps/client/dist"
if [[ ! -d "$DIST_DIR" ]]; then
  echo "Client build output not found: $DIST_DIR" >&2
  exit 1
fi

rm -rf "$OUTPUT_DIR/dist"
cp -a "$DIST_DIR" "$OUTPUT_DIR/dist"
(
  cd "$OUTPUT_DIR/dist"
  find . -type f -print0 | sort -z | xargs -0 sha256sum
) > "$OUTPUT_DIR/dist-files.sha256"

CHECKSUM="$(sha256sum "$OUTPUT_DIR/dist-files.sha256" | awk '{print $1}')"
{
  echo "docmost_version=$DOCMOST_VERSION"
  echo "patch_files=$(wc -l < "$ROOT_DIR/patches/frontend-manifest.txt" | tr -d ' ')"
  echo "dist_checksum=$CHECKSUM"
} > "$OUTPUT_DIR/checksum.txt"

cat "$OUTPUT_DIR/checksum.txt"
echo "Frontend build completed: $OUTPUT_DIR"
