# Flat to Vector — API Reference

What the API does **today**, as built. `docs/design.md` describes the target design; this file describes what is merged on `master`. It is updated in the same commit as any endpoint change.

- **Base URL (local):** `http://localhost:8002`
- **Interactive docs:** `http://localhost:8002/docs` (Swagger), schema at `/openapi.json`. Both are **off when `ENV=production`** (404); the schema is committed as `docs/openapi.json` (regenerate with `make openapi`, a test fails when it is stale) for generating the web app's TypeScript client
- **Last updated:** slice B8 (tag `b8`) plus the `R2_PUBLIC_ENDPOINT` setting, vector-job step reporting and longer vector time limits (post-B8), the job list `GET /v1/jobs` (post-B8) the operator list `GET /v1/admin/jobs` (post-B8, admin jobs) and the `vectorizer_out_of_memory` job error (post-B8, memory)

| Method | Path | Purpose | Since |
| --- | --- | --- | --- |
| GET | `/healthz` | Liveness: the process is up | B0 |
| GET | `/readyz` | Readiness: every dependency answers | B0 |
| POST | `/v1/uploads` | Upload a JPG/PNG image | B1 |
| GET | `/v1/uploads/{upload_id}` | Fetch an upload's details | B1 |
| GET | `/v1/config` | Option defaults and allowed values for the UI | B4 |
| POST | `/v1/sketch-jobs` | Start AI flat sketches from a garment photo | B5 |
| GET | `/v1/sketch-options/{option_id}` | One AI sketch with its image link | B5 |
| POST | `/v1/vector-jobs` | Start converting an upload or an AI sketch option to SVG, PDF, EPS, PNG and ZIP | B2 |
| GET | `/v1/jobs` | List this client's jobs: running ones and history (last 24 h) | post-B8 |
| GET | `/v1/admin/jobs` | Operator view: every client's jobs (needs `ADMIN_API_KEY`; 404 when unset) | post-B8 |
| GET | `/v1/jobs/{job_id}` | Poll a job's status and result | B2 |
| GET | `/v1/jobs/{job_id}/files/{format}` | Download a finished job's file | B2 |
| GET | `/v1/jobs/{job_id}/events` | Live job progress (Server-Sent Events) | B3 |
| POST | `/v1/jobs/{job_id}/cancel` | Cancel a queued or running job | B7 |

## Conventions

**Request id.** Send `X-Request-Id` to trace a request; it must match `^[A-Za-z0-9._:-]{1,128}$`. If it is missing or invalid, the API generates one (`req_…`). Every response returns it in `X-Request-Id`, and every log line for that request carries it as `request_id`.

**Errors.** Every error is `application/problem+json`:

```json
{
  "type": "https://flat2vector.app/errors/not_found",
  "title": "Not found",
  "status": 404,
  "code": "not_found",
  "detail": "Upload not found",
  "request_id": "req_nvK9zjbESqYJkqLdL6ZLr8"
}
```

`code` is stable; clients should branch on it, not on `detail`.

| Status | `code` | When |
| --- | --- | --- |
| 400 | `invalid_cursor` | `GET /v1/jobs` got a `cursor` it cannot decode. Start again without it |
| 400 | `invalid_image` | Empty file, file can't be decoded, wrong dimensions, too many pixels |
| 401 | `unauthorized` | `GET /v1/admin/jobs` with a missing or wrong `Authorization: Bearer` key; carries `WWW-Authenticate: Bearer` |
| 404 | `not_found` | Unknown or expired resource; also `GET /v1/admin/jobs` while `ADMIN_API_KEY` is unset |
| 409 | `invalid_state` | Files requested before the job succeeded, or cancel of a job that already finished |
| 409 | `idempotency_conflict` | An `Idempotency-Key` was reused with a different request, on the other job endpoint, or after its job expired |
| 413 | `file_too_large` | File over 20 MB, or request body over 21 MB |
| 415 | `unsupported_media_type` | File bytes are not JPG or PNG |
| 422 | `validation_error` | Missing or invalid request field, query parameter, `Idempotency-Key` or `X-Client-Id` header; the body adds `errors: [{loc, msg, type}]` |
| 429 | `rate_limited` | Too many requests from this IP; carries `Retry-After` |
| 500 | `internal_error` | Unexpected server error (details only in the logs) |
| 503 | `service_unavailable` | `/readyz` when a dependency is down; `POST /v1/sketch-jobs` when the AI budget store is unreachable |
| 503 | `ai_budget_exhausted` | Today's AI budget is used up; carries `Retry-After` (seconds until 00:00 UTC) |
| 503 | `ai_disabled` | AI sketches are turned off on this server (`AI_ENABLED`) |

**Security headers.** Every response (success, error, redirect, preflight, SSE) carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Content-Security-Policy: default-src 'none'`; a header the endpoint already set is kept. Only the dev-only `/docs` and `/redoc` pages omit the CSP (Swagger UI needs scripts). A real response through Caddy (`curl -ski https://localhost/v1/config`, production settings):

```
HTTP/2 200
content-security-policy: default-src 'none'
content-type: application/json
referrer-policy: no-referrer
via: 1.1 Caddy
x-content-type-options: nosniff
x-request-id: req_Ch1k6s8XNPWgCJFRFi7rDx
```

**Not part of the API: `/metrics`.** Prometheus metrics are served on a separate internal port (`METRICS_PORT`, default 9100) of the API container and of each worker; that port is not published and Caddy only proxies the API port, so `/metrics` on the public host answers `404`. It is not in `docs/openapi.json`. Settings added in B8: `SENTRY_DSN` (empty = off), `METRICS_PORT`; with `ENV=production`, `CORS_ORIGINS` may not contain `*`.

**CORS.** Origins from the `CORS_ORIGINS` setting; methods `GET`, `POST`; exposed headers `X-Request-Id`, `Location`, `Retry-After`, `RateLimit-Limit`, `RateLimit-Remaining`.

**Rate limits.** Every client IP gets sliding-window limits (the window moves with each request; it is not reset on the hour). The IP is the socket peer; `X-Forwarded-For` is only honoured when the connection comes from a proxy listed in `FORWARDED_ALLOW_IPS`. A request that is refused with `429 rate_limited` carries `Retry-After` (seconds) and is not counted; replays of an `Idempotency-Key` are not counted either.

| Bucket | Routes | Limit | Setting |
| --- | --- | --- | --- |
| uploads | `POST /v1/uploads` | 30 per hour | `RATE_LIMIT_UPLOADS_PER_HOUR` |
| sketch jobs | `POST /v1/sketch-jobs` | 5 per day | `RATE_LIMIT_SKETCH_JOBS_PER_DAY` |
| vector jobs | `POST /v1/vector-jobs` | 30 per hour | `RATE_LIMIT_VECTOR_JOBS_PER_HOUR` |
| reads | `GET /v1/jobs`, `GET /v1/jobs/{id}`, `/v1/jobs/{id}/events`, `/v1/jobs/{id}/files/{format}`, `POST /v1/jobs/{id}/cancel`, `/v1/uploads/{id}`, `/v1/sketch-options/{id}` | 120 per minute (shared) | `RATE_LIMIT_READS_PER_MINUTE` |

`/healthz`, `/readyz` and `/v1/config` are not limited. Every response to a request that was checked against a limit (any status) carries `RateLimit-Limit` (the limit) and `RateLimit-Remaining` (what is left after this request). A `404` after the limit check still counts as a request. If the limit store (Redis) is down the API lets the request through and sends no `RateLimit-*` headers.

**Idempotency.** `POST /v1/sketch-jobs` and `POST /v1/vector-jobs` accept an optional `Idempotency-Key` header: 1 to 64 visible ASCII characters (no spaces; anything else is `422`). Keys are scoped to the client IP and shared by both endpoints. Sending the same key with the same request returns the same job (`202`, same `id` and `Location`, its current state) without creating a job, spending a rate-limit slot or AI budget, or sending `RateLimit-*` headers. The request is compared after validation, so an omitted field equals its explicit default; a different body, a different endpoint, or a different order of `styles` is `409 idempotency_conflict`. A key lives as long as its job (`FILE_TTL_HOURS`, 24 h); after that it is `409` too, until it is reused with a fresh key. `POST /v1/uploads` takes no key.

**Client id.** There are no accounts, so a job list belongs to an anonymous client id. The web app generates it once per browser (`crypto.randomUUID()`, or 16 or more random bytes as base64url), keeps it in `localStorage` and sends it in the `X-Client-Id` header on `POST /v1/vector-jobs`, `POST /v1/sketch-jobs` and `GET /v1/jobs`. Format: 22 to 64 characters from `A-Z a-z 0-9 _ -` (a UUID with its dashes is 36 characters and fits). It is a secret: anyone who has it can list that client's jobs, the same trust model as job ids. It is per browser: clearing site data or using another device starts an empty list (the jobs still work by id). On the two create endpoints it is optional; a job created without it works as before but never appears in any list. A malformed value is `422 validation_error` with `loc: ["header", "X-Client-Id"]` and no job is created. `GET /v1/jobs` requires it. The server stores only an HMAC of it, never the value, and never logs it. It is not part of the idempotency check: a replay returns the first job and never changes its owner. See also [`api-jobs-history.md`](api-jobs-history.md).

**Times** are UTC, ISO 8601 with a `Z` suffix (`2026-12-11T11:55:47Z`).

---

## GET /healthz

Liveness check. No dependencies are called.

```bash
curl -i localhost:8002/healthz
```

**200**

```json
{ "status": "ok" }
```

## GET /readyz

Checks `database` (`SELECT 1`), `redis` (`PING`), `storage` (bucket exists, or local directory writable) and `worker` (a Celery `ping` round trip) in parallel, 2 s each. Each check is `"up"` or `"down"`.

```bash
curl -i localhost:8002/readyz
```

**200** — all up

