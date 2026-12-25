# Runbook

How to run the API on one server. Every command below is meant to be run from the repository root on the server. Where a step was only tried against the local stand-in (MinIO instead of R2, `localhost` instead of a real domain), it says so. Items marked **not run** were written from the tools' documentation, not executed.

**What was and was not exercised for B8** (details in the sections): the production compose stack, deploy, rollback, smoke test, metrics, alert rules, backup and restore were run locally on a Mac with Docker Desktop. Nothing was run against a real server, a real domain (so no real certificate was issued; Caddy used its internal CA for `localhost`), Cloudflare R2 (MinIO stood in), a real Gemini key, or a real alert receiver.

## Layout

`docker-compose.prod.yml` (dev keeps `docker-compose.yml`):

| Service | Command | Notes |
| --- | --- | --- |
| `caddy` | Caddy 2 | Public 80/443, automatic HTTPS, `request_body max_size 21MB`, no buffering for `/v1/jobs/*/events`. Fixed IP in the compose network |
| `api` | `gunicorn "app.main:create_app()" -k uvicorn.workers.UvicornWorker -w 2 --forwarded-allow-ips=<Caddy IP>` | Port 8000 inside the network only |
| `worker-ai` | `celery worker -Q ai -P threads -c 8` | Threads pool: Celery time limits do not apply, the stuck-job sweep covers a hung call |
| `worker-vector` | `celery worker -Q vector -P prefork -c ${VECTOR_CONCURRENCY} --max-tasks-per-child 50` | Set `VECTOR_CONCURRENCY` to the core count |
| `worker-maint` | `celery worker -Q maintenance -c 1` | Also answers the `/readyz` worker ping |
| `beat` | `celery beat` | **Exactly one.** Never scale it |
| `postgres`, `redis` | pinned images | Redis uses append-only persistence and `noeviction` (it holds the broker, limits, AI budget) |
| `migrate` | `alembic upgrade head` | One-off, run by the deploy script |
| `prometheus`, `blackbox` | profile `monitoring` | Optional |
| `minio`, `createbucket` | profile `local-r2` | Local stand-in for R2. Never on a real server |

The single-server stack started from `docker-compose.yml` (what the GitHub deploy runs) differs: one `worker` serves `ai,maintenance` and runs beat inside it (`celery worker -B`), so there is no `beat` container; never run a second `worker`. The deploy uses `--remove-orphans` so a removed service does not keep running.

Settings live in `.env.prod` (copy `.env.example`; never commit it; set `ENV=production`, `SITE_ADDRESS`, `POSTGRES_PASSWORD`, real `R2_*`, `GEMINI_API_KEY` or `AI_ENABLED=false`, `CORS_ORIGINS=<web app origin>`). `ENV_FILE=<path>` selects another file.

Third-party images are pinned by tag and digest, taken from `docker image inspect` on the machine that pulled them. App images are `flat2vector-api:<TAG>`; set `REGISTRY=ghcr.io/you/` (trailing slash) in the environment when the images live in a registry.

## Deploy

```bash
make deploy TAG=2026-12-14
```

`scripts/deploy.sh` does: pull the app image (only when `REGISTRY` is set) -> start postgres and redis -> `alembic upgrade head` -> recreate every service on the new tag -> wait for the API health check -> run `scripts/smoke_test.py` (`/readyz`, an upload, a tiny vector job, the SVG redirect) against `https://$SITE_ADDRESS`. It records the tag in `.deploy/current-tag` and the one before it in `.deploy/previous-tag`. If the smoke test fails the script exits non-zero and prints the rollback command.

Build and tag the image first (here, locally; in production push it to a registry): `docker build -f docker/Dockerfile -t flat2vector-api:2026-12-14 .`

Run locally against the stand-in: `ENV_FILE=<env file with MinIO settings> PROFILES="local-r2 monitoring" SMOKE_FLAGS=--insecure make deploy TAG=<tag>`.

Measured locally (warm images, existing volumes, MinIO, Mac with Docker Desktop): a deploy of a new tag took 50 s and 72 s including the smoke test (the 72 s run had a 68-job backlog in front of the smoke job). Image size reported by Docker: 1.1 GB. First-ever start (cold volumes, images already pulled) was about 50 s.

