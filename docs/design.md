# Flat to Vector — FastAPI Backend: API Design & Architecture

Dec 9, 2026 · @Fahim Islam

## Overview

The backend is one FastAPI service plus two Celery worker pools. It turns a garment image into an Illustrator-editable vector through two flows, and every slow step runs as an asynchronous job the client follows over Server-Sent Events.

| Flow | Steps the user sees | Backend jobs | Paid calls |
| --- | --- | --- | --- |
| A. Garment photo | Upload → pick 1 of 3 AI flat sketches → vector | `sketch` job (3 Gemini calls), then `vector` job | 3 Gemini image calls |
| B. Existing flat sketch | Upload → vector | `vector` job only | None |

**Scope and constraints**

- No accounts, no login, no roles. Anyone can use it; access to a result is by its unguessable id (capability URLs).
- All infrastructure is free or self-hosted: PostgreSQL, Redis and the workers run in Docker; files go to Cloudflare R2. Gemini is the only paid step, so it sits behind a per-IP limit and a daily spend cap.
- The vectoriser is the existing `sketch2vector.py`, refactored into an importable package. Its v6 output (white-filled outer lines grouped with stitching, separate Zippers and Buttons groups) is what flow B returns.
- Files are temporary: uploads and results expire after 24 hours.

**Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async) with Alembic, PostgreSQL 16, Redis 7, Celery 5, Cloudflare R2 through the S3 API, Google Gen AI SDK for Gemini.

## Architecture

The backend follows a layered, ports-and-adapters design: the API answers in milliseconds by recording a job and queueing it, and separate workers do the slow AI and vector work, reporting progress through Redis.

&#91;embedded content: backend architecture · API, stores, workers\]

Arrows inside the service point inward: the API layer calls the application layer, which uses only the domain's ports; the adapter strip is where those ports meet Postgres, R2, Redis and Celery.

**Request lifecycle (flow B)**

1. The web app sends `POST /v1/uploads`; the API validates the image, stores it in R2 and records it in Postgres.
2. `POST /v1/vector-jobs` creates a `queued` job, commits, then pushes the job id onto the Redis `vector` queue, and returns `202` within about 50 ms.
3. The web app opens `GET /v1/jobs/{id}/events`; the API subscribes to the job's Redis channel and relays events.
4. A vector worker takes the job, marks it `running`, vectorises, exports, uploads the files to R2 and publishes progress at each stage.
5. On success the worker writes the result to Postgres and publishes `completed`; the web app fetches the job and downloads files through short-lived R2 links, straight from R2.

Flow A adds one step in front: a sketch job runs on the `ai` queue, and the vector job then takes the chosen `sketch_option` as its source.

**Why this shape**

- Gemini calls take 10–30 s and vectorising takes several seconds of CPU, far too long to hold an HTTP request open.
- Separate queues let the I/O-bound AI work and the CPU-bound vector work scale on their own.
- Business rules don't depend on any framework, so FastAPI, Celery, R2 or Gemini can each be replaced without rewriting a use case.

## End-to-end journey

A user's trip through the system is one upload, then one or two background jobs, then a download that comes straight from R2. Flow A runs all four phases; flow B skips phase 2.

&#91;embedded content: end-to-end journey · sequence of calls, both flows\]

**How to read it.** Each column is one part of the system, and time runs downward. Solid arrows are requests or commands; dashed arrows are replies. The web app never waits on a slow step: every job request returns `202` at once, and the page then listens on the SSE stream until the worker reports `completed`.

## Project structure

The code is organised **feature-first**: each feature (uploads, jobs, vector jobs, sketch jobs, maintenance) is one folder holding its own API, service, domain, ports and adapters. Inside every feature the hexagonal rule still holds: `api` → `service`/`runner` → `domain` + `ports`, with `adapters` implementing the ports, and nothing in `domain.py` or `ports.py` imports FastAPI, SQLAlchemy, Celery, boto3 or Gemini. A vertical slice therefore mostly adds or changes one folder.