```json
{ "status": "ok", "checks": { "database": "up", "redis": "up", "storage": "up", "worker": "up" } }
```

**503** — at least one down (`application/problem+json`)

```json
{
  "type": "https://flat2vector.app/errors/service_unavailable",
  "title": "Service unavailable",
  "status": 503,
  "code": "service_unavailable",
  "detail": "Unavailable dependencies: database",
  "request_id": "req_…",
  "checks": { "database": "down", "redis": "up", "storage": "up", "worker": "up" }
}
```

---

## POST /v1/uploads

Uploads a garment image. The image is validated from its bytes, rotated per EXIF, stripped of metadata, re-encoded and stored with a 512 px WebP preview. A heuristic classifier reports what the image looks like.

**Request** — `multipart/form-data`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | file | yes | JPG or PNG, checked by magic bytes (the extension is ignored) |
| `declared_kind` | string | yes | What the user says they are uploading: `flat_sketch` (already a flat 2D sketch → trace to vector) or `photo` (start from scratch → AI flat sketch first, then vector) |

**Limits** (checked in this order): ≤ 20 MB → JPG/PNG → decodes fully → each side 256–8000 px → ≤ 40 megapixels. The whole request body is capped at 21 MB.

```bash
curl -s -F file=@jacket_1.jpeg -F declared_kind=flat_sketch localhost:8002/v1/uploads
```

**201**

```json
{
  "id": "upl_as0OYb1H5mi5Lo3QcmLoDn",
  "filename": "jacket_1.jpeg",
  "content_type": "image/jpeg",
  "size_bytes": 126661,
  "width": 1376,
  "height": 768,
  "declared_kind": "flat_sketch",
  "detected_kind": "flat_sketch",
  "kind_confidence": 0.99,
  "suggested_flow": "vector",
  "preview_url": "http://minio:9000/flat2vector/uploads/upl_…/preview.webp?X-Amz-…",
  "expires_at": "2026-12-11T11:55:47Z"
}
```

| Field | Meaning |
| --- | --- |
| `id` | `upl_` + 22 characters |
| `content_type` | `image/jpeg` or `image/png` |
| `size_bytes` | Size of the file as uploaded |
| `width`, `height` | Pixels, after EXIF rotation |
| `declared_kind` | Echo of the request field |
| `detected_kind` | Classifier's view: `flat_sketch`, `photo`, or `unknown` (confidence < 0.55). Information only |
| `kind_confidence` | 0.00–1.00, how sure the classifier is |
| `suggested_flow` | Decided by `declared_kind` only: `flat_sketch` → `vector`, `photo` → `sketch`. Never null |
| `preview_url` | Signed link to the WebP preview, valid 15 minutes |
| `expires_at` | When the upload and its files are deleted (`FILE_TTL_HOURS`, default 24 h) |

**Rate limit:** 30 uploads per hour per IP (`RateLimit-*` headers on every response; 429 `rate_limited` when used up).

**Errors:** 400 `invalid_image`, 413 `file_too_large`, 415 `unsupported_media_type`, 422 `validation_error` (missing `file`, or `declared_kind` missing / not one of the two values), 429 `rate_limited`.

> **Signed links and `R2_PUBLIC_ENDPOINT`:** every signed link (`preview_url`, sketch `image_url`, the `files/{format}` redirect) uses the host in `R2_PUBLIC_ENDPOINT` when it is set, e.g. `http://localhost:9000` (the dev compose publishes MinIO on port 9000). The link must be openable by whoever follows it, so set it to an address the browser or frontend can reach. Unset, links use `R2_ENDPOINT` (`minio:9000` in the dev compose, which only resolves inside Docker); with real R2 no setting is needed.

## GET /v1/uploads/{upload_id}

Returns the same body as the `201` above, with a freshly signed `preview_url`.

```bash
curl -s localhost:8002/v1/uploads/upl_as0OYb1H5mi5Lo3QcmLoDn
```

**200** — the upload. **404** `not_found` — unknown id, malformed id, or expired upload. **429** `rate_limited` — more than 120 reads a minute.

---

## Jobs

Work runs in the background as **jobs**. There are two types: `sketch` (AI flat sketches from a photo, `POST /v1/sketch-jobs`) and `vector` (conversion to SVG and the other formats, `POST /v1/vector-jobs`). Creating one returns `202` straight away. Follow it live with `GET /v1/jobs/{job_id}/events` (SSE), or poll `GET /v1/jobs/{job_id}` until `status` is terminal, then download the file (vector jobs) or fetch the sketches (sketch jobs).

A vector conversion runs the project's `sketch2vector_v3.py`; a sketch job asks Google Gemini for the drawings. Which settings it uses and which files it produces is chosen with the optional `options` of `POST /v1/vector-jobs`.

**Status**

| `status` | Meaning | Can become |
| --- | --- | --- |
| `queued` | Waiting for a worker | `running`, `canceled` |
| `running` | A worker is converting | `succeeded`, `failed`, `canceled`, `queued` (worker lost, retried once) |
| `succeeded` | Done; `result.files` lists the downloads | — (terminal) |
| `failed` | Done; `error` says why | — (terminal) |
| `canceled` | Stopped by `POST /v1/jobs/{job_id}/cancel` | — (terminal) |

**Progress.** A job reports a `stage` and a `progress` (0–100). The stage list for vector jobs is in the events section below. `GET /v1/jobs/{job_id}` shows the latest stage and progress saved to the database (saved at most once a second while running); the events stream is the live view.

**Job failures are not HTTP errors.** `GET /v1/jobs/{job_id}` still returns `200`; the job has `status: "failed"` and an `error`:

```json
{ "code": "vectorize_failed", "detail": "The vectoriser failed on this image.", "stage": "curves" }
```

`stage` is the step the job was in when it failed (same values as the stage tables below; `null` if the job failed before any stage was saved). For `worker_lost` / `worker_timeout` it is the last stage saved, which can be up to a second behind. Technical detail (exit code, signal, stderr) is never in the API; it is in the worker logs, keyed by `job_id` (see `docs/runbook.md`).

| `error.code` | When |
| --- | --- |
| `source_not_found` | The upload (or, for a vector job, the sketch option) expired or its file is gone by the time the worker starts. For a sketch job: the photo is gone |
| `storage_unavailable` | The image could not be read from storage (`loading_source`) or the result files could not be written (`saving_files`); usually temporary |
| `vectorizer_unavailable` | The server could not start the vectoriser (script missing, temporary directory not writable, interpreter not startable). A server problem, not the image |
| `vectorize_failed` | The vectoriser exited with an error; `stage` says in which of its steps |
| `vectorizer_out_of_memory` | The server stopped the vectoriser because it ran out of memory (the process was killed from outside). A server problem, not the image; trying again later usually works |
| `vectorize_timeout` | The vectoriser ran longer than 300 s |
| `export_failed` | Creating the PDF, EPS, PNG or ZIP file failed |
| `unsupported_format` | The server has no exporter for a requested format (a server misconfiguration, not a client error) |
| `ai_refused` | Sketch job: every style failed because the AI would not or could not draw it (safety filter, text instead of an image, unreadable image) |
| `ai_unavailable` | Sketch job: every style failed because the AI service was unavailable (429 / 5xx / network), even after retries |
| `ai_timeout` | Sketch job: every style failed because the AI service took longer than 60 s, even after retries |
| `ai_request_rejected` | Sketch job: the AI service rejected the request (bad key, bad request); not retried |
| `sketch_failed` | Sketch job: every style failed, for different reasons |
| `worker_lost` | The worker died twice while running this job |
| `worker_timeout` | The job ran longer than its limit (vector 3 min, sketch 10 min) plus a minute, usually because its worker died |
| `internal_error` | Any other unexpected error (details only in the logs) |

**Expiry.** A job and its files expire `FILE_TTL_HOURS` (default 24 h) after it was created; after that every job endpoint returns `404`. An hourly cleanup deletes expired jobs together with their files, and expired uploads once no job uses them any more (an upload that a job created late in its life can therefore outlive its own expiry by up to a day, though it already answers `404`). A bucket rule deletes any object older than 2 days as a backstop. On a real run with `FILE_TTL_HOURS=0`, `maintenance.cleanup` removed the upload's database row and its `uploads/{id}/` files, and `GET /v1/uploads/{id}` kept answering `404 not_found`.

## POST /v1/sketch-jobs

Starts drawing flat sketches of the garment in a photo with Google Gemini: one AI image per requested style. It works for any upload, whatever its `declared_kind`.

**Client id.** Optional `X-Client-Id` header (see Conventions): with it, the job appears in `GET /v1/jobs` for that client.

**On by default** (`AI_ENABLED`, default `true`); with `AI_ENABLED=false` it answers `503 ai_disabled`. Without a `GEMINI_API_KEY` the worker draws built-in fake sketches; production refuses to start with AI on and no key. `GET /v1/config` tells a UI whether it is on.

**Limits.** 5 requests per day per IP (`RATE_LIMIT_SKETCH_JOBS_PER_DAY`), and a **daily AI budget** (`AI_DAILY_BUDGET_USD`, default 5.00, UTC day) counted in generated images at `AI_COST_PER_IMAGE_USD` (default 0.039 per image; the fake generator is charged the same price so the cap behaves the same in development). A request holds one image per requested style (3 by default) when it is accepted; when the job ends the images actually stored are charged and the rest is released. When the hold does not fit, the answer is `503 ai_budget_exhausted` with `Retry-After` set to the seconds until 00:00 UTC, and no job is created; `POST /v1/vector-jobs` keeps working. If the budget store is unreachable the answer is `503 service_unavailable` (the budget fails closed). `AI_COST_PER_IMAGE_USD=0` turns the budget off in practice.

**Idempotency.** Send `Idempotency-Key` (see Conventions) so a retried request does not start a second set of sketches or spend budget twice.