**Migrations are expand-only**: a release may add tables or nullable columns but must not drop or rename anything the previous release reads, so the previous image keeps working on the new schema. That is what makes the rollback below safe without a down-migration.

## Roll back

```bash
make rollback TAG=<previous tag>      # `cat .deploy/previous-tag`
```

Same as deploy but no pull and **no migration**; it restarts every service on the old image and runs the smoke test. Needs the old image to still be on the host (keep the last two tags).

## Rotate keys

Both keys are read from `.env.prod` when a container is created. After editing the file run `make deploy TAG=<current tag>` (**not run**: recreating containers after an env-file change is standard Compose behaviour but was not exercised here), then watch `/readyz` and the smoke test.

- **R2:** create a new API token in the Cloudflare dashboard, put the new `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` into `.env.prod`, redeploy, check `/readyz` (`storage: up`) and an upload, then delete the old token. Signed file links already handed out stop working when the old key is deleted (they are valid for 15 minutes).
- **Gemini:** replace `GEMINI_API_KEY`, redeploy. `ENV=production` refuses to start with `AI_ENABLED=true` and no key. To turn AI off meanwhile: `AI_ENABLED=false` and redeploy (sketch-jobs then answer `503 ai_disabled`).
- `IP_HASH_SECRET`: rotating it resets everyone's rate-limit identity; fine to do, nothing is stored under it that matters.

## Raise limits or the AI cap

The per-IP limits and the daily AI cap are settings: `RATE_LIMIT_UPLOADS_PER_HOUR`, `RATE_LIMIT_VECTOR_JOBS_PER_HOUR`, `RATE_LIMIT_SKETCH_JOBS_PER_DAY`, `RATE_LIMIT_READS_PER_MINUTE`, `AI_DAILY_BUDGET_USD`, `AI_COST_PER_IMAGE_USD`. Edit `.env.prod`, redeploy. The AI cap counts today's (UTC) spend in Redis; raising the setting takes effect immediately for new requests, today's already-spent amount is kept. To see today's numbers: `ai_budget_remaining_usd` / `ai_budget_cap_usd` in the API's `/metrics` (below), or `docker compose -f docker-compose.prod.yml exec redis redis-cli hgetall ai:budget:$(date -u +%F)` (values are micro-dollars).

A load test from a single machine needs the limits raised (all requests share one IP); the local runs below used 100000.

## Find the logs for a request id

Every response has `X-Request-Id` and every log line of that request, including the worker's lines for the job it started, carries it as `request_id`.

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod logs --no-log-prefix api worker-ai worker-vector worker-maint beat | grep req_Ch1k6s8XNPWgCJFRFi7rDx
```

Logs are JSON, so `jq -c 'select(.request_id=="req_...")'` works on the same stream. For a job: grep its `job_...` id (field `job_id`). Logs stay in Docker's json-file logs on the host; there is no log shipping.

## Diagnosing a failed vector job

1. `GET /v1/jobs/{id}` and read `error.code` and `error.stage` (the step the job was in). The API never has the technical detail.
2. Find the worker's lines for the job (the `job_id` is on every line):

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod logs --no-log-prefix worker-vector | grep job_XXXX
```

Look for `job_failed` / `job_failed_unexpectedly` (`code`, `stage`, `progress`, traceback), `vectorizer_start_failed` (`reason`: `script_missing`, `workspace`, `spawn`), `vectorizer_failed` (`returncode`, `signal`, `last_stage`, `stderr_tail`, `stdout_tail`), `vectorizer_timeout`, `source_download_failed`, `result_upload_failed` and `export_failed`.