```text
flat2vector-api/
├── app/
│   ├── main.py                    # create_app(): mounts every feature's router, middleware, error handlers, lifespan
│   ├── container.py               # composition root: the only module that imports adapters and wires them into services
│   ├── shared/                    # shared kernel: used by every feature, depends on none of them
│   │   ├── config.py              # Settings (pydantic-settings), one source of truth for env vars
│   │   ├── logging.py             # structlog JSON logs + request_id contextvar
│   │   ├── ids.py                 # prefixed random ids: upl_, job_, opt_
│   │   ├── errors.py              # DomainError base, NotFound, InvalidState + problem+json handler
│   │   ├── ports.py               # cross-feature ports: ObjectStorage, UrlSigner, Clock, IdFactory, UnitOfWork, RateLimiter
│   │   ├── http/                  # middleware (request id, security headers), client_ip_hash, rate-limit dependency
│   │   ├── db/                    # engine, session, declarative Base, SqlUnitOfWork with after_commit
│   │   ├── storage/               # R2Storage (S3 API), LocalStorage for dev/tests
│   │   └── limits/                # RedisRateLimiter
│   ├── features/
│   │   ├── uploads/
│   │   │   ├── api.py             # POST /v1/uploads, GET /v1/uploads/{id}
│   │   │   ├── schemas.py         # UploadOut (API models, separate from domain)
│   │   │   ├── domain.py          # Upload, ImageKind, SuggestedFlow, suggested_flow() policy
│   │   │   ├── ports.py           # UploadRepository, ImageClassifier
│   │   │   ├── service.py         # UploadService
│   │   │   ├── validation.py      # validation chain
│   │   │   └── adapters/          # sql_repository.py, heuristic_classifier.py, imaging.py
│   │   ├── jobs/                  # the job core shared by vector_jobs and sketch_jobs
│   │   │   ├── api.py             # GET /v1/jobs/{id}, /events (SSE), /cancel, /files/{format}
│   │   │   ├── schemas.py         # JobOut, ProgressEvent
│   │   │   ├── domain.py          # Job, JobType, JobStatus, ALLOWED_TRANSITIONS, JobError
│   │   │   ├── ports.py           # JobRepository, JobQueue, ProgressBus
│   │   │   ├── runner.py          # JobRunner template method
│   │   │   ├── service.py         # JobQueryService: status, cancel, event stream
│   │   │   └── adapters/          # sql_repository.py, celery_queue.py, redis_progress_bus.py
│   │   ├── vector_jobs/
│   │   │   ├── api.py             # POST /v1/vector-jobs
│   │   │   ├── schemas.py         # CreateVectorJobIn (tagged-union source), VectorOptionsIn
│   │   │   ├── domain.py          # VectorOptions, ExportFormat, VectorOutput
│   │   │   ├── ports.py           # Vectorizer, Exporter, SourceImageResolver
│   │   │   ├── service.py         # VectorJobService
│   │   │   ├── runner.py          # VectorJobRunner(JobRunner)
│   │   │   ├── tasks.py           # Celery task wrapper, queue: vector
│   │   │   └── adapters/          # sketch2vector_adapter.py, exporters.py
│   │   ├── sketch_jobs/
│   │   │   ├── api.py             # POST /v1/sketch-jobs, GET /v1/sketch-options/{id}
│   │   │   ├── schemas.py
│   │   │   ├── domain.py          # SketchStyle, SketchOption, partial-success rule
│   │   │   ├── ports.py           # SketchGenerator, AiBudget, SketchOptionRepository
│   │   │   ├── service.py         # SketchJobService
│   │   │   ├── runner.py          # SketchJobRunner (start, generate per style, finalize)
│   │   │   ├── tasks.py           # Celery chord, queue: ai
│   │   │   ├── prompts/           # technical_flat_v1.txt + one modifier per style
│   │   │   └── adapters/          # gemini.py, fake.py, redis_budget.py, sql_repository.py
│   │   ├── maintenance/
│   │   │   ├── service.py         # stuck-job sweep, retention cleanup, usage rollup
│   │   │   └── tasks.py           # beat schedule, queue: maintenance
│   │   └── meta/
│   │       └── api.py             # /healthz, /readyz, /v1/config
│   └── workers/
│       └── celery_app.py          # Celery config and queues; imports each feature's tasks.py
├── packages/sketch2vector/        # the vectoriser as a library: vectorize(image, options) -> VectorOutput
├── migrations/                    # Alembic; every feature's SQL models register on shared/db Base
├── tests/                         # features/<feature>/{unit,api,integration}/, golden/, load/, fakes.py
├── docker/                        # Dockerfile.api, Dockerfile.worker
├── docker-compose.yml
├── pyproject.toml                 # uv, ruff, mypy --strict, pytest, import-linter contracts
└── .env.example
```

**Dependency rules between features**