**Request** — `application/json`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `upload_id` | string | yes | An id from `POST /v1/uploads` |
| `garment_type` | string | no | `auto` (default), `polo`, `t_shirt`, `shirt`, `trousers`, `jacket`. `auto` lets the AI decide. `null` is rejected |
| `styles` | list of strings | no | 1 to 3 of `technical`, `clean`, `bold`, no duplicates. Default: all three. `null` is rejected |

Unknown fields, an empty or longer `styles` list, a duplicate or unknown style and an unknown `garment_type` are `422 validation_error`.

**What happens.** The worker downscales the photo to at most 2048 px (JPEG) and asks Gemini for one drawing per style, all at once. A style that fails with a temporary error (429, 5xx, timeout, network) is retried up to three more times, after 2, 8 and 30 seconds; a refusal or a rejected request is not retried. The job **succeeds if at least one style produced an image**; styles that did not are listed in `result.failed_styles`. It fails only when every style fails. Each image is stored as a 1024 x 1024 PNG: black lines trimmed and centred on white. The sketches expire with the job.

```bash
curl -si -X POST localhost:8002/v1/sketch-jobs -H 'Content-Type: application/json' \
     -d '{"upload_id":"upl_nYesMnlvrENrI9SmI6wvLC","garment_type":"jacket"}'
```

**202**, with `Location: /v1/jobs/job_8Ka81kmhGh8eHd3NwrRap6`

```json
{
  "id": "job_8Ka81kmhGh8eHd3NwrRap6",
  "events_url": "/v1/jobs/job_8Ka81kmhGh8eHd3NwrRap6/events",
  "type": "sketch",
  "status": "queued",
  "stage": null,
  "progress": 0,
  "created_at": "2026-12-10T19:45:59Z",
  "finished_at": null,
  "result": null,
  "error": null
}
```

**Errors:** 404 `not_found` (unknown, malformed or expired upload), 409 `idempotency_conflict`, 422 `validation_error` (also a bad `X-Client-Id`), 429 `rate_limited`, 503 `ai_disabled`, 503 `ai_budget_exhausted`, 503 `service_unavailable`.

The sixth request of the day from one IP (real capture; the first five were `202`):

```
HTTP/1.1 429 Too Many Requests
retry-after: 86400
content-type: application/problem+json
ratelimit-limit: 5
ratelimit-remaining: 0
x-request-id: req_Aq7wJpmRUT6UKlV5rx411o
```

```json
{
  "type": "https://flat2vector.app/errors/rate_limited",
  "title": "Too many sketch requests",
  "status": 429,
  "code": "rate_limited",
  "detail": "You can generate 5 sketch sets a day. Try again in 24 h.",
  "request_id": "req_Aq7wJpmRUT6UKlV5rx411o"
}
```

A server started with `AI_DAILY_BUDGET_USD=0.1` and a request for the three default styles (3 x 0.039 > 0.1):

```
HTTP/1.1 503 Service Unavailable
retry-after: 62631
content-type: application/problem+json
ratelimit-limit: 5
ratelimit-remaining: 4
x-request-id: req_OycirskitYBAoAEuAoHoBw
```

```json
{
  "type": "https://flat2vector.app/errors/ai_budget_exhausted",
  "title": "AI budget used up",
  "status": 503,
  "code": "ai_budget_exhausted",
  "detail": "Today's AI budget is used up. Try again in 17 h 24 min, after 00:00 UTC. Converting sketches to vectors still works.",
  "request_id": "req_OycirskitYBAoAEuAoHoBw"
}
```

The same server then accepted two styles (2 x 0.039 = 0.078 held) and refused a single further style (0.078 + 0.039 > 0.1). A successful request carries `RateLimit-Limit: 5` and `RateLimit-Remaining: 3`; repeating it with the same `Idempotency-Key` returns the same job with no `RateLimit-*` headers:

```
HTTP/1.1 202 Accepted
location: /v1/jobs/job_0cc2w2BcKbRMq18bZiH7HB
x-request-id: req_JBD5ksjxGZJcCwH96pzG2R
```

```json
{
  "id": "job_0cc2w2BcKbRMq18bZiH7HB",
  "events_url": "/v1/jobs/job_0cc2w2BcKbRMq18bZiH7HB/events",
  "type": "sketch",
  "status": "queued",
  "stage": null,
  "progress": 0,
  "created_at": "2026-12-11T06:36:08Z",
  "finished_at": null,
  "result": null,
  "error": null
}
```

With `AI_ENABLED=false`:

```json
{
  "type": "https://flat2vector.app/errors/ai_disabled",
  "title": "AI sketches unavailable",
  "status": 503,
  "code": "ai_disabled",
  "detail": "AI sketch generation is turned off on this server.",
  "request_id": "req_odflLO1W5expciRXsxYKwi"
}
```

> The examples for sketch jobs in this document come from the **built-in fake generator** (a drawn T-shirt outline, the same for every photo): no Gemini key was configured when they were captured. With a key set, the worker calls Gemini instead; the request and response shapes are the same.

## GET /v1/sketch-options/{option_id}

One AI sketch. Option ids come from `result.options[].id` of a succeeded sketch job; the same id can start a vector job.

```bash
curl -s localhost:8002/v1/sketch-options/opt_iapj2Lm2YF7lnHSQmg9d7g
```

**200**

```json
{
  "id": "opt_iapj2Lm2YF7lnHSQmg9d7g",
  "job_id": "job_CqIK2tNhQUa2eBlYPcrltF",
  "style": "technical",
  "image_url": "http://minio:9000/flat2vector/sketches/job_CqIK2tNhQUa2eBlYPcrltF/technical.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=minioadmin%2F20261210%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261210T194608Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=09495af7013f516bcb50a5c66099d61f975256cb839b1afe6b0a42510b4b75c3",
  "width": 1024,
  "height": 1024,
  "created_at": "2026-12-10T19:46:05Z"
}
```

`image_url` is a signed link valid for 15 minutes (it is shown inline, not as a download). **404** `not_found` — unknown or malformed id, or the sketch job has expired. **429** `rate_limited` — counts against the shared `reads` limit (120 a minute).

---

## POST /v1/vector-jobs

Starts converting an upload, or an AI sketch option, to a layered SVG and the other formats you ask for. It works for uploads declared `flat_sketch` and also for uploads declared `photo`.

**Client id.** Optional `X-Client-Id` header (see Conventions): with it, the job appears in `GET /v1/jobs` for that client.

**Request** — `application/json`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `source` | object | yes | One of the two sources below, chosen by `source.type` |
| `options` | object | no | Omit it for all defaults. `null` is rejected |

`source` is either

| `source.type` | Other field | Notes |
| --- | --- | --- |
| `"upload"` | `upload_id` (string) | An id from `POST /v1/uploads` |
| `"sketch_option"` | `sketch_option_id` (string) | An id from a sketch job's `result.options[].id` (`POST /v1/sketch-jobs`). The sketch's job must not have expired. It may still be running (other styles unfinished) |

Mixing the fields (`type: "upload"` with a `sketch_option_id`, or the other way round), a missing id and an unknown `type` are `422`.

`options` fields (all optional; `GET /v1/config` returns the defaults):

| Field | Type | Default | Script flag | Meaning |
| --- | --- | --- | --- | --- |
| `detect_stitching` | boolean | `true` | `false` → `--no-dashes` | Rebuild dashed top-stitching as dashed paths. `false`: no `Stitching` groups and no `stroke-dasharray` in the SVG |
| `separate_hardware` | boolean | `true` | `false` → `--no-details` | Zippers and buttons as their own groups (`false`: traced as plain lines, no `Zippers`/`Buttons` groups) |
| `keep_line_weights` | boolean | `false` | `true` → `--keep-widths` | Keep each line's measured width instead of one weight per layer |
| `formats` | list of strings | `["svg","pdf","eps","png","zip"]` | none (our exporters) | Files to produce: `svg`, `pdf`, `eps`, `png`, `zip`. `zip` bundles the other requested formats |

**Validation** (all `422 validation_error`): unknown fields (including `outer_line_fill`, see the changelog), a boolean sent as anything else (`"yes"`, `1`), `formats` empty, with a duplicate or with an unknown value (`"dxf"`). The order of `formats` is kept in the stored job but does not matter: files are always produced in the order svg, pdf, eps, png, zip.

```bash
curl -si -X POST localhost:8002/v1/vector-jobs -H 'Content-Type: application/json' \
     -d '{"source":{"type":"upload","upload_id":"upl_xUJvqXmk8T23MjC2UhoIIw"},"options":{"formats":["svg","pdf","eps","png","zip"]}}'
```

**202**, with `Location: /v1/jobs/job_KLIJqogysEdFmxfxzFBSWh`

```json
{
  "id": "job_KLIJqogysEdFmxfxzFBSWh",
  "events_url": "/v1/jobs/job_KLIJqogysEdFmxfxzFBSWh/events",
  "type": "vector",
  "status": "queued",
  "stage": null,
  "progress": 0,
  "created_at": "2026-12-10T19:14:04Z",
  "finished_at": null,
  "result": null,
  "error": null
}
```

A vector job from an AI sketch (real run, the sketch came from the fake generator; it succeeded):

```bash
curl -si -X POST localhost:8002/v1/vector-jobs -H 'Content-Type: application/json' \
     -d '{"source":{"type":"sketch_option","sketch_option_id":"opt_iapj2Lm2YF7lnHSQmg9d7g"},"options":{"formats":["svg"]}}'
```

**202**, with `Location: /v1/jobs/job_YfKHSz0pgdvvCNp0VAxRFe`

```json
{
  "id": "job_YfKHSz0pgdvvCNp0VAxRFe",
  "events_url": "/v1/jobs/job_YfKHSz0pgdvvCNp0VAxRFe/events",
  "type": "vector",
  "status": "queued",
  "stage": null,
  "progress": 0,
  "created_at": "2026-12-10T19:46:13Z",
  "finished_at": null,
  "result": null,
  "error": null
}
```