| `error.code` | `error.stage` | Likely cause | Log line |
| --- | --- | --- | --- |
| `storage_unavailable` | `loading_source` | R2 read fails (credentials, endpoint, bucket, network) | `source_download_failed` + exception |
| `source_not_found` | `loading_source` | Source expired or object gone | `job_failed` |
| `vectorizer_unavailable` | `starting_vectorizer` | `/tmp` not writable or full; script missing (`VECTORIZER_SCRIPT`); interpreter cannot be spawned | `vectorizer_start_failed reason=workspace` / `script_missing` / `spawn` |
| `vectorize_failed` | `starting_vectorizer` | The script died before its first step: usually an import error (cv2, numpy, skimage) | `vectorizer_failed`, `ImportError` in `stderr_tail` |
| `vectorize_failed` | `ink` ... `writing` | The script crashed in that step | `vectorizer_failed returncode=... last_stage=...` |
| `vectorizer_out_of_memory` | `ink` ... `writing` (usually `stitching`) | The script was killed with SIGKILL from outside: the kernel OOM killer. Confirm with `dmesg -T \| grep -i "killed process"` (python, uid 10001). Free memory or add swap | `vectorizer_failed returncode=-9 signal=9` |
| `vectorize_timeout` | the step it was in | Slower than 300 s | `vectorizer_timeout last_stage=...` |
| `export_failed` | `exporting` | libcairo or poppler problem | `export_failed format=...` |
| `storage_unavailable` | `saving_files` | R2 write fails | `result_upload_failed format=... storage_key=...` |
| `worker_lost` / `worker_timeout` | last stage saved (up to 1 s old) | Worker died or hit the hard limit | none from the runner |

## Drain a worker

A Celery warm shutdown stops taking new tasks and finishes the running ones; the compose file gives each worker a stop grace period long enough for its longest task (vector 200 s, ai 300 s, maintenance 60 s).

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod stop worker-vector   # waits for running jobs, then exits
# ... maintenance ...
docker compose -f docker-compose.prod.yml --env-file .env.prod start worker-vector
```

While it is stopped, new vector jobs wait in the Redis `vector` queue (visible as `celery_queue_length{queue="vector"}`); they run when it starts. Verified locally: with the vector worker stopped, 68 queued jobs sat in the queue, the `VectorQueueBacklog` alert fired, and all 68 succeeded after the worker came back. A worker that is killed instead of drained loses its running job's lease: it is retried after about 6 minutes (`CELERY_VISIBILITY_TIMEOUT_S`) or failed by the stuck-job sweep.

## Metrics

Each service exposes its own `/metrics` on `METRICS_PORT` (9100) inside the compose network: `api` (request metrics, `ai_budget_*`, `celery_queue_length`) and the three workers. **Not published to the host and not proxied by Caddy**; checked locally: `curl https://localhost/metrics` is 404 and `localhost:9100` refuses.