- A feature may import `app.shared` and the job core `app.features.jobs`; it never imports another feature's internals.
- When one feature needs another's data, the consumer owns a port and `container.py` wires it. Example: `vector_jobs` defines `SourceImageResolver`, and the container implements it with the uploads and sketch-options repositories.
- `app.shared` imports no feature; `domain.py` and `ports.py` import no framework or SDK; only `container.py` imports adapters.
- These rules are checked in CI with [import-linter](https://import-linter.readthedocs.io/) contracts (independence between features, layers inside each feature), so a broken boundary fails the build instead of a review.

Two other choices stay as before: API schemas live apart from domain models, so the public contract can change without touching business rules; and each feature's Celery tasks are thin wrappers, so job logic is plain Python that tests can call directly.

## Domain model and database schema

Four tables hold everything; a single `jobs` table covers both job types, with type-specific input in a validated JSONB column. Files never sit in the database, only their R2 keys.

**Ids.** Every public id is a prefix plus 22 base62 characters from `secrets` (about 128 random bits): `upl_…`, `job_…`, `opt_…`. Because they can't be guessed, the id itself grants access, which is how the service stays account-free.

**`uploads`**

| Column | Type | Notes |
| --- | --- | --- |
| id | text PK | `upl_…` |
| storage\_key | text | `uploads/{id}/original.{ext}` |
| filename | text | sanitised original name |
| content\_type | text | sniffed from bytes, not trusted from the client |
| size\_bytes | int |  |
| width, height | int |  |
| detected\_kind | text | `photo` or `flat_sketch` |
| kind\_confidence | real | 0–1 |
| sha256 | text | for dedupe and idempotency |
| client\_ip\_hash | text | HMAC of the IP; the raw IP is never stored |
| created\_at, expires\_at | timestamptz | expiry = created + 24 h |

**`jobs`**

| Column | Type | Notes |
| --- | --- | --- |
| id | text PK | `job_…` |
| type | text | `sketch` or `vector` |
| status | text | `queued`, `running`, `succeeded`, `failed`, `canceled` |
| stage | text | finer progress inside `running`, such as `tracing` |
| progress | smallint | 0–100 |
| upload\_id | text FK | the image the job reads |
| sketch\_option\_id | text FK, null | set when a vector job converts an AI sketch (flow A) |
| params | jsonb | validated input: styles, garment type, vector options |
| result | jsonb, null | vector result: file keys per format, layer counts, stats |
| error\_code, error\_detail | text, null | stable code + human message |
| attempts | smallint | worker retries so far |
| idempotency\_key | text, null | unique with client\_ip\_hash |
| client\_ip\_hash | text |  |
| created\_at, started\_at, finished\_at, expires\_at | timestamptz |  |

**`sketch_options`**: one row per generated sketch: `id` (`opt_…`), `job_id`, `style` (`technical`, `clean`, `bold`), `storage_key`, `width`, `height`, `created_at`.

**`ai_usage_daily`**: `day` (PK), `calls`, `estimated_cost_usd`. Redis holds the live counter; this table keeps the history.

**Indexes:** `jobs(status, created_at)` for the worker sweep, `jobs(expires_at)` and `uploads(expires_at)` for cleanup, unique `jobs(client_ip_hash, idempotency_key)`.

**Job status rules** (enforced in `features/jobs/domain.py`, never by ad-hoc updates):

| From | Allowed next | Trigger |
| --- | --- | --- |
| queued | running, canceled | worker picks it up; user cancels |
| running | succeeded, failed, canceled, queued | finished; error after last retry; user cancels; retry re-queues |
| succeeded, failed, canceled | none | terminal states |

Any other change raises `InvalidJobTransition`, so a late worker message can never turn a canceled job back into a running one.

## API design

The API has 12 endpoints under `/v1`: create an upload, start a sketch or vector job, then follow the job and download its files. Every slow operation returns `202 Accepted` with a job, never a blocking response.

**Conventions**

- Versioned path `/v1`, JSON in snake\_case, timestamps in ISO 8601 UTC.
- Nouns for resources; actions only where no resource fits (`POST /v1/jobs/{id}/cancel`).
- `202` + `Location: /v1/jobs/{id}` for anything queued; `201` for created resources; `200` for reads.
- `Idempotency-Key` header accepted on every `POST` that creates a job: a retried request returns the original job instead of paying for Gemini twice.
- Errors use RFC 9457 `application/problem+json` with a stable `code` the frontend can switch on.
- Every response carries `X-Request-Id`; rate-limited routes also return `RateLimit-Limit`, `RateLimit-Remaining` and `Retry-After` on 429.
- File links are short-lived R2 presigned URLs (15 minutes); the API never streams large files itself.

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| GET | `/v1/config` | Limits, garment types, styles, vector option defaults for the UI | 200 |
| POST | `/v1/uploads` | Upload a JPG/PNG (multipart); detects photo vs flat sketch | 201 |
| GET | `/v1/uploads/{upload_id}` | Upload metadata + preview URL | 200 |
| POST | `/v1/sketch-jobs` | Flow A: generate AI flat sketches from a photo | 202 |
| POST | `/v1/vector-jobs` | Convert an AI sketch option (flow A) or an uploaded flat sketch (flow B) | 202 |
| GET | `/v1/jobs/{job_id}` | Job status, progress and result (either type) | 200 |
| GET | `/v1/jobs/{job_id}/events` | Live progress as Server-Sent Events | 200 stream |
| POST | `/v1/jobs/{job_id}/cancel` | Cancel a queued or running job | 202 |
| GET | `/v1/jobs/{job_id}/files/{format}` | Redirect to a download: `svg`, `pdf`, `eps`, `png`, `zip` | 302 |
| GET | `/v1/sketch-options/{option_id}` | One AI sketch with its image URL | 200 |
| GET | `/healthz` | Process is alive | 200 |
| GET | `/readyz` | Database, Redis and R2 reachable | 200 / 503 |

### POST /v1/uploads

Multipart field `file`. Limits: 20 MB, JPG or PNG by magic bytes, 256–8000 px a side, at most 40 megapixels.

```json
// 201 Created
{
  "id": "upl_7Kq2mZ0aB9xYtR4pLw3sNc",
  "filename": "jacket_flat.jpg",
  "content_type": "image/jpeg",
  "size_bytes": 226304,
  "width": 1376,
  "height": 768,
  "detected_kind": "flat_sketch",
  "kind_confidence": 0.94,
  "suggested_flow": "vector",
  "preview_url": "https://<r2>/uploads/upl_.../preview.webp?X-Amz-...",
  "expires_at": "2026-12-10T16:04:00Z"
}
```

#### Image-kind detection: `detected_kind`, `kind_confidence`, `suggested_flow`

Every upload is classified on arrival so the web app can preselect the right flow, the prototype's "Flat sketch detected". The result is advice only: the user can still start either job on any upload.

| Field | Values | Meaning |
| --- | --- | --- |
| `detected_kind` | `photo`, `flat_sketch`, `unknown` | What the image looks like. `unknown` when the classifier isn't sure enough. |
| `kind_confidence` | 0.00–1.00 | How sure the classifier is of `detected_kind`. |
| `suggested_flow` | `sketch`, `vector`, `null` | Which job the UI should offer first: `sketch` = flow A (AI drawing), `vector` = flow B (trace directly), `null` = show both with nothing preselected. |

**How the kind is detected.** `ImageKindClassifier` runs inside the upload request in under 100 ms, with no AI call and no cost. It measures a few properties of a downscaled copy and combines them into one score:

- Background: share of near-white pixels. A flat sketch is mostly empty white paper.
- Colour: mean saturation. Line art is close to greyscale; photos and renders carry colour.
- Tones: how two-toned the histogram is. A sketch splits into paper and ink, with little in between; a photo has smooth gradients.
- Strokes: ink coverage and typical stroke width. Flat sketches have thin dark lines covering a small share of the image.

The classifier is a Strategy behind the `ImageClassifier` port, so it can later be replaced by a small trained model without changing the API.

**From score to fields**

| Classifier result | `detected_kind` | `suggested_flow` | What the UI does |
| --- | --- | --- | --- |
| Flat sketch, confidence ≥ 0.80 | `flat_sketch` | `vector` | Preselects "I have a flat sketch" and shows "Flat sketch detected" |
| Photo, confidence ≥ 0.80 | `photo` | `sketch` | Preselects "Garment photo" |
| Either kind, 0.55–0.79 | that kind | that kind's flow | Preselects it, but asks the user to confirm |
| Below 0.55 | `unknown` | `null` | Shows both options, nothing preselected |

`suggested_flow` is a separate field, not something the client derives from `detected_kind`, because the mapping is a business rule in the application layer. If it changes later (for example, sending a very rough flat sketch to the AI step for a cleaner redraw), only the backend changes.

If a vector job is started on an upload detected as a `photo` with confidence ≥ 0.80, the job still runs, and the `202` response carries `"warnings": ["source_looks_like_photo"]` so the UI can suggest the AI flow instead.

### POST /v1/sketch-jobs (flow A)

```json
// request
{
  "upload_id": "upl_7Kq2mZ0aB9xYtR4pLw3sNc",
  "garment_type": "jacket",            // auto | polo | t_shirt | shirt | trousers | jacket
  "styles": ["technical", "clean", "bold"]  // 1-3, default all three
}
// 202 Accepted, Location: /v1/jobs/job_Fh...
{ "id": "job_Fh3...", "type": "sketch", "status": "queued", "progress": 0, "events_url": "/v1/jobs/job_Fh3.../events" }
```

### POST /v1/vector-jobs (flow A or B)

The source is a tagged union, so one endpoint serves both flows and Pydantic rejects a body that names both or neither.

```json
// flow A: convert the chosen AI sketch
{ "source": { "type": "sketch_option", "sketch_option_id": "opt_Q9..." } }

// flow B: convert the user's own flat sketch
{
  "source": { "type": "upload", "upload_id": "upl_7Kq2..." },
  "options": {
    "detect_stitching": true,
    "separate_hardware": true,      // Zippers and Buttons as their own groups
    "outer_line_fill": "#FFFFFF",   // null = no filled outer line
    "keep_line_weights": false,
    "formats": ["svg", "pdf", "eps", "png"]
  }
}
// 202 Accepted: same job shape as above, "type": "vector"
```

### GET /v1/jobs/{job\_id}

```json
{
  "id": "job_Vx8...",
  "type": "vector",
  "status": "succeeded",               // queued | running | succeeded | failed | canceled
  "stage": "done",
  "progress": 100,
  "created_at": "2026-12-09T16:05:10Z",
  "finished_at": "2026-12-09T16:05:41Z",
  "result": {
    "files": {
      "svg": "/v1/jobs/job_Vx8.../files/svg",
      "pdf": "/v1/jobs/job_Vx8.../files/pdf",
      "eps": "/v1/jobs/job_Vx8.../files/eps",
      "png": "/v1/jobs/job_Vx8.../files/png",
      "zip": "/v1/jobs/job_Vx8.../files/zip"
    },
    "garments": 2,
    "layers": [
      { "name": "Outer lines", "paths": 2 },
      { "name": "Seams", "paths": 125 },
      { "name": "Fine lines", "paths": 59 },
      { "name": "Stitching", "paths": 108 },
      { "name": "Zippers", "paths": 1 },
      { "name": "Buttons", "paths": 3 }
    ],
    "accuracy": { "line_f1": 0.999 }
  },
  "error": null
}
```

A sketch job's `result` is instead `{"options": [{"id": "opt_...", "style": "technical", "image_url": "...", "width": 1024, "height": 1024}], "failed_styles": []}`. If one of three Gemini calls fails after retries, the job still succeeds with two options and lists the third in `failed_styles`.

### GET /v1/jobs/{job\_id}/events (Server-Sent Events)

The stream replays the latest state first, so a page that reconnects never misses the end. It closes after a terminal event and sends a `: ping` comment every 15 s to keep proxies from cutting it.

```text
event: progress
id: 7
data: {"status": "running", "stage": "tracing", "progress": 45, "message": "Tracing centre lines"}

event: completed
id: 12
data: {"status": "succeeded", "job_url": "/v1/jobs/job_Vx8..."}
```

Event types: `progress`, `completed`, `failed`, `canceled`. Clients that can't use SSE poll `GET /v1/jobs/{id}` every 2 s.

Stages shown to the user: sketch jobs `reading_image` → `generating` (per style) → `finalizing`; vector jobs `preparing` → `tracing` → `stitching` → `hardware` → `writing` → `exporting`. They match the loading messages in the prototype.

### Errors

```json
// 429 Too Many Requests, application/problem+json
{
  "type": "https://flat2vector.app/errors/rate_limited",
  "title": "Too many sketch requests",
  "status": 429,
  "code": "rate_limited",
  "detail": "You can generate 5 sketch sets a day. Try again in 3 h 12 min.",
  "request_id": "req_b1f..."
}
```

| HTTP | code | When |
| --- | --- | --- |
| 400 | `invalid_image` | not a decodable JPG/PNG, too small or too large in pixels |
| 404 | `not_found` | unknown or expired upload, job, option or file |
| 409 | `invalid_state` | e.g. files requested before the job succeeded, cancel on a finished job |
| 409 | `idempotency_conflict` | same `Idempotency-Key` with a different body |
| 413 | `file_too_large` | over 20 MB |
| 415 | `unsupported_media_type` | not JPG or PNG |
| 422 | `validation_error` | body fails the schema; `errors[]` lists each field |
| 429 | `rate_limited` | per-IP limit reached |
| 503 | `ai_budget_exhausted` | the daily Gemini cap is used up; flow B still works |
| 503 | `service_unavailable` | a dependency is down (`/readyz` fails) |

Job failures are not HTTP errors: the job reads `status: failed` with `error.code` such as `ai_refused`, `ai_timeout`, `no_garment_found` or `vectorize_timeout`.

## Processing pipeline

Jobs run on two Celery queues sized for their workload: `ai` is I/O-bound (waiting on Gemini), `vector` is CPU-bound (OpenCV and skeleton tracing). A slow Gemini call can therefore never block a vector conversion, and the reverse.

| Queue | Work | Concurrency | Time limits (soft / hard) | Retries |
| --- | --- | --- | --- | --- |
| `ai` | Gemini calls | 8 threads (I/O) | 90 s / 120 s per style | 3, exponential backoff 2 → 8 → 30 s on 429, 5xx, timeout |
| `vector` | vectorise + export | 1 process per CPU core | 310 s / 330 s | 1, only on worker loss |
| `maintenance` | cleanup, usage rollup | 1 | 10 min | none |

**Sketch job (flow A)**

1. The API validates the upload, checks the per-IP limit, reserves 3 calls from the daily AI budget (one atomic Redis Lua script), stores the job as `queued` and enqueues it after the database commit.
2. The worker marks the job `running` and fans out one task per style as a Celery chord.
3. Each style task builds the prompt (your fixed technical-flat prompt + the style's modifier + the garment type), calls Gemini with the image, checks the reply holds an image, normalises it to a white background and square canvas, uploads it to R2, and inserts a `sketch_options` row.
4. The chord callback marks the job `succeeded` if at least one style worked (failed styles go in `failed_styles`), otherwise `failed`, and releases any unused budget.

**Vector job (flows A and B)**

1. The worker downloads the source image (the chosen sketch option or the user's upload) from R2 into a temp dir.
2. It calls `Vectorizer.vectorize(image, options)`, the `sketch2vector` package behind an adapter. The package reports its stages (`tracing`, `stitching`, `hardware`, `writing`) through a callback that the runner forwards as progress events.
3. Each requested exporter turns the SVG into its format: SVG as is, PDF and EPS through Cairo, PNG preview at 2x, and a ZIP of all.
4. Files go to `results/{job_id}/`, the layer counts and accuracy stats go into `jobs.result`, and the job is marked `succeeded`.

**Reliability rules**

- **Enqueue after commit.** The task is sent only after the job row commits, so a worker never sees a job that doesn't exist yet (transactional outbox-lite through `session.info` after-commit hooks).
- **Idempotent tasks.** A task first re-reads the job; if it is already terminal it exits. R2 keys are deterministic, so a retried upload overwrites rather than duplicates.
- **`acks_late` + `reject_on_worker_lost`.** A crashed worker's task goes back on the queue instead of being lost.
- **Cancellation.** Cancel sets the status in the database and publishes a cancel event; runners check it between stages, and queued tasks exit on start.
- **Stuck-job sweep.** A beat task every 5 minutes fails any job `running` longer than its hard limit plus a margin, with `error.code = worker_timeout`.
- **Budget accounting.** Budget is reserved before queueing and settled after the calls, so parallel requests can never overspend the daily cap.

## SOLID and design patterns

Each SOLID principle maps to a concrete rule in this codebase, and each pattern is used where it removes a real change risk, not for its own sake.

| Principle | Rule in this codebase |
| --- | --- |
| Single responsibility | Routers translate HTTP only; services run one use case; repositories persist; adapters talk to one external system; tasks only call runners. |
| Open/closed | A new sketch style, export format or storage backend is a new class registered in one place; services don't change. |
| Liskov substitution | Every adapter honours its port's contract, including errors: `FakeSketchGenerator` and `GeminiSketchGenerator` raise the same `SketchGenerationError`, so tests and production behave alike. |
| Interface segregation | Small ports: `ObjectStorage`, `UrlSigner`, `JobQueue`, `ProgressBus`, `RateLimiter`, `AiBudget`, one repository per aggregate. A runner that only needs storage never sees the queue. |
| Dependency inversion | Services depend on `Protocol`s in `their feature's ports.py (and shared/ports.py)`; concrete classes are created only in `container.py`. |

| Pattern | Where | Why |
| --- | --- | --- |
| Ports and adapters (hexagonal) | `each feature's ports.py ↔ its adapters/` | Swap R2 ↔ local disk, Gemini ↔ another model, without touching use cases |
| Repository + Unit of Work | `shared/db + each feature's sql_repository.py` | One transaction per use case; services never see SQLAlchemy |
| Strategy | sketch styles, exporters, image-kind classifier | Each style or format is one class |
| Registry (factory) | `ExporterRegistry`, `StyleRegistry` | Look up a strategy by enum; adding one is a registration, not an `if` chain |
| State | `Job.transition_to()` + `ALLOWED_TRANSITIONS in jobs/domain.py` | Illegal status changes are impossible by construction |
| Template method | `JobRunner.run()` | Shared load → start → execute → succeed/fail flow; subclasses implement `execute()` only |
| Chain of responsibility | upload validation | Size → magic bytes → decode → dimensions → pixel count; each check is one small class |
| Observer (pub/sub) | `ProgressBus` on Redis | Workers publish, the SSE endpoint subscribes; neither knows the other |
| Adapter | `Sketch2VectorAdapter`, `GeminiSketchGenerator` | Wraps a library or SDK behind our port and our error types |
| Dependency injection | FastAPI `Depends` + `container.py` | One composition root; tests override providers |

### Ports (dependency inversion, interface segregation)

```python
# Ports shown together here. In the code each lives with its owner:
#   ObjectStorage, UrlSigner, UnitOfWork -> app/shared/ports.py
#   JobRepository, JobQueue             -> app/features/jobs/ports.py
#   SketchGenerator                     -> app/features/sketch_jobs/ports.py
#   Vectorizer, Exporter                -> app/features/vector_jobs/ports.py
from typing import Protocol, Callable
# domain types (Job, Upload, SketchStyle, ExportFormat, ...) come from each feature's domain.py

class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete_prefix(self, prefix: str) -> int: ...

class UrlSigner(Protocol):
    def signed_url(self, key: str, ttl_seconds: int = 900, filename: str | None = None) -> str: ...

class JobRepository(Protocol):
    async def add(self, job: Job) -> None: ...
    async def get(self, job_id: str) -> Job | None: ...
    async def save(self, job: Job) -> None: ...
    async def find_by_idempotency(self, ip_hash: str, key: str) -> Job | None: ...

class UnitOfWork(Protocol):
    jobs: JobRepository
    uploads: "UploadRepository"
    options: "SketchOptionRepository"
    async def __aenter__(self) -> "UnitOfWork": ...
    async def __aexit__(self, *exc) -> None: ...
    async def commit(self) -> None: ...
    def after_commit(self, fn: Callable[[], None]) -> None: ...

class JobQueue(Protocol):
    def enqueue(self, job: Job) -> None: ...

class SketchGenerator(Protocol):
    async def generate(self, image: bytes, style: SketchStyle, garment: str) -> bytes: ...

ProgressCallback = Callable[[str, int], None]   # (stage, percent)

class Vectorizer(Protocol):
    def vectorize(self, image: bytes, options: "VectorOptions", on_progress: ProgressCallback) -> "VectorOutput": ...

class Exporter(Protocol):
    format: ExportFormat
    content_type: str
    def export(self, svg: str) -> bytes: ...
```

### Domain entity with guarded state (state pattern)

```python
# app/features/jobs/domain.py
@dataclass
class Job:
    id: str
    type: JobType
    status: JobStatus = JobStatus.QUEUED
    stage: str | None = None
    progress: int = 0
    result: dict | None = None
    error: JobError | None = None
    # ... timestamps, params, upload_id

    def transition_to(self, new: JobStatus, *, now: datetime) -> None:
        if new not in ALLOWED_TRANSITIONS[self.status]:
            raise InvalidJobTransition(self.id, self.status, new)
        self.status = new
        if new is JobStatus.RUNNING:
            self.started_at = now
        if new.is_terminal:
            self.finished_at = now

    def report(self, stage: str, progress: int) -> None:
        self.stage, self.progress = stage, max(self.progress, min(progress, 100))  # never goes backwards
```

### Use case (single responsibility, no framework imports)

```python
# app/features/vector_jobs/service.py
class VectorJobService:
    def __init__(self, uow_factory: Callable[[], UnitOfWork], queue: JobQueue,
                 limiter: RateLimiter, clock: Clock, ids: IdFactory) -> None:
        self._uow, self._queue, self._limiter, self._clock, self._ids = uow_factory, queue, limiter, clock, ids

    async def create(self, cmd: CreateVectorJob) -> Job:
        await self._limiter.hit("vector_jobs", cmd.client_ip_hash)          # raises RateLimited
        async with self._uow() as uow:
            if cmd.idempotency_key and (prior := await uow.jobs.find_by_idempotency(cmd.client_ip_hash, cmd.idempotency_key)):
                return prior.ensure_same_request(cmd)                        # raises IdempotencyConflict
            upload_id = await self._resolve_source(uow, cmd.source)          # NotFound if missing or expired
            job = Job.new_vector(self._ids.job(), upload_id, cmd.source, cmd.options, cmd, now=self._clock.now())
            await uow.jobs.add(job)
            uow.after_commit(lambda: self._queue.enqueue(job))               # enqueue only after commit
            await uow.commit()
        return job
```

### Template method for workers

```python
# app/features/jobs/runner.py (JobRunner); VectorJobRunner lives in app/features/vector_jobs/runner.py
class JobRunner(ABC):
    def __init__(self, uow_factory, bus: ProgressBus, clock: Clock) -> None: ...

    async def run(self, job_id: str) -> None:
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id)
            if job is None or job.status.is_terminal:
                return                                    # idempotent: retried or canceled
            job.transition_to(JobStatus.RUNNING, now=self._clock.now())
            await uow.commit()
        try:
            result = await self.execute(job, self._progress(job))
            await self._finish(job_id, JobStatus.SUCCEEDED, result=result)
        except JobCanceled:
            return
        except DomainError as e:
            await self._finish(job_id, JobStatus.FAILED, error=JobError.from_exc(e))

    @abstractmethod
    async def execute(self, job: Job, progress: ProgressCallback) -> dict: ...

class VectorJobRunner(JobRunner):
    def __init__(self, *, storage: ObjectStorage, vectorizer: Vectorizer,
                 exporters: ExporterRegistry, **kw) -> None: ...

    async def execute(self, job, progress):
        image = await self._storage.get(job.source_key)
        out = await run_in_threadpool(self._vectorizer.vectorize, image, job.vector_options, progress)
        files = {}
        for fmt in job.vector_options.formats:              # open/closed: new format = new Exporter
            exporter = self._exporters.get(fmt)
            key = f"results/{job.id}/vector.{fmt.value}"
            await self._storage.put(key, exporter.export(out.svg), exporter.content_type)
            files[fmt.value] = key
        return {"files": files, "layers": out.layers, "accuracy": out.accuracy}
```

### Strategy + registry for exporters

```python
# app/features/vector_jobs/adapters/exporters.py
class SvgExporter:
    format, content_type = ExportFormat.SVG, "image/svg+xml"
    def export(self, svg: str) -> bytes: return svg.encode()

class PdfExporter:
    format, content_type = ExportFormat.PDF, "application/pdf"
    def export(self, svg: str) -> bytes: return cairosvg.svg2pdf(bytestring=svg.encode())

class ExporterRegistry:
    def __init__(self, exporters: Iterable[Exporter]) -> None:
        self._by_format = {e.format: e for e in exporters}
    def get(self, fmt: ExportFormat) -> Exporter:
        try:
            return self._by_format[fmt]
        except KeyError:
            raise UnsupportedFormat(fmt) from None
```

### Composition root and thin router

```python
# app/container.py: the only place that knows concrete classes
@lru_cache
def settings() -> Settings: return Settings()

def get_vector_job_service(s: Settings = Depends(settings)) -> VectorJobService:
    return VectorJobService(uow_factory=SqlUnitOfWork.factory(s), queue=CeleryJobQueue(),
                            limiter=RedisRateLimiter(s), clock=SystemClock(), ids=RandomIds())

# app/features/vector_jobs/api.py: HTTP only
@router.post("/vector-jobs", status_code=202, response_model=JobOut)
async def create_vector_job(body: CreateVectorJobIn, request: Request, response: Response,
                            idem: str | None = Header(None, alias="Idempotency-Key"),
                            svc: VectorJobService = Depends(get_vector_job_service)) -> JobOut:
    job = await svc.create(body.to_command(client_ip_hash(request), idem))
    response.headers["Location"] = f"/v1/jobs/{job.id}"
    return JobOut.from_domain(job)
```

Tests replace providers with `app.dependency_overrides[get_vector_job_service] = ...`, wired with in-memory fakes, so no test needs Gemini, R2 or Celery running.

## Cross-cutting concerns

With no accounts, abuse control and cost control are the security model: per-IP limits, a hard daily AI budget, strict upload validation and 24-hour data retention.

**Limits (per IP, Redis sliding window)**

| Action | Limit | Reason |
| --- | --- | --- |
| Uploads | 30 per hour | storage and bandwidth |
| Sketch jobs (Gemini) | 5 per day | the only paid step, 3 calls each |
| Vector jobs | 30 per hour | CPU time |
| Job status / events | 120 requests per minute | polling clients |
| All Gemini calls together | a daily cap from `AI_DAILY_BUDGET_USD` | protects the bill even if limits are bypassed |

Behind a proxy, the client IP comes only from the trusted proxy's `X-Forwarded-For` hop (Uvicorn `--forwarded-allow-ips`), never from any header a client can set.

**Configuration.** One `Settings` class (pydantic-settings) reads environment variables and fails fast at start-up if a required one is missing. No `os.getenv` anywhere else. Secrets come from the environment, never from the repository.

**Validation.** Pydantic v2 models with `extra="forbid"` reject unknown fields. Uploads go through the validation chain: size → magic bytes (JPG/PNG only) → full decode with Pillow → dimensions → pixel count (`Image.MAX_IMAGE_PIXELS` set as a decompression-bomb guard). Metadata (EXIF, GPS) is stripped and images are re-encoded before storage.

**Errors.** Domain code raises typed `DomainError` subclasses; one exception handler maps them to problem+json with the table in the API section. Unexpected exceptions return a generic 500 with the `request_id` and are logged with the stack trace, never shown to the client.

**Logging and tracing.** structlog writes JSON lines with `request_id`, `job_id`, route, status and duration. The request id travels into Celery task headers, so one id follows a request from the API through the worker. Gemini prompts and image bytes are never logged.

**Observability.** `/healthz` and `/readyz` for the container platform; Prometheus metrics (`prometheus-fastapi-instrumentator`) for request latency plus custom counters: jobs by type and status, job duration, Gemini calls, budget left. Error tracking through Sentry's free tier is optional.

**HTTP security.** CORS allows only the Next.js origin; security headers (`X-Content-Type-Options`, `Referrer-Policy`, a strict `Content-Security-Policy` on API responses); downloads use `Content-Disposition: attachment` so an SVG never renders as a page on our domain; request body capped at 21 MB at the server.

**Privacy and retention.** IPs are stored only as an HMAC with a server secret. A beat task deletes uploads, results and rows past `expires_at` every hour, and an R2 lifecycle rule deletes objects older than 2 days as a backstop.

**Code quality gates.** ruff (lint + format), mypy `--strict`, pytest with coverage ≥ 85% on `domain` and `application`, all in CI and pre-commit.

## Testing strategy

Most tests run in milliseconds against fakes; a smaller set runs against real Postgres, Redis and MinIO in containers; and golden tests guard the vectoriser's accuracy.

| Level | What it covers | Tools | Runs |
| --- | --- | --- | --- |
| Unit | Domain rules (state machine, progress never goes backwards), services with fake ports, validation chain, exporters registry | pytest, in-memory fakes for every port | every commit, < 10 s |
| API | Every endpoint: status codes, problem+json bodies, idempotency, rate-limit headers, SSE replay | httpx `AsyncClient` + `dependency_overrides` | every commit |
| Integration | SQL repositories and migrations, R2 adapter against MinIO, Redis limiter and budget scripts, Celery tasks end to end | testcontainers (Postgres, Redis, MinIO), Celery worker in-process | every pull request |
| Contract | Gemini adapter maps SDK replies and errors to our port's errors | recorded responses; one live smoke test behind a flag | nightly, manual |
| Golden (vectoriser) | Reference images → SVG; asserts 0 overlapping stitch rows, strict dash match ≥ 97%, line F1 ≥ 99%, expected layer groups present | pytest + the `stitch_audit` metrics | every pull request touching `packages/sketch2vector` |
| Load | 50 concurrent vector jobs, SSE fan-out, limiter correctness | Locust | before release |

Fakes live in `tests/fakes.py` and implement the same `Protocol`s as production adapters; a shared contract test suite runs against both, which is how Liskov substitution is checked rather than assumed.

## Deployment and local development

One `docker compose up` starts the whole backend; production runs the same images on a single small VM, with R2 replacing MinIO.

```yaml
# docker-compose.yml (abridged)
services:
  api:
    build: { context: ., dockerfile: docker/Dockerfile.api }
    command: gunicorn app.main:create_app --factory -k uvicorn.workers.UvicornWorker -w 2 -b 0.0.0.0:8000
    env_file: .env
    depends_on: [postgres, redis]
    ports: ["8000:8000"]
  worker-ai:
    build: { context: ., dockerfile: docker/Dockerfile.worker }
    command: celery -A app.workers.celery_app worker -Q ai -P threads -c 8
  worker-vector:
    build: { context: ., dockerfile: docker/Dockerfile.worker }   # includes OpenCV, Cairo
    command: celery -A app.workers.celery_app worker -Q vector -P prefork -c ${VECTOR_CONCURRENCY:-1} --max-tasks-per-child 50
  beat:
    build: { context: ., dockerfile: docker/Dockerfile.worker }
    command: celery -A app.workers.celery_app beat
  migrate:
    build: { context: ., dockerfile: docker/Dockerfile.api }
    command: alembic upgrade head
  postgres: { image: postgres:16-alpine, volumes: [pg:/var/lib/postgresql/data] }
  redis:    { image: redis:7-alpine }
  minio:    { image: minio/minio, command: server /data, profiles: [dev] }   # local stand-in for R2
volumes: { pg: {} }
```

`--max-tasks-per-child 50` recycles vector worker processes so memory from large images can't build up.

| Variable | Example | Used for |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+asyncpg://app:***@postgres/flat2vector` | SQLAlchemy |
| `REDIS_URL` | `redis://redis:6379/0` | Celery broker, limits, progress bus |
| `STORAGE_BACKEND` | `r2` or `local` | picks the storage adapter |
| `R2_ENDPOINT` / `R2_BUCKET` | `https://<account>.r2.cloudflarestorage.com` / `flat2vector` | object storage |
| `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | secret | object storage |
| `GEMINI_API_KEY` | secret | sketch generation |
| `GEMINI_MODEL` | `gemini-2.5-flash-image` | sketch generation |
| `AI_DAILY_BUDGET_USD` | `5.00` | daily spend cap |
| `IP_HASH_SECRET` | 32 random bytes | HMAC for client IPs |
| `CORS_ORIGINS` | `https://flat2vector.app` | the Next.js site |
| `FILE_TTL_HOURS` | `24` | expiry of uploads and results |
| `VECTOR_CONCURRENCY` | `1` | vector worker processes |

The API image runs as a non-root user and contains no compiler; the worker image adds OpenCV and Cairo. Migrations run as a one-off `migrate` service before the API starts.

## Build order for Claude Code

Build flow B first: it needs no paid API, exercises the whole job system, and is already what the vectoriser does well. Each phase ends with a check you can run.

1. **Skeleton and quality gates.** uv project, the folder structure above, `Settings`, structlog, `/healthz`, ruff + mypy strict + pytest in CI, Docker compose with Postgres, Redis and MinIO.
   - Done when: `docker compose up` serves `/healthz`, and CI is green on an empty test suite.
2. **Domain and persistence.** Enums, entities, state machine, ports, SQLAlchemy models, Alembic migration, repositories, Unit of Work, fakes.
   - Done when: unit tests cover every allowed and forbidden transition; repository integration tests pass against Postgres.
3. **Uploads.** Storage adapters (R2 and local), validation chain, image-kind classifier, `POST/GET /v1/uploads`, problem+json errors, rate limiter.
   - Done when: a bad file gets the right error code; a flat sketch upload returns `detected_kind: flat_sketch`.
4. **Vectoriser package.** Move `sketch2vector.py` into `packages/sketch2vector` with a pure `vectorize(image, options, on_progress)` API, no file paths or CLI inside; golden tests with the jacket and polo images.
   - Done when: golden tests pass with 0 stitch overlaps and ≥ 97% strict dash match on the jacket.
5. **Vector jobs (flow B end to end).** Celery app and queues, `JobRunner`, `VectorJobRunner`, exporters, `POST /v1/vector-jobs`, `GET /v1/jobs/{id}`, file downloads, progress bus and SSE.
   - Done when: upload → vector job → SVG/PDF/EPS download works from curl, and the SSE stream shows each stage.
6. **Sketch jobs (flow A).** Gemini adapter with your prompt template per style, AI budget, chord fan-out, partial-success handling, `POST /v1/sketch-jobs`, then vector jobs from `sketch_option`.
   - Done when: one photo yields 3 options and one of them converts to a vector; a forced Gemini error leaves 2 options and lists the failed style.
7. **Hardening.** Idempotency keys, cancel, stuck-job sweep, cleanup beat task and R2 lifecycle rule, metrics, load test.
   - Done when: Locust runs 50 parallel vector jobs with no lost jobs, and expired files disappear on schedule.
8. **Frontend contract.** Export the OpenAPI schema and generate a typed TypeScript client for Next.js (for example with `openapi-typescript`).
   - Done when: the Next.js app builds against the generated types.
