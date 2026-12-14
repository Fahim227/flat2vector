#!/usr/bin/env bash
# Nightly Postgres backup: pg_dump (custom format) -> checked with pg_restore --list -> bucket backups/.
# Run from the repo root on the server, e.g. from cron at 03:00 UTC (see docs/runbook.md):
#   TAG=<running tag> scripts/backup_postgres.sh
# Environment: ENV_FILE (default .env.prod), TAG (the image tag that is running).
set -euo pipefail

ENV_FILE="${ENV_FILE:-.env.prod}"
export ENV_FILE
: "${TAG:?set TAG to the running image tag}"
export TAG
COMPOSE=(docker compose -f docker-compose.prod.yml --env-file "$ENV_FILE")

name="flat2vector-$(date -u +%Y-%m-%dT%H%MZ).dump"
tmp="$(mktemp "${TMPDIR:-/tmp}/f2v-backup.XXXXXX")"
trap 'rm -f "$tmp"' EXIT

echo "[backup] pg_dump -> $name"
"${COMPOSE[@]}" exec -T postgres pg_dump -U app -d flat2vector --format=custom --no-owner > "$tmp"
[ -s "$tmp" ] || { echo "[backup] empty dump, aborting" >&2; exit 1; }

echo "[backup] checking the archive"
"${COMPOSE[@]}" exec -T postgres pg_restore --list < "$tmp" > /dev/null

echo "[backup] uploading ($(wc -c < "$tmp") bytes)"
"${COMPOSE[@]}" run --rm -T --no-deps migrate python scripts/backup_store.py upload "$name" < "$tmp"
echo "[backup] done: backups/$name"