Workers are separate processes, so counters use `prometheus_client` multiprocess mode: every process writes to files in `/tmp/prom` (a tmpfs, emptied when the service starts) and the service's metrics server merges them. Prometheus scrapes all four services and the rules sum across them. Read one directly:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec worker-vector python -c "import urllib.request;print(urllib.request.urlopen('http://localhost:9100/metrics').read().decode())" | grep -E "^(jobs_total|job_duration_seconds_count)"
```

| Metric | Written by | Meaning |
| --- | --- | --- |
| `jobs_total{type,status}` | API (cancel), vector/ai/maintenance workers (finish, sweep) | Jobs that reached `succeeded`, `failed` or `canceled` |
| `job_duration_seconds{type}` | same | Start to terminal status (jobs that never started have no duration) |
| `gemini_calls_total{outcome}` | ai worker | Every generator call: `ok`, `ai_refused`, `ai_unavailable`, `ai_timeout`, `ai_request_rejected`, `error` (also counts the built-in fake generator when no key is set) |
| `ai_budget_remaining_usd`, `ai_budget_cap_usd` | API, read from Redis when scraped | Today's budget left |
| `celery_queue_length{queue}` | API, `LLEN` of the broker lists when scraped | Waiting tasks |
| `http_requests_total`, `http_request_duration_seconds` | API | `prometheus-fastapi-instrumentator` defaults, per route template |

Series start at 0 so `increase()` sees the first job.

## Alerts

`docker/prometheus/alerts.yml` (four rules), unit-tested by `docker/prometheus/alerts_test.yml`. Check both with `make check-infra` (runs the pinned Prometheus image's `promtool check config` and `promtool test rules`, plus `caddy validate`).

| Alert | Expression idea | For |
| --- | --- | --- |
| `JobFailureRateHigh` | failed / (succeeded + failed) over 15 min > 10%, and at least 5 jobs ended | 5 min |
| `AiBudgetNearlyUsed` | used share of today's cap > 80% | 1 min |
| `ReadyzFailing` | blackbox probe of `/readyz` not 2xx | 2 min |
| `VectorQueueBacklog` | `celery_queue_length{queue="vector"}` > 50 | 2 min |

Start Prometheus with the `monitoring` profile (UI on `127.0.0.1:9090` only; use an SSH tunnel). **No Alertmanager or receiver is configured**: the rules fire inside Prometheus (see `/alerts`) but nothing sends an email or a message. Adding that needs a real receiver and is not done. Sentry is optional: set `SENTRY_DSN` and redeploy (no-op when empty; the SDK start-up is unit tested, no event was sent to Sentry).

Verified locally with the stack above: all four rules loaded; with storage down `ReadyzFailing` fired about 2 minutes after the first failed probe; with 68 jobs queued behind a stopped worker `VectorQueueBacklog` fired; 25 jobs forced to fail (MinIO stopped while the vector worker ran) took `JobFailureRateHigh` through pending (17:14:47 UTC) to firing (17:19:47 UTC), with the expression at 0.288. The AI-budget alert was only tested with `promtool test rules` and with the gauge values (see the change notes), not by overspending a real budget.

## Backups

Nightly `pg_dump` (custom format) into the bucket under `backups/`, kept 14 days by a bucket lifecycle rule.

1. Apply the rules once per bucket (and again whenever you change the retention): `docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm --no-deps migrate python scripts/apply_lifecycle.py` (`--days 2` for app data, `--backup-days 14`). This sets one rule per data prefix (`uploads/`, `results/`, `sketches/`: 2 days) and one for `backups/` (14 days). **There is deliberately no bucket-wide rule**, otherwise the 2-day backstop would delete the backups. A new top-level key prefix in the app needs adding to `DATA_PREFIXES` in `app/shared/storage/lifecycle.py`.
2. Schedule `TAG=<running tag> scripts/backup_postgres.sh` nightly, for example in the server's crontab: `0 3 * * * cd /srv/flat2vector && TAG=$(cat .deploy/current-tag) scripts/backup_postgres.sh >> backups.log 2>&1`. The script dumps, checks the archive with `pg_restore --list`, uploads through `scripts/backup_store.py` and refuses an empty file. Run once locally: 19,760 bytes for a database with 108 jobs, 4 s.
3. List: `docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm -T --no-deps migrate python scripts/backup_store.py list`.

### Restore (tested locally into a scratch database)

```bash
C="docker compose -f docker-compose.prod.yml --env-file .env.prod"
NAME=flat2vector-2026-12-14T1747Z.dump                      # from the list above
$C exec -T postgres psql -U app -d postgres -c "CREATE DATABASE restore_check"
$C run --rm -T --no-deps migrate python scripts/backup_store.py download "$NAME" > /tmp/restore.dump
$C exec -T postgres pg_restore -U app -d restore_check --no-owner --exit-on-error < /tmp/restore.dump
$C exec -T postgres psql -U app -d restore_check -At -c "select count(*) from jobs; select version_num from alembic_version"
$C exec -T postgres psql -U app -d postgres -c "DROP DATABASE restore_check"
```

Local result: the restored scratch database had the same counts as the live one (108 jobs, 108 uploads, Alembic revision `0005`). That was against MinIO, not R2. To restore for real: stop `api` and the workers, drop and recreate the `flat2vector` database (or restore into a new database and point `DATABASE_URL` at it), run the `pg_restore`, start the stack. Files in the bucket are not part of the dump (they expire after 24 h anyway).

## Load test

```bash
uv sync                                 # locust is a dev-only dependency
INSECURE_TLS=1 DOWNLOAD_CONNECT_TO=minio:9000=127.0.0.1:9010 \
  make load-test HOST=https://localhost USERS=20 RUN=3m
```

`tests/load/locustfile.py`: each user uploads a 320x320 sketch, creates a vector job, follows the SSE stream to its last event, asks for the SVG (302) and, with `DOWNLOAD_CONNECT_TO`, fetches it from MinIO. A `/healthz` probe user runs alongside. At the end it prints the job count (created / ended / lost) and the p95 of `POST /v1/vector-jobs` and `GET /healthz`, and exits non-zero on a missed target. For the open-stream case stop `worker-vector`, run with `SSE_HOLDERS_WEIGHT=<n> VECTOR_USERS_WEIGHT=0` (jobs stay queued so the streams stay open), then start the worker again. Results of the local runs are in the change notes and the final report; the guide's 50-user target was not run.
