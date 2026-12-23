#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="$ROOT_DIR/deploy"
ENV_FILE="$DEPLOY_DIR/.env"
BASE_URL="${DOCMOST_URL:-http://127.0.0.1:3000}"
GATEWAY_URL="${GATEWAY_URL:-http://127.0.0.1:3020}"

compose() {
  docker compose --env-file "$ENV_FILE" -f "$DEPLOY_DIR/docker-compose.yml" "$@"
}

health_url="$BASE_URL/api/health"
code="$(curl -sS -o /dev/null -w '%{http_code}' "$health_url" || true)"
if [[ "$code" != "200" ]]; then
  echo "Docmost health check failed: GET $health_url -> HTTP $code" >&2
  exit 1
fi
echo "docmost: healthy (HTTP 200)"

gateway_health_url="$GATEWAY_URL/api/health"
gateway_code="$(curl -sS -o /dev/null -w '%{http_code}' "$gateway_health_url" || true)"
if [[ "$gateway_code" != "200" ]]; then
  echo "Gateway health check failed: GET $gateway_health_url -> HTTP $gateway_code" >&2
  exit 1
fi
echo "gateway: healthy (HTTP 200)"

if [[ "$(compose exec -T db pg_isready -U docmost -d docmost 2>/dev/null | grep -c 'accepting connections' || true)" != "1" ]]; then
  echo "PostgreSQL health check failed: not accepting connections" >&2
  exit 1
fi
echo "postgres: healthy"

if [[ "$(compose exec -T redis redis-cli ping 2>/dev/null | tr -d '\r' || true)" != "PONG" ]]; then
  echo "Redis health check failed: no PONG" >&2
  exit 1
fi
echo "redis: healthy"