**Limits and idempotency.** 30 vector jobs per hour per IP (`RATE_LIMIT_VECTOR_JOBS_PER_HOUR`); the optional `Idempotency-Key` header works as described under Conventions. Real captures (`pant.jpeg` uploaded as `flat_sketch`): the first request answers `202` with `RateLimit-Limit: 30` and `RateLimit-Remaining: 29`; the same key and body again answers `202` with the same `id` and `Location` and no `RateLimit-*` headers. The same key with `"options":{"formats":["svg"]}` added:

```
HTTP/1.1 409 Conflict
content-type: application/problem+json
x-request-id: req_asXTT9n3Zn4smhrminT19X
```

```json
{
  "type": "https://flat2vector.app/errors/idempotency_conflict",
  "title": "Idempotency key reused",
  "status": 409,
  "code": "idempotency_conflict",
  "detail": "This Idempotency-Key was already used with a different request. Use a new key.",
  "request_id": "req_asXTT9n3Zn4smhrminT19X"
}
```

A key of 65 characters:

```json
{
  "type": "https://flat2vector.app/errors/validation_error",
  "title": "Validation error",
  "status": 422,
  "code": "validation_error",
  "detail": "The request is not valid.",
  "request_id": "req_L0u6ZQubilxJe6OUzf3HuS",
  "errors": [{"loc": ["header", "Idempotency-Key"], "msg": "String should have at most 64 characters", "type": "string_too_long"}]
}
```

Five parallel requests with one new key all returned the same job id and left one row in the database.

**Errors:** 404 `not_found` (unknown or expired upload; or unknown, malformed or expired sketch option, `detail: "Sketch option not found"`), 409 `idempotency_conflict`, 422 `validation_error` (for example a missing `source`, an invalid option, a bad `Idempotency-Key` or a bad `X-Client-Id`), 429 `rate_limited` (same body shape as above, title "Too many vector jobs").

## GET /v1/jobs

Lists **the calling client's** jobs (vector conversions and AI sketch jobs), newest first, with their status. It serves both "running jobs" (`?status=queued&status=running`) and the conversion history. Frontend guide with recipes: [`api-jobs-history.md`](api-jobs-history.md).

The caller is identified by the `X-Client-Id` header (see Conventions, "Client id"). Only jobs created with the same client id are listed; jobs created without one are never listed. Jobs live `FILE_TTL_HOURS` (24 h) after creation and are deleted with their files, so the history covers the last 24 hours. `GET /v1/jobs/{job_id}` is unchanged and needs no client id.

| Parameter | In | Type | Default | Notes |
| --- | --- | --- | --- | --- |
| `X-Client-Id` | header | string | required | 22 to 64 characters of `A-Za-z0-9_-`. Missing or malformed is `422` |
| `status` | query, repeatable | `queued` \| `running` \| `succeeded` \| `failed` \| `canceled` | all | `?status=queued&status=running` is the active jobs. Unknown value is `422` |
| `type` | query | `vector` \| `sketch` | both | Unknown value is `422` |
| `created_after` | query | ISO 8601 datetime **with offset** (`Z` or `+01:00`) | none | Inclusive (`created_at >= value`). No offset is `422` |
| `created_before` | query | same | none | Exclusive (`created_at < value`). If `created_after >= created_before` the answer is an empty page, not an error |
| `limit` | query | integer 1 to 100 | 20 | Anything else is `422` |
| `cursor` | query | string, up to 64 characters | none | The `next_cursor` of the previous page. Not decodable is `400 invalid_cursor` |

**Order and pages.** Jobs are ordered by `created_at` descending, then by `id` descending (`created_at` has one-second resolution, so the id breaks ties and a page never repeats or skips a job). The page has at most `limit` items. `next_cursor` is a string when more jobs follow and `null` on the last page (a last page that is exactly `limit` long also has `null`). The cursor does not contain the filters: send the same `status`, `type`, `created_after` and `created_before` again with it. A job created while you page appears at the top the next time you load the first page; it is never duplicated in later pages. A cursor stays usable after its job was deleted. Treat the cursor as an opaque string.

**200** is always returned for a valid request; an empty list is `{"items": [], "next_cursor": null}`. Each item is a summary, not the full job:

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | The job id |
| `url` | string | `/v1/jobs/{id}`: the full job (layers, accuracy, signed sketch image links) |
| `events_url` | string | `/v1/jobs/{id}/events` (live progress) |
| `type` | `"vector"` \| `"sketch"` | |
| `status` | string | `queued`, `running`, `succeeded`, `failed` or `canceled` |
| `stage` | string \| null | Current or last stage; `null` while queued |
| `progress` | integer | 0 to 100 |
| `created_at` | string | UTC, `Z` suffix |
| `started_at` | string \| null | Start of the latest attempt; `null` while queued |
| `finished_at` | string \| null | `null` until the job ends |
| `expires_at` | string | When the job and its files are deleted |
| `source` | object | `{type, upload_id, sketch_option_id}`. `type` is `upload` (a photo or sketch the user uploaded) or `sketch_option` (a vector job made from an AI sketch). `upload_id` is always the original upload; `sketch_option_id` is set only for `sketch_option` |
| `files` | object \| null | Vector job that `succeeded`: `{format: "/v1/jobs/{id}/files/{format}"}` in the order svg, pdf, eps, png, zip. These are API paths that redirect to a signed link when requested, not signed links. Otherwise `null` |
| `sketch_options` | integer \| null | Sketch job that `succeeded`: how many sketches were made. Otherwise `null`. Image links are not in the list: open `url` for them |
| `error` | object \| null | `{code, detail, stage}` when `failed`, else `null` |

### Examples (real run against the local stack)

One client id (`zGNGkOZM9emOsKKC0CqBFg`), four jobs created with it (three vector jobs, one sketch job) and one more vector job created without the header. The first page, two items (`next_cursor` is set because more jobs follow):

```bash
curl -s "localhost:8002/v1/jobs?limit=2" -H "X-Client-Id: zGNGkOZM9emOsKKC0CqBFg"
```

```json
{
  "items": [
    {
      "id": "job_ygp6e9UkNVKUNKVatrNrhd",
      "url": "/v1/jobs/job_ygp6e9UkNVKUNKVatrNrhd",
      "events_url": "/v1/jobs/job_ygp6e9UkNVKUNKVatrNrhd/events",
      "type": "vector",
      "status": "succeeded",
      "stage": "done",
      "progress": 100,
      "created_at": "2026-12-24T08:46:05Z",
      "started_at": "2026-12-24T08:46:45Z",
      "finished_at": "2026-12-24T08:47:04Z",
      "expires_at": "2026-12-25T08:46:05Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": {
        "svg": "/v1/jobs/job_ygp6e9UkNVKUNKVatrNrhd/files/svg"
      },
      "sketch_options": null,
      "error": null
    },
    {
      "id": "job_EfVwqi7Ji667ZVZJ8GCZFG",
      "url": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG",
      "events_url": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/events",
      "type": "vector",
      "status": "succeeded",
      "stage": "done",
      "progress": 100,
      "created_at": "2026-12-24T08:46:05Z",
      "started_at": "2026-12-24T08:47:04Z",
      "finished_at": "2026-12-24T08:47:25Z",
      "expires_at": "2026-12-25T08:46:05Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": {
        "svg": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/files/svg",
        "pdf": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/files/pdf",
        "eps": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/files/eps",
        "png": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/files/png",
        "zip": "/v1/jobs/job_EfVwqi7Ji667ZVZJ8GCZFG/files/zip"
      },
      "sketch_options": null,
      "error": null
    }
  ],
  "next_cursor": "MTc5ODEwMTk2NTpqb2JfRWZWd3FpN0ppNjY3WlZaSjhHQ1pGRw"
}
```

The next page, sent with the same filters and the cursor. Here the list ends, so `next_cursor` is `null`. The job created without the header is not in either page:

```bash
curl -s "localhost:8002/v1/jobs?limit=2&cursor=MTc5ODEwMTk2NTpqb2JfRWZWd3FpN0ppNjY3WlZaSjhHQ1pGRw" -H "X-Client-Id: zGNGkOZM9emOsKKC0CqBFg"
```

```json
{
  "items": [
    {
      "id": "job_CPRe6WK9tkauwIxQJiNT6l",
      "url": "/v1/jobs/job_CPRe6WK9tkauwIxQJiNT6l",
      "events_url": "/v1/jobs/job_CPRe6WK9tkauwIxQJiNT6l/events",
      "type": "sketch",
      "status": "succeeded",
      "stage": "done",
      "progress": 100,
      "created_at": "2026-12-24T08:46:05Z",
      "started_at": "2026-12-24T08:46:06Z",
      "finished_at": "2026-12-24T08:46:11Z",
      "expires_at": "2026-12-25T08:46:05Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": null,
      "sketch_options": 3,
      "error": null
    },
    {
      "id": "job_yT4m4mhfofxgqmglT7Fy87",
      "url": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87",
      "events_url": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/events",
      "type": "vector",
      "status": "succeeded",
      "stage": "done",
      "progress": 100,
      "created_at": "2026-12-24T08:45:59Z",
      "started_at": "2026-12-24T08:46:20Z",
      "finished_at": "2026-12-24T08:46:45Z",
      "expires_at": "2026-12-25T08:45:59Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": {
        "svg": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/files/svg",
        "pdf": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/files/pdf",
        "eps": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/files/eps",
        "png": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/files/png",
        "zip": "/v1/jobs/job_yT4m4mhfofxgqmglT7Fy87/files/zip"
      },
      "sketch_options": null,
      "error": null
    }
  ],
  "next_cursor": null
}
```

Running jobs: `?status=queued&status=running` while the jobs were still in progress (the real answer listed four items, a running sketch job and three queued vector jobs; this shows the running one and one queued one, the others have the same shape):

