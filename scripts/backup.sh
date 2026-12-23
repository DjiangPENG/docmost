#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="$ROOT_DIR/deploy"
ENV_FILE="$DEPLOY_DIR/.env"
BACKUP_ROOT="${BACKUP_ROOT:-$ROOT_DIR/backups}"
KEEP="${BACKUP_KEEP:-7}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="$BACKUP_ROOT/$STAMP"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_ROOT"

compose() {
  docker compose --env-file "$ENV_FILE" -f "$DEPLOY_DIR/docker-compose.yml" "$@"
}

echo "Backing up PostgreSQL..."
compose exec -T db pg_dump -U docmost -d docmost > "$BACKUP_DIR/db.sql"

echo "Backing up storage..."
compose cp docmost:/app/data/storage "$BACKUP_DIR/storage" >/dev/null
if [[ ! -d "$BACKUP_DIR/storage" ]]; then
  mkdir -p "$BACKUP_DIR/storage"
fi

echo "Backing up token/environment data..."
install -m 0600 "$ENV_FILE" "$BACKUP_DIR/env.token"
if [[ -d "$DEPLOY_DIR/tokens" ]]; then
  cp -a "$DEPLOY_DIR/tokens" "$BACKUP_DIR/tokens"
fi

(
  cd "$BACKUP_DIR"
  find . -type f ! -name 'checksums.sha256' -print0 | sort -z | xargs -0 sha256sum > checksums.sha256
)
chmod 600 "$BACKUP_DIR/checksums.sha256" "$BACKUP_DIR/db.sql" "$BACKUP_DIR/env.token"

mapfile -t backups < <(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d | sort)
if (( ${#backups[@]} > KEEP )); then
  for old in "${backups[@]:0:${#backups[@]}-KEEP}"; do
    rm -rf "$old"
  done
fi

echo "Backup created: $BACKUP_DIR"
echo "Checksum file: $(cat "$BACKUP_DIR/checksums.sha256" | sha256sum | awk '{print $1}')"
