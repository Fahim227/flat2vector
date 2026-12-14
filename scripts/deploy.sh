#!/usr/bin/env bash
# Deploy or roll back the production stack, then smoke test it. Normally run as
#   make deploy TAG=<tag>        make rollback TAG=<previous tag>
#
# deploy:   pull (when REGISTRY is set) -> start postgres + redis -> alembic upgrade head -> restart
#           every service on TAG -> smoke test
# rollback: same, but no pull and NO migration. Migrations are expand-only (see docs/runbook.md), so
#           the previous image runs on the newer schema.
#
# Environment: TAG (required), ENV_FILE (default .env.prod), REGISTRY (image prefix, e.g.
# ghcr.io/you/; empty = images already on this host), SMOKE_URL (default https://$SITE_ADDRESS),
# SMOKE_FLAGS (e.g. --insecure for Caddy's internal CA), PROFILES (extra --profile names, space separated).
set -euo pipefail

mode="${1:?usage: deploy.sh deploy|rollback}"
case "$mode" in deploy | rollback) ;; *) echo "usage: deploy.sh deploy|rollback" >&2; exit 2 ;; esac
: "${TAG:?set TAG, e.g. make $mode TAG=2026-12-14}"
export TAG
export ENV_FILE="${ENV_FILE:-.env.prod}"
[ -f "$ENV_FILE" ] || { echo "$ENV_FILE not found (copy .env.example and set the production values)" >&2; exit 1; }

compose=(docker compose -f docker-compose.prod.yml --env-file "$ENV_FILE")
for profile in ${PROFILES:-}; do compose+=(--profile "$profile"); done

started=$SECONDS
state_dir=".deploy"
mkdir -p "$state_dir"
previous="$(cat "$state_dir/current-tag" 2>/dev/null || echo none)"
echo "[$mode] $previous -> $TAG"

if [ "$mode" = deploy ] && [ -n "${REGISTRY:-}" ]; then
  export REGISTRY
  "${compose[@]}" pull api
fi
if ! docker image inspect "${REGISTRY:-}flat2vector-api:$TAG" > /dev/null 2>&1; then
  echo "image ${REGISTRY:-}flat2vector-api:$TAG is not on this host" >&2
  exit 1
fi

"${compose[@]}" up -d --wait postgres redis
if [ "$mode" = deploy ]; then
  "${compose[@]}" run --rm migrate
fi
# Recreate everything on the new tag; --wait returns once the API healthcheck passes.
"${compose[@]}" up -d --remove-orphans --wait api
"${compose[@]}" up -d --remove-orphans

echo "$TAG" > "$state_dir/current-tag"
if [ "$mode" = deploy ]; then echo "$previous" > "$state_dir/previous-tag"; fi

if [ -z "${SMOKE_URL:-}" ]; then
  site="$(grep -E '^SITE_ADDRESS=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
  SMOKE_URL="${site#http://}"
  case "$site" in http://*) SMOKE_URL="http://$SMOKE_URL" ;; *) SMOKE_URL="https://$SMOKE_URL" ;; esac
fi
# shellcheck disable=SC2086
if python3 scripts/smoke_test.py "$SMOKE_URL" ${SMOKE_FLAGS:-}; then
  echo "[$mode] $TAG is live ($((SECONDS - started)) s incl. smoke test)"
else
  echo "[$mode] SMOKE TEST FAILED on $TAG. Roll back: make rollback TAG=$previous" >&2
  exit 1
fi