```bash
curl -si "localhost:8002/v1/jobs?status=queued&status=running" -H "X-Client-Id: zGNGkOZM9emOsKKC0CqBFg"
```

```json
{
  "items": [
    {
      "id": "job_CPRe6WK9tkauwIxQJiNT6l",
      "url": "/v1/jobs/job_CPRe6WK9tkauwIxQJiNT6l",
      "events_url": "/v1/jobs/job_CPRe6WK9tkauwIxQJiNT6l/events",
      "type": "sketch",
      "status": "running",
      "stage": "generating",
      "progress": 10,
      "created_at": "2026-12-24T08:46:05Z",
      "started_at": "2026-12-24T08:46:06Z",
      "finished_at": null,
      "expires_at": "2026-12-25T08:46:05Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": null,
      "sketch_options": null,
      "error": null
    },
    {
      "id": "job_ygp6e9UkNVKUNKVatrNrhd",
      "url": "/v1/jobs/job_ygp6e9UkNVKUNKVatrNrhd",
      "events_url": "/v1/jobs/job_ygp6e9UkNVKUNKVatrNrhd/events",
      "type": "vector",
      "status": "queued",
      "stage": null,
      "progress": 0,
      "created_at": "2026-12-24T08:46:05Z",
      "started_at": null,
      "finished_at": null,
      "expires_at": "2026-12-25T08:46:05Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_dbfIPTcSoSoHB81xOm2M1H",
        "sketch_option_id": null
      },
      "files": null,
      "sketch_options": null,
      "error": null
    }
  ],
  "next_cursor": null
}
```

A different client id gets an empty list, `200`: `{"items":[],"next_cursor":null}`.

### Errors

- **400** `invalid_cursor` (`?cursor=garbage`):

```json
{
  "type": "https://flat2vector.app/errors/invalid_cursor",
  "title": "Invalid cursor",
  "status": 400,
  "code": "invalid_cursor",
  "detail": "The cursor is not valid. Start again without it.",
  "request_id": "req_FZV5RTYzbTcJ2WNZXd5t0j"
}
```

- **422** `validation_error` for a missing `X-Client-Id` header (a malformed one has the same `loc`):

```json
{
  "type": "https://flat2vector.app/errors/validation_error",
  "title": "Validation error",
  "status": 422,
  "code": "validation_error",
  "detail": "The request is not valid.",
  "request_id": "req_YzRfvtEUvyc6cOHz8yxpd2",
  "errors": [
    {
      "loc": [
        "header",
        "X-Client-Id"
      ],
      "msg": "Field required",
      "type": "missing"
    }
  ]
}
```

- **422** `validation_error` for bad query values (`?limit=0&status=done`):

```json
{
  "type": "https://flat2vector.app/errors/validation_error",
  "title": "Validation error",
  "status": 422,
  "code": "validation_error",
  "detail": "The request is not valid.",
  "request_id": "req_45p5XWYAz4NydVSdgNULPq",
  "errors": [
    {
      "loc": [
        "query",
        "status",
        0
      ],
      "msg": "Input should be 'queued', 'running', 'succeeded', 'failed' or 'canceled'",
      "type": "literal_error"
    },
    {
      "loc": [
        "query",
        "limit"
      ],
      "msg": "Input should be greater than or equal to 1",
      "type": "greater_than_equal"
    }
  ]
}
```

- **429** `rate_limited`: counts against the shared `reads` limit (120 a minute).

**Live updates.** There is no stream for the whole list. For each active job on screen open its `events_url` (Server-Sent Events, usually one or two) and reload the first page of the list when one ends. Or poll `GET /v1/jobs?status=queued&status=running` no more often than every 5 seconds, and only while it returns items; every poll counts as one read against the 120 a minute limit.

## GET /v1/admin/jobs

The operator view: lists **every** job of every client, including jobs created without an `X-Client-Id` (and jobs from before client ids existed), newest first. Same parameters, filters, cursor pagination, sort, limits and item shape (`JobSummaryOut`) as [`GET /v1/jobs`](#get-v1jobs); expired jobs are excluded the same way, so it covers the last `FILE_TTL_HOURS` (24 h). `X-Client-Id` is not needed and is ignored. Operator guide with setup steps: [`api-jobs-history.md`](api-jobs-history.md#admin-all-jobs).

**Auth.** `Authorization: Bearer <ADMIN_API_KEY>`, compared in constant time (`hmac.compare_digest`). New setting `ADMIN_API_KEY` (optional, no default, secret): unset or empty means the endpoint is off and answers `404 not_found`; with `ENV=production` a set key must be at least 32 characters or the API does not start. Generate one with `openssl rand -hex 32`. The key is never logged. The endpoint is meant for tools such as `curl`, not for the browser app (it is not in the web app's flow and the key must never ship in frontend code). It uses the shared `reads` rate limit (120 per minute per IP), counted before the key is checked, so wrong guesses count too; while the endpoint is off nothing is counted.

Order of checks: `404` (feature off), then `429`, then `401`, then `422` / `400` for the query.

| Parameter | In | Notes |
| --- | --- | --- |
| `Authorization` | header | `Bearer <ADMIN_API_KEY>`, required |
| `status`, `type`, `created_after`, `created_before`, `limit`, `cursor` | query | Exactly as in `GET /v1/jobs` (resend the same filters with a `cursor`) |

Items carry no owner field: the client id is only stored as a hash and is not shown.

**Errors:** 401 `unauthorized` (with `WWW-Authenticate: Bearer`), 404 `not_found` (key not configured), 400 `invalid_cursor`, 422 `validation_error`, 429 `rate_limited`.

### Examples (real run against the local stack)

Three vector jobs were created, one for each of two client ids and one without `X-Client-Id`. `<ADMIN_API_KEY>` stands for the key.

```bash
curl -s "localhost:8002/v1/admin/jobs?limit=1&type=vector" -H "Authorization: Bearer <ADMIN_API_KEY>"
```

```json
{
  "items": [
    {
      "id": "job_aHVObrnVrOaRHTQaHyp1jS",
      "url": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS",
      "events_url": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/events",
      "type": "vector",
      "status": "succeeded",
      "stage": "done",
      "progress": 100,
      "created_at": "2026-12-25T05:39:31Z",
      "started_at": "2026-12-25T05:40:08Z",
      "finished_at": "2026-12-25T05:40:26Z",
      "expires_at": "2026-12-26T05:39:31Z",
      "source": {
        "type": "upload",
        "upload_id": "upl_oYkJ6XsikKw5msmtxQiMQA",
        "sketch_option_id": null
      },
      "files": {
        "svg": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/files/svg",
        "pdf": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/files/pdf",
        "eps": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/files/eps",
        "png": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/files/png",
        "zip": "/v1/jobs/job_aHVObrnVrOaRHTQaHyp1jS/files/zip"
      },
      "sketch_options": null,
      "error": null
    }
  ],
  "next_cursor": "MTc5ODE3NzE3MTpqb2JfYUhWT2JyblZyT2FSSFRRYUh5cDFqUw"
}
```

Without the key (a wrong key gives the same body), `401` with the header `www-authenticate: Bearer`:

```json
{
  "type": "https://flat2vector.app/errors/unauthorized",
  "title": "Unauthorized",
  "status": 401,
  "code": "unauthorized",
  "detail": "A valid admin API key is required.",
  "request_id": "req_uVLbGBbfgBP260HTfbzd9M"
}
```

While `ADMIN_API_KEY` is unset (same request, key header sent anyway), `404`:

```json
{
  "type": "https://flat2vector.app/errors/not_found",
  "title": "Not found",
  "status": 404,
  "code": "not_found",
  "detail": "Not found",
  "request_id": "req_Z90gmZt9cflHORbkLYA2Ws"
}
```

With no `limit`, the same call returned all three jobs, one per owner kind (two owners and one unowned), newest first.

## GET /v1/jobs/{job_id}

```bash
curl -s localhost:8002/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz
```

**200** — the queued body is shown above; this is a real job for `jacket_1.jpeg` (all five formats) once it has succeeded, 18 s after it was created:

```json
{
  "id": "job_e8zIrDllhjOfXy1EWFIYaz",
  "events_url": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events",
  "type": "vector",
  "status": "succeeded",
  "stage": "done",
  "progress": 100,
  "created_at": "2026-12-10T19:14:08Z",
  "finished_at": "2026-12-10T19:14:26Z",
  "result": {
    "files": {
      "svg": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/svg",
      "pdf": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/pdf",
      "eps": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/eps",
      "png": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/png",
      "zip": "/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/zip"
    },
    "garments": 2,
    "layers": [
      {
        "name": "Outer lines",
        "paths": 2
      },
      {
        "name": "Outlines",
        "paths": 24
      },
      {
        "name": "Seams",
        "paths": 125
      },
      {
        "name": "Fine lines",
        "paths": 59
      },
      {
        "name": "Stitching",
        "paths": 112
      },
      {
        "name": "Zippers",
        "paths": 1
      },
      {
        "name": "Buttons",
        "paths": 6
      }
    ],
    "accuracy": {
      "line_f1": 0.999
    }
  },
  "error": null
}
```

| Field | Meaning |
| --- | --- |
| `id` | `job_` + 22 characters |
| `events_url` | Path of the live progress stream for this job (`/v1/jobs/{id}/events`) |
| `type` | `vector` or `sketch` |
| `status` | See the status table above |
| `stage` | `null` while queued, then the stages in the events section (`preparing` … `done`); on a failed job, the step that failed |
| `progress` | 0–100 |
| `created_at`, `finished_at` | `finished_at` is `null` until the job is terminal |
| `result` | Only when `succeeded`; fields below |
| `error` | Only when `failed`: `{code, detail, stage}` |
| `result.files` | Each produced format (in the order svg, pdf, eps, png, zip) → its download path |
| `result.garments` | Number of garments found, or `null` (jobs stored before B4) |
| `result.layers` | List of `{name, paths}` for the layers the SVG has, in the order below; layers with no paths are left out. `null` for jobs stored before B4 |
| `result.accuracy` | `{line_f1}`: the script's own line accuracy (F1 within 1.5 px of the drawing, 0–1), or `null` if the script did not report it (and for jobs stored before B4) |

`result.layers` names and the SVG groups they count:

| `name` | Counts |
| --- | --- |
| `Outer lines` | `Garment_<n>_Outer_Line` paths (one per garment) |
| `Outlines` | `Garment_<n>_Outlines` paths |
| `Seams` | `Garment_<n>_Seams` paths |
| `Fine lines` | `Garment_<n>_Fine_Lines` paths |
| `Stitching` | `Garment_<n>_Stitching` rows (absent with `detect_stitching: false`) |
| `Fills` | `Garment_<n>_Fills` paths |
| `Zippers` | the `Zippers` group (absent with `separate_hardware: false`) |
| `Buttons` | the `Buttons` group (absent with `separate_hardware: false`) |

**404** `not_found` — unknown, malformed or expired job id. **429** `rate_limited` — counts against the shared `reads` limit. A real `200` carries `RateLimit-Limit: 120` and `RateLimit-Remaining: 119`.

### A sketch job

`type` is `sketch`. A real succeeded sketch job (three styles, from the fake generator), 1 s after it was created:

```json
{
  "id": "job_CqIK2tNhQUa2eBlYPcrltF",
  "events_url": "/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF/events",
  "type": "sketch",
  "status": "succeeded",
  "stage": "done",
  "progress": 100,
  "created_at": "2026-12-10T19:46:04Z",
  "finished_at": "2026-12-10T19:46:05Z",
  "result": {
    "options": [
      {
        "id": "opt_iapj2Lm2YF7lnHSQmg9d7g",
        "style": "technical",
        "image_url": "http://minio:9000/flat2vector/sketches/job_CqIK2tNhQUa2eBlYPcrltF/technical.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=minioadmin%2F20261210%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261210T194608Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=09495af7013f516bcb50a5c66099d61f975256cb839b1afe6b0a42510b4b75c3",
        "width": 1024,
        "height": 1024
      },
      {
        "id": "opt_ZILQzd90kBxLqgTJQjAXp5",
        "style": "clean",
        "image_url": "http://minio:9000/flat2vector/sketches/job_CqIK2tNhQUa2eBlYPcrltF/clean.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=minioadmin%2F20261210%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261210T194608Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=6fd46c6afdc769c63af00a054d79194db5c172048a0bc60ab9a6be43fd8df408",
        "width": 1024,
        "height": 1024
      },
      {
        "id": "opt_Y1meE5dwqLin7aEsGKFiDb",
        "style": "bold",
        "image_url": "http://minio:9000/flat2vector/sketches/job_CqIK2tNhQUa2eBlYPcrltF/bold.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=minioadmin%2F20261210%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261210T194608Z&X-Amz-Expires=900&X-Amz-SignedHeaders=host&X-Amz-Signature=dc0f143c9261c757e0a1b6813a651439f3f338c02a2a2203a6a9a6d71360f44d",
        "width": 1024,
        "height": 1024
      }
    ],
    "failed_styles": []
  },
  "error": null
}
```

| Field | Meaning |
| --- | --- |
| `result.options[]` | One entry per sketch that was made, in the order technical, clean, bold |
| `result.options[].id` | Sketch option id (`opt_…`); use it in `POST /v1/vector-jobs` or `GET /v1/sketch-options/{option_id}` |
| `result.options[].style` | `technical`, `clean` or `bold` |
| `result.options[].image_url` | Signed link to the 1024 x 1024 PNG, valid for 15 minutes; ask again for a fresh one |
| `result.options[].width`, `height` | Image size in pixels (1024 x 1024) |
| `result.failed_styles` | Requested styles that could not be made (`[]` when all worked), canonical order. The reason is only in the server logs |

A sketch job has no `files`: `GET /v1/jobs/{job_id}/files/{format}` answers `404` for it. If every style fails the job is `failed` with one of the `ai_*` codes or `sketch_failed`. If a worker dies mid-way, the job can stay `running` until a clean-up job exists (B7).

## GET /v1/jobs/{job_id}/files/{format}

Downloads a finished job's file. `format` is one of the formats requested in `options.formats` (all five by default).

```bash
curl -si localhost:8002/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/pdf
```

**302** to a signed link, valid 15 minutes. Following it returns the file with the `Content-Type` below and `Content-Disposition: attachment; filename="job_e8zIrDllhjOfXy1EWFIYaz.<ext>"`.

| Format | `Content-Type` | Contents |
| --- | --- | --- |
| `svg` | `image/svg+xml` | The layered SVG: one group per garment (`Garment_1`, `Garment_2`, …, each with `_Outlines`, `_Seams`, `_Stitching`, `_Fine_Lines` and, where present, `_Fills`) plus `Buttons` and `Zippers`. This is the file to edit; Illustrator shows its layers |
| `pdf` | `application/pdf` | Made from the SVG with Cairo. Editable paths, but without the layer names |
| `eps` | `application/postscript` | The same PDF converted with `pdftops -eps`. Editable paths, but without the layer names |
| `png` | `image/png` | Preview at 2× the SVG size on a white background. The longest side is capped at 4096 px (the scale drops below 2× for very large images) |
| `zip` | `application/zip` | The other requested formats plus `README.txt`; layout below |

**ZIP layout.** Flat, no folders: `<job_id>.<ext>` for each other requested format in the order svg, pdf, eps, png, then `README.txt` (file list, layer counts, garments, line accuracy). If `zip` is the only format requested, it holds `<job_id>.svg` and `README.txt`. Real `README.txt` from the job above:

```
Flat to Vector - job job_e8zIrDllhjOfXy1EWFIYaz

Files
  job_e8zIrDllhjOfXy1EWFIYaz.svg  Layered SVG - use this file for editing; Illustrator shows its layers
  job_e8zIrDllhjOfXy1EWFIYaz.pdf  PDF - editable paths, without layer names
  job_e8zIrDllhjOfXy1EWFIYaz.eps  EPS - editable paths, without layer names
  job_e8zIrDllhjOfXy1EWFIYaz.png  PNG preview

Layers
  Outer lines: 2
  Outlines: 24
  Seams: 125
  Fine lines: 59
  Stitching: 112
  Zippers: 1
  Buttons: 6

Garments: 2
Line accuracy (F1): 99.9%
```

**Errors**, checked in this order:
0. **429** `rate_limited` — the `reads` limit (checked first).
1. **404** `not_found` — unknown job.
2. **409** `invalid_state` — the job has not succeeded yet.
3. **404** `not_found` — the job has no file in that format (it was not requested).

> **Local Docker:** the redirect points at `R2_PUBLIC_ENDPOINT` (see the note under `POST /v1/uploads`), so `curl -L` works with no extra step once it is set:
> ```bash
> curl -L -o out.svg localhost:8002/v1/jobs/$JOB/files/svg
> ```

## POST /v1/jobs/{job_id}/cancel

Stops a job that is `queued` or `running`. No request body. Returns **202** with the job, now `status: "canceled"` (the same shape as `GET /v1/jobs/{job_id}`, with `finished_at` set, `result` and `error` `null`).

- **Queued:** the job never starts. If its message still reaches a worker, the worker sees a finished job and does nothing.
- **Running, vector job:** the conversion is stopped at its next stage (within about a second of the next progress line), the vectoriser process is killed and nothing is kept: `results/{job_id}/` is deleted. No `completed` event is sent.
- **Running, sketch job:** styles already being drawn are not interrupted, but their images are discarded when they come back; the sketches stored before the cancel stay readable through `GET /v1/sketch-options/{option_id}` until the job expires.
- **AI budget (sketch jobs):** a job canceled while `queued` releases the whole hold; one canceled while `running` is charged the full reservation (calls already in flight may still be billed).
- The events stream of the job ends with a `canceled` event.

Real `202` (a vector job still queued, local Docker, `pant.jpeg`):

```http
HTTP/1.1 202 Accepted
date: Mon, 14 Dec 2026 16:34:10 GMT
server: uvicorn
content-length: 255
content-type: application/json
ratelimit-limit: 120
ratelimit-remaining: 119
vary: Origin
x-request-id: req_EBNywKCP9sLp9bzUj8SCeV

{"id":"job_EJa1mSLt3TkOAANJzLuBcJ","events_url":"/v1/jobs/job_EJa1mSLt3TkOAANJzLuBcJ/events","type":"vector","status":"canceled","stage":null,"progress":0,"created_at":"2026-12-14T16:34:11Z","finished_at":"2026-12-14T16:34:11Z","result":null,"error":null}
```

Canceling a job that is running (the job was killed at the `ink` stage; the stream afterwards):

```
JOB job_0hXUFW2yUKz50W5sCEnpw6
SEEN data: {"seq":3,"type":"progress","status":"running","stage":"centre_lines","progress":15,"message":"Centre lines","job_url":"/v1/jobs/job_0hXUFW2yUKz50W5sCEnpw6"}
202 {"id":"job_0hXUFW2yUKz50W5sCEnpw6","events_url":"/v1/jobs/job_0hXUFW2yUKz50W5sCEnpw6/events","type":"vector","status":"canceled","stage":"ink","progress":5,"created_at":"2026-12-14T16:35:16Z","finished_at":"2026-12-14T16:35:17Z","result":null,"error":null}
id: 4
event: canceled
data: {"seq":4,"type":"canceled","status":"canceled","stage":"ink","progress":5,"message":null,"job_url":"/v1/jobs/job_0hXUFW2yUKz50W5sCEnpw6"}
```

**Errors**
- **409** `invalid_state` — the job already finished (`succeeded`, `failed` or `canceled`), including a second cancel:

```http
HTTP/1.1 409 Conflict
date: Mon, 14 Dec 2026 16:34:11 GMT
server: uvicorn
content-length: 214
content-type: application/problem+json
ratelimit-limit: 120
ratelimit-remaining: 118
vary: Origin
x-request-id: req_FsgRS9MIO7w7Wdpj4x0HrI

{"type":"https://flat2vector.app/errors/invalid_state","title":"Invalid state","status":409,"code":"invalid_state","detail":"Only a queued or running job can be canceled.","request_id":"req_FsgRS9MIO7w7Wdpj4x0HrI"}
```

- **404** `not_found` — unknown, malformed or expired job id.
- **429** `rate_limited` — counts against the shared `reads` limit (120 a minute).

**A failed job** (real run: `VECTORIZER_SCRIPT` on the vector worker pointed at a file that does not exist; the job stopped in the `starting_vectorizer` step):

```json
{
  "id": "job_8bLPBXtRxf27YfVVIpgTi3",
  "events_url": "/v1/jobs/job_8bLPBXtRxf27YfVVIpgTi3/events",
  "type": "vector",
  "status": "failed",
  "stage": "starting_vectorizer",
  "progress": 4,
  "created_at": "2026-12-24T05:46:04Z",
  "finished_at": "2026-12-24T05:46:04Z",
  "result": null,
  "error": {
    "code": "vectorizer_unavailable",
    "detail": "The vectoriser could not be started on the server.",
    "stage": "starting_vectorizer"
  }
}
```

The worker log for the same job has `vectorizer_start_failed reason=script_missing` and `job_failed`, both with the `job_id`.

**A job that got stuck.** If a worker dies and the job is not picked up again, a sweep that runs every 5 minutes fails any job that has been `running` longer than its limit (vector 3 min, sketch 10 min) plus one minute. The job then reads (real answer, with the job forced into a stuck state in the database):

```json
{"id":"job_hsPmf8St35nl2XNVST50lP","events_url":"/v1/jobs/job_hsPmf8St35nl2XNVST50lP/events","type":"vector","status":"failed","stage":null,"progress":0,"created_at":"2026-12-14T16:36:20Z","finished_at":"2026-12-14T16:36:22Z","result":null,"error":{"code":"worker_timeout","detail":"The job took too long and was stopped.","stage":null}}
```

and its events stream ends with `event: failed` and `"message":"The job took too long and was stopped."`.

## GET /v1/jobs/{job_id}/events

Live progress of a job as **Server-Sent Events** (`text/event-stream`). It works for any job, in any state. The stream ends by itself after the last event, so a client that is not an `EventSource` can simply read until the connection closes.

```bash
curl -N -i localhost:8002/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun/events
```

A real run for `jacket_1.jpeg` with all five formats, connected right after the job was created (the worker had not started yet, so the first event is the database snapshot with `id: 0`):

```
id: 0
event: progress
data: {"seq":0,"type":"progress","status":"queued","stage":null,"progress":0,"message":null,"job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 1
event: progress
data: {"seq":1,"type":"progress","status":"running","stage":"preparing","progress":0,"message":"Preparing","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 2
event: progress
data: {"seq":2,"type":"progress","status":"running","stage":"loading_source","progress":2,"message":"Loading the image","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 3
event: progress
data: {"seq":3,"type":"progress","status":"running","stage":"starting_vectorizer","progress":4,"message":"Starting the vectoriser","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 4
event: progress
data: {"seq":4,"type":"progress","status":"running","stage":"ink","progress":5,"message":"Ink","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 5
event: progress
data: {"seq":5,"type":"progress","status":"running","stage":"centre_lines","progress":15,"message":"Centre lines","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 6
event: progress
data: {"seq":6,"type":"progress","status":"running","stage":"stitching","progress":35,"message":"Weights, stitching, details","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 7
event: progress
data: {"seq":7,"type":"progress","status":"running","stage":"curves","progress":60,"message":"Curves","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 8
event: progress
data: {"seq":8,"type":"progress","status":"running","stage":"writing","progress":85,"message":"Writing SVG","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 9
event: progress
data: {"seq":9,"type":"progress","status":"running","stage":"exporting","progress":90,"message":"Exporting files","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 10
event: progress
data: {"seq":10,"type":"progress","status":"running","stage":"saving_files","progress":95,"message":"Saving files","job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}

id: 11
event: completed
data: {"seq":11,"type":"completed","status":"succeeded","stage":"done","progress":100,"message":null,"job_url":"/v1/jobs/job_7hrTNpJcS3sSVGRSAkeyun"}
```

After the `completed` event the server closes the connection.

**Event types** (the SSE `event:` field, repeated in `data.type`)

| `type` | Meaning | Last event? |
| --- | --- | --- |
| `progress` | The job is queued or running; `stage` and `progress` moved | no |
| `completed` | The job succeeded; download from `result.files` on the job | yes |
| `failed` | The job failed; `message` is the error detail and `stage` is the step that failed (`GET /v1/jobs/{job_id}` has the error `code`) | yes |
| `canceled` | The job was canceled with `POST /v1/jobs/{job_id}/cancel` (`message` is `null`) | yes |

**`data` fields** (single-line JSON)

| Field | Meaning |
| --- | --- |
| `seq` | Same as the SSE `id`. Increases within a job; treat it as an opaque, increasing number (it can skip) |
| `type` | See above |
| `status` | `queued`, `running`, `succeeded`, `failed` or `canceled` |
| `stage` | Current stage, or `null` before the job starts |
| `progress` | 0–100, never goes down |
| `message` | Human-readable stage label; for `failed`, the error detail; otherwise `null` |
| `job_url` | `/v1/jobs/{job_id}` |

**Stages of a vector job**

| Event | `stage` | `progress` | `message` |
| --- | --- | --- | --- |
| progress | `preparing` | 0 | Preparing |
| progress | `loading_source` | 2 | Loading the image |
| progress | `starting_vectorizer` | 4 | Starting the vectoriser |
| progress | `ink` | 5 | Ink |
| progress | `centre_lines` | 15 | Centre lines |
| progress | `stitching` | 35 | Weights, stitching, details |
| progress | `curves` | 60 | Curves |
| progress | `writing` | 85 | Writing SVG |
| progress | `exporting` | 90 | Exporting files (the vectoriser has finished; PDF, EPS, PNG and ZIP are made) |
| progress | `saving_files` | 95 | Saving files (every file is stored) |
| completed | `done` | 100 | `null` |

`done` / 100 arrives only with the `completed` event (before B4 there was also a `done` progress event). A failed job ends with a `failed` event that keeps the stage and progress it had reached. Progress events are rate limited (about 4 a second) and several quick updates of the same stage are merged, but a stage is never skipped.

**Stages of a sketch job**

A sketch job has one stage, `generating` (message "Drawing flat sketches"). It starts at 10, then moves up each time one style is finished (made or given up on) and never passes 90; `completed` / `done` / 100 comes last. Retries of a style do not produce events.

| Styles requested | `progress` values of the `generating` events | Last event |
| --- | --- | --- |
| 1 | 10, 90 | `completed` / `done` / 100 |
| 2 | 10, 50, 90 | same |
| 3 | 10, 36, 62, 88 | same |

A real run (three styles, built-in fake generator) for `job_CqIK2tNhQUa2eBlYPcrltF`; the connection was opened right after the job was created:

```
id: 0
event: progress
data: {"seq":0,"type":"progress","status":"queued","stage":null,"progress":0,"message":null,"job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}

id: 1
event: progress
data: {"seq":1,"type":"progress","status":"running","stage":"generating","progress":10,"message":"Drawing flat sketches","job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}

id: 2
event: progress
data: {"seq":2,"type":"progress","status":"running","stage":"generating","progress":36,"message":"Drawing flat sketches","job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}

id: 3
event: progress
data: {"seq":3,"type":"progress","status":"running","stage":"generating","progress":62,"message":"Drawing flat sketches","job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}

id: 4
event: progress
data: {"seq":4,"type":"progress","status":"running","stage":"generating","progress":88,"message":"Drawing flat sketches","job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}

id: 5
event: completed
data: {"seq":5,"type":"completed","status":"succeeded","stage":"done","progress":100,"message":null,"job_url":"/v1/jobs/job_CqIK2tNhQUa2eBlYPcrltF"}
```

If every style fails, the stream ends with a `failed` event that keeps `stage: "generating"` and the progress it had reached; `message` is the error detail.

**What the server sends when you connect**
- The latest event it has for the job (kept in Redis for 1 hour). If the job has already finished you get exactly one event, the terminal one, and the stream closes.
- If there is no stored event (the job is still queued, or the record expired), you get one snapshot built from the database with `id: 0`. A finished job gets its terminal event this way.
- Then live events, until a terminal one.
- A `: ping` comment line every 15 seconds of silence. Each time, the server also re-checks the database; if the job has finished it sends the terminal event and closes, so a lost update cannot leave a client waiting for ever.

**Resuming.** An `EventSource` that reconnects sends `Last-Event-ID`. Events with an id up to that value are not sent again, but a terminal event is always sent, so a reconnecting client still learns how the job ended. An empty or invalid `Last-Event-ID` is ignored.

```bash
curl -N -H 'Last-Event-ID: 2' localhost:8002/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events   # ids 3 … 8 only
curl -N -H 'Last-Event-ID: 3' localhost:8002/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events   # finished job: only id 8, completed
```

**Redis down.** There is no `503`. The stream sends the job's current state from the database and closes; for a running job the client reconnects and gets another snapshot (this is polling). If Redis fails while you are connected, the stream closes and `EventSource` reconnects with `Last-Event-ID`.

**Response headers:** `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache`, `X-Accel-Buffering: no` (so nginx does not buffer), plus `X-Request-Id`, `RateLimit-Limit` and `RateLimit-Remaining`. Opening the stream counts as one read against the shared `reads` limit (120 a minute per IP); over the limit the answer is `429 rate_limited` before anything is streamed.

**404** `not_found` (problem+json, nothing is streamed) — unknown, malformed or expired job id. **429** `rate_limited` — see above.

---

## GET /v1/config

Defaults and allowed values for the vector options and the AI sketch jobs, so a UI can build its forms without hard-coding them.

```bash
curl -s localhost:8002/v1/config
```

**200** (a real capture from a server with the default `AI_ENABLED=true`; no `RateLimit-*` headers, this route is not limited)

```json
{
  "vector_options": {
    "defaults": {
      "detect_stitching": true,
      "separate_hardware": true,
      "keep_line_weights": false,
      "formats": [
        "svg",
        "pdf",
        "eps",
        "png",
        "zip"
      ]
    },
    "formats": [
      "svg",
      "pdf",
      "eps",
      "png",
      "zip"
    ]
  },
  "sketch_jobs": {
    "enabled": true,
    "styles": [
      "technical",
      "clean",
      "bold"
    ],
    "default_styles": [
      "technical",
      "clean",
      "bold"
    ],
    "garment_types": [
      "auto",
      "polo",
      "t_shirt",
      "shirt",
      "trousers",
      "jacket"
    ],
    "default_garment_type": "auto"
  }
}
```

`sketch_jobs.enabled` is the server's `AI_ENABLED` (default `true` since B6); when it is `false`, `POST /v1/sketch-jobs` answers `503 ai_disabled`.

---

## Changelog

| Slice | Change |
| --- | --- |
| B0 | `GET /healthz`, `GET /readyz` |
| B1 | `POST /v1/uploads`, `GET /v1/uploads/{upload_id}`; `declared_kind` is a required field (deviation from `docs/design.md`, where the kind was only detected) |
| B2 | `POST /v1/vector-jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/files/{format}` (`svg` only). Deviations from `docs/design.md`: no `events_url`, `options`, `sketch_option` or `warnings` yet; `result` exposes only `files`; job error codes `source_not_found`, `vectorize_failed`, `vectorize_timeout`, `worker_lost`, `internal_error`; `/readyz` does not check the vector worker |
| B3 | `GET /v1/jobs/{job_id}/events` (SSE live progress over Redis pub/sub); `events_url` added to the job body. Deviations from `docs/design.md`: stages are the vectoriser's own (`preparing`, `ink`, `centre_lines`, `stitching`, `curves`, `writing`, `done`) rather than the design list; every event carries `seq, type, status, stage, progress, message, job_url`; a job's `stage`/`progress` in the database now follow the live progress |
| B4 | `options` on `POST /v1/vector-jobs`, formats `pdf`, `eps`, `png`, `zip` on the files endpoint, `GET /v1/config`, `result.garments`, `result.layers`, `result.accuracy`; job error codes `export_failed`, `unsupported_format`. Deviations from `docs/design.md`: `outer_line_fill` is not supported (the script has no switch for it, so sending it is a `422`); `accuracy` is `{line_f1}` read from the script's `--report` (`null` if the report line is missing); `layers` is a list of `{name, paths}` in a fixed order with empty layers left out, and `garments` is a separate field; the `done` / 100 progress event is replaced by `exporting` / 90 (`done` now only comes with `completed`); the ZIP layout is flat plus `README.txt`; PNG is capped at 4096 px on the longest side; `/v1/config` only has the vector options (no limits, garment types or styles yet) |
| B5 | `POST /v1/sketch-jobs`, `GET /v1/sketch-options/{option_id}`, sketch results on `GET /v1/jobs/{job_id}`, `source.type: "sketch_option"` on `POST /v1/vector-jobs`, `sketch_jobs` block on `GET /v1/config`; job error codes `ai_refused`, `ai_unavailable`, `ai_timeout`, `ai_request_rejected`, `sketch_failed`. **The sketch prompt (`app/features/sketch_jobs/prompts/technical_flat_v1.txt`) is a DRAFT written for this slice, not the project owner's own prompt text; it must be replaced before the sketches are judged.** The examples in this file come from the built-in fake generator because no Gemini key was configured (nothing here was produced by Gemini). Deviations from `docs/design.md`: `POST /v1/sketch-jobs` answers `503 ai_disabled` unless `AI_ENABLED=true` (off by default: there is no rate limit or AI budget until B6); `generating` is the only sketch stage (no `reading_image` / `finalizing`); `failed_styles` is a list of style names, with the per-style reason only in the logs; an AI request rejected by Gemini (bad key or request) is `ai_request_rejected` and is not retried; when every style fails with different reasons the job code is `sketch_failed`; the photo sent to Gemini is downscaled to 2048 px; `/v1/config` gains `sketch_jobs` (`enabled`, styles and garment types) |
| B6 | Per-IP rate limits (`429 rate_limited` with `Retry-After`; `RateLimit-Limit` / `RateLimit-Remaining` on every limited response), a daily AI budget (`503 ai_budget_exhausted` with `Retry-After`) and the `Idempotency-Key` header on `POST /v1/sketch-jobs` and `POST /v1/vector-jobs` (`409 idempotency_conflict`). Deviations from `docs/design.md` and the build guide: `AI_ENABLED` now defaults to `true` (with no Gemini key the worker keeps drawing fake sketches; production needs a key or `AI_ENABLED=false`); the budget is counted in generated images at `AI_COST_PER_IMAGE_USD` (also with the fake generator), reserved per requested style and settled when the job ends, instead of calls; `Retry-After` is also sent with `ai_budget_exhausted`; the `reads` limit covers every resource `GET` (`/v1/jobs/{id}`, `/events`, `/files/{format}`, `/v1/uploads/{id}`, `/v1/sketch-options/{id}`), not only the job list and events; the rate limiter fails open when Redis is down, the AI budget fails closed (`503 service_unavailable`); a reservation is only released when the job finishes, so a lost worker keeps its hold until the day ends; `ai_usage_daily` is filled hourly by a `beat` service (`maintenance.ai_usage_rollup`); no `RateLimit-Reset` / `RateLimit-Policy` headers. The examples in this file come from the built-in fake generator (no Gemini key was configured) |
| B7 | `POST /v1/jobs/{job_id}/cancel`, the `canceled` event, the `worker_timeout` job error, an hourly cleanup of expired jobs, uploads and files, and a bucket expiry rule (`scripts/apply_lifecycle.py`). Deviations from `docs/design.md` and the build guide: cancel shares the `reads` limit and answers `202` with the job; the Celery task id is the job id (no new column); `worker_timeout` limits are vector 180 s and sketch 600 s plus 60 s; `CELERY_VISIBILITY_TIMEOUT_S` (default 210 s) means a job whose worker crashed is retried after about 3.5 minutes; an upload is kept while any job still references it; the budget is charged in full when a running sketch job is canceled or swept; the examples come from the built-in fake generator and test images |
| B8 | No new endpoints. Security headers on every response, `/docs`, `/redoc` and `/openapi.json` return 404 when `ENV=production`, `docs/openapi.json` exported, internal-only `/metrics` (not part of the API), settings `SENTRY_DSN` and `METRICS_PORT`, `CORS_ORIGINS` may not be `*` in production. Behaviour of every endpoint is unchanged. The security-header example comes from a real run through Caddy (local, `localhost`, internal CA) |
| post-B8 | New setting `R2_PUBLIC_ENDPOINT`: the host used in signed links (`preview_url`, `image_url`, file redirects) so a browser can open them. The dev compose now publishes MinIO on port 9000. No endpoint or response-shape change |
| post-B8 (steps) | New vector stages `loading_source`, `starting_vectorizer` and `saving_files`; `error.stage` on every failed job; job error codes `storage_unavailable` and `vectorizer_unavailable`. Files are now stored only after every export has worked (an export failure leaves no files). No endpoint, request or database change. The cancel example's swept-job body was edited to add `"stage": null`, not recaptured; the other new examples come from a real run |
| post-B8 (limits) | Longer vector time limits for slower servers: the vectoriser may run 300 s (was 140 s) before `vectorize_timeout`; the Celery soft/hard limits are 310 s / 330 s (were 150 s / 180 s), so `worker_timeout` for a vector job is now 330 s plus 60 s; `CELERY_VISIBILITY_TIMEOUT_S` defaults to 360 s (was 210 s). The vector worker runs one job at a time by default (`VECTOR_CONCURRENCY`, default 1, was 2). No endpoint, field or error-code change |
| post-B8 (history) | `GET /v1/jobs`: the calling client's jobs, newest first, filterable by `status`, `type` and creation time, paged with `next_cursor`. Optional `X-Client-Id` header on `POST /v1/vector-jobs` and `POST /v1/sketch-jobs` (required on the list). New error code `invalid_cursor`. Migration `0006` (`jobs.client_id_hash` and an index; existing jobs have no owner and are not listed). No change to existing response shapes. History covers the 24 h job lifetime; retention is unchanged. The examples come from a real run against the local compose stack (fake sketch generator) |
| post-B8 (admin jobs) | `GET /v1/admin/jobs`: every client's jobs (unowned included), same filters, pagination and item shape as `GET /v1/jobs`, protected by `Authorization: Bearer <ADMIN_API_KEY>`. New setting `ADMIN_API_KEY` (optional; unset = endpoint answers 404; at least 32 characters when `ENV=production`) and error code `401 unauthorized` (with `WWW-Authenticate: Bearer`). Shares the `reads` rate limit. No migration: the unscoped query is a scan of the 24 h job table sorted by `created_at`, which stays small. The examples come from a real run against the local compose stack |
| post-B8 (memory) | New job error code `vectorizer_out_of_memory` (`stage` is the step it was in) for a vectoriser killed with SIGKILL from outside, which in practice is the kernel out-of-memory killer; before, it was reported as `vectorize_failed`. No endpoint, field or request change. Not captured from a real run: it needs the server to run out of memory, so it is covered by a test with a script that kills itself |
