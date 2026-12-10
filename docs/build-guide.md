# Flat to Vector — FastAPI Backend Build Guide

Dec 10, 2026 · @Fahim Islam

## How to use this guide

This is the backend-only track: 9 slices, B0 to B8, built in order from an empty folder to a production-ready API. Each slice is vertical inside the backend (route → service → domain → adapter → database/worker) and ends with something you can prove with `curl` or Swagger at `http://localhost:8000/docs`. The web app comes later and plugs into the same API.

The endpoints, schemas and patterns are defined in the [API Design & Architecture](https://claude.ai/artifact/3D37G2omLn9YxZ9xw2ew8s) doc; this guide says what to type, in what order.

**Code layout: feature-first.** Each feature is one folder under `app/features/` with its own `api`, `schemas`, `domain`, `ports`, `service`/`runner`, `tasks` and `adapters/`; cross-cutting pieces live in `app/shared/`. Each slice mostly touches one folder: B0 → `shared/` + `features/meta`, B1 → `features/uploads`, B2 → `features/jobs` + `features/vector_jobs`, B3 → `features/jobs`, B4 → `features/vector_jobs`, B5 → `features/sketch_jobs`, B6 → `shared/limits` + `features/sketch_jobs`, B7 → `features/jobs` + `features/maintenance`. Features never import each other (only the `jobs` core); import-linter checks this in `make check`.

**Every slice follows the same loop**

1. Create a branch `slice/bN-name`.
2. Write the domain and service tests with fakes, then the code to pass them.
3. Add the adapter, the migration (if any) and the route; add an API test.
4. Run `make check` (ruff, mypy, pytest) and the slice's **Verify** commands.
5. Commit, merge to `main`, tag `bN`.

**A realistic plan for today:** Step 0 + B0 + B1 + B2. That gives you a running service that takes a flat sketch and returns an SVG. B3–B8 follow over the next sessions.

| Slice | Result you can verify | Rough size |
| --- | --- | --- |
| Step 0 | Empty project, tooling green | 30 min |
| B0 | `docker compose up`; `/healthz` and `/readyz` answer | 1–2 h |
| B1 | Upload a JPG, get `detected_kind` back | 2–3 h |
| B2 | Flat sketch → job → downloadable SVG | 3–5 h |
| B3 | Stages and % stream over SSE | 1–2 h |
| B4 | PDF, EPS, PNG, ZIP; vector options | 2–3 h |
| B5 | Photo → 3 Gemini sketches → vector | 3–4 h |
| B6 | Rate limits, daily AI budget, idempotency | 2–3 h |
| B7 | Cancel, stuck-job sweep, 24 h cleanup | 2 h |
| B8 | Metrics, load test, deploy | 3–4 h |

The sizes assume you're building it with Claude Code and reviewing each step; treat them as rough guides.

## Step 0 — Create the project

**Goal:** an empty, typed, linted, tested Python project with the final folder layout, before any feature code.

**Prerequisites (macOS):** Python 3.12, [uv](https://docs.astral.sh/uv/), Docker Desktop, git, and Cairo for local PDF/EPS export (`brew install cairo`). Everything also runs inside Docker, so local Cairo is only for running tests outside containers.

**1. Create the repository and install dependencies**

```bash
mkdir flat2vector-api && cd flat2vector-api
git init
uv init --app --python 3.12

# runtime
uv add fastapi "uvicorn[standard]" gunicorn pydantic-settings \
  "sqlalchemy[asyncio]" asyncpg alembic "celery[redis]" redis \
  structlog python-multipart pillow boto3

# development
uv add --dev pytest pytest-asyncio pytest-cov httpx ruff mypy \
  "testcontainers[postgres,redis,minio]" boto3-stubs[s3] import-linter
```

Later slices add: `opencv-python-headless numpy scikit-image scipy` (B2, for the vectoriser), `cairosvg` (B4), `google-genai` (B5), `prometheus-fastapi-instrumentator` (B8).

**2. Create the folder layout**

```bash
# shared kernel + workers
mkdir -p app/shared/{http,db,storage,limits} app/workers
# one folder per feature, each with its own adapters/
for f in uploads jobs vector_jobs sketch_jobs maintenance meta; do
  mkdir -p app/features/$f/adapters tests/features/$f/{unit,api,integration}
done
mkdir -p app/features/sketch_jobs/prompts packages/sketch2vector migrations docker \
         tests/{golden,load,fixtures}
find app tests -type d -exec touch {}/__init__.py \;
rm -f main.py   # created by uv init; the app lives in app/main.py
```

Feature files (`api.py`, `schemas.py`, `domain.py`, `ports.py`, `service.py`, `runner.py`, `tasks.py`) are created by the slice that needs them, not up front. The full target layout is in the design doc's Project structure section.

**3. Configure the tools in `pyproject.toml`**

```toml
[tool.ruff]
line-length = 110
target-version = "py312"

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM", "ASYNC", "RUF"]

[tool.mypy]
python_version = "3.12"
strict = true
plugins = ["pydantic.mypy"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
markers = ["integration: needs Docker", "golden: vectoriser accuracy", "live: calls paid APIs"]

# feature-first boundaries, checked by `uv run lint-imports`
[tool.importlinter]
root_package = "app"

[[tool.importlinter.contracts]]
name = "Features don't import each other (the jobs core is allowed)"
type = "independence"
modules = ["app.features.uploads", "app.features.vector_jobs", "app.features.sketch_jobs", "app.features.maintenance"]

[[tool.importlinter.contracts]]
name = "Shared kernel imports no feature"
type = "forbidden"
source_modules = ["app.shared"]
forbidden_modules = ["app.features"]
```

**4. Add a `Makefile`**

```makefile
.PHONY: fmt lint type test check up down migrate
fmt:     ; uv run ruff format . && uv run ruff check --fix .
lint:    ; uv run ruff check . && uv run lint-imports
type:    ; uv run mypy app
test:    ; uv run pytest -m "not integration and not live" --cov=app --cov-report=term-missing
check:   lint type test
up:      ; docker compose up --build
down:    ; docker compose down
migrate: ; uv run alembic upgrade head
```

**5. Add `.gitignore`, `.env.example` and a first commit**

- `.gitignore`: `.venv/`, `__pycache__/`, `.env`, `.mypy_cache/`, `.pytest_cache/`, `.coverage`, `/tmp/`.
- `.env.example` starts with the variables B0 needs (next section) and grows with each slice.

```bash
git add -A && git commit -m "chore: project scaffold"
```

**Verify:** `make check` runs and passes with no tests yet (pytest exit code 5, "no tests collected", is fine at this point; add a trivial test if your CI treats it as a failure).

## Slice B0 — Skeleton

**Goal:** `docker compose up` starts the API, a worker, Postgres, Redis and MinIO; `/healthz` answers, and `/readyz` checks every dependency, including a round trip through Celery.

**Steps**

1. **Settings** — `app/shared/config.py`: one `Settings(BaseSettings)` class with `database_url`, `redis_url`, `storage_backend`, `r2_endpoint`, `r2_bucket`, `r2_access_key_id`, `r2_secret_access_key`, `cors_origins`, `env`. Read once through `@lru_cache def get_settings()`. Missing required values stop start-up with a clear error.
2. **Logging** — `app/shared/logging.py`: structlog JSON renderer, a `request_id` contextvar, `configure_logging()` called in the app factory and the worker.
3. **Errors** — `app/shared/errors.py`: `DomainError(code, message, status)` base and the first subclasses (`NotFound`, `InvalidState`). `app/shared/http/problem.py`: one handler that returns `application/problem+json`, and one for unexpected exceptions (500, generic message, logged with the stack).
4. **Middleware** — `app/shared/http/middleware.py`: reads or creates `X-Request-Id`, puts it in the contextvar, returns it on the response, logs method, path, status and duration.
5. **Database** — `app/shared/db/session.py`: async engine + `async_sessionmaker`; `app/shared/db/base.py`: `DeclarativeBase`. Run `uv run alembic init -t async migrations`, point `env.py` at `Settings.database_url` and `Base.metadata`.
6. **Celery** — `app/workers/celery_app.py`: broker and backend = Redis, queues `ai`, `vector`, `maintenance`, `task_acks_late=True`, `worker_prefetch_multiplier=1`, JSON only. `app/features/meta/tasks.py`: a `ping` task returning `"pong"`.
7. **Health routes** — `app/features/meta/api.py`: `GET /healthz` returns `{"status":"ok"}`. `GET /readyz` runs checks in parallel with a 2 s timeout each: `SELECT 1`, Redis `PING`, storage `head_bucket`, Celery `ping.delay().get(timeout=2)` (run it in a thread pool, since .get() blocks). It returns 200 or 503 with per-check results.
8. **App factory** — `app/main.py`: `create_app()` wires logging, CORS, middleware, exception handlers and the `/v1` router; a lifespan that disposes the engine on shutdown.
9. **Docker** — `docker/Dockerfile` (python:3.12-slim, uv sync from the lockfile, non-root user) and `docker-compose.yml` with `api`, `worker` (`-Q ai,vector,maintenance` for now), `postgres`, `redis`, `minio`, plus a `createbucket` one-off that makes the bucket in MinIO.
10. **CI** — `.github/workflows/ci.yml`: `uv sync`, `make check` on every push and pull request.

**Key code**

```python
# app/main.py
def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)
    app = FastAPI(title="Flat to Vector API", version="1.0.0", lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
                       allow_methods=["GET", "POST"], allow_headers=["*"],
                       expose_headers=["X-Request-Id", "Location", "Retry-After"])
    register_exception_handlers(app)
    app.include_router(meta_api.router)                          # /healthz, /readyz
    for feature_router in FEATURE_ROUTERS:                       # each slice appends its feature's router
        app.include_router(feature_router, prefix="/v1")
    return app
```

**Tests:** `Settings` rejects a missing `DATABASE_URL`; `/healthz` returns 200; `/readyz` returns 503 when a fake checker reports a failure; the request id round-trips.

**Verify**

```bash
cp .env.example .env && make up
curl -i localhost:8000/healthz            # 200 {"status":"ok"}
curl -s localhost:8000/readyz | jq        # every check "up"
docker compose stop postgres
curl -i localhost:8000/readyz             # 503, database "down"
```

**Commit:** `feat(b0): app skeleton, health checks, compose, CI`

## Slice B1 — Uploads

**Goal:** `POST /v1/uploads` accepts a JPG or PNG, validates it from its bytes, strips metadata, stores it, and says whether it looks like a photo or a flat sketch.

**Steps**

1. **Ids** — `app/shared/ids.py`: `new_id(prefix)` = prefix + 22 base62 characters from `secrets` (`upl_`, `job_`, `opt_`). Port `IdFactory`, adapter `RandomIds`.
2. **Domain** — `app/features/uploads/domain.py`: `ImageKind` (`photo`, `flat_sketch`, `unknown`), `SuggestedFlow` (`sketch`, `vector`). The same file holds the frozen `Upload` dataclass. `app/``features/uploads/ports.py: UploadRepository.add/get, ImageClassifier.classify(image) -> (kind, confidence). app/shared/ports.py: ObjectStorage.put/get, UrlSigner.signed_url, Clock, IdFactory`, `UnitOfWork`.
3. **Validation chain** — `app/features/uploads/validation.py`: a `Validator` protocol and five small classes run in order: `MaxBytes(20 MB)` → `MagicBytes(JPEG, PNG)` → `Decodes()` (Pillow `verify` then reopen) → `Dimensions(256–8000 px)` → `MaxPixels(40 MP)`. Each raises a typed error (`FileTooLarge`, `UnsupportedMediaType`, `InvalidImage`).
4. **Use case** — `app/features/uploads/service.py`: `UploadService.create(data, filename, client_ip_hash)` validates → re-encodes without EXIF → makes a 512 px WebP preview → classifies → stores both files → saves the row → returns the `Upload`. `suggested_flow` comes from a small policy function (thresholds 0.80 and 0.55 from the design doc).
5. **Classifier** — `app/features/uploads/adapters/heuristic_classifier.py`: `HeuristicImageClassifier` on a 512 px greyscale + HSV copy: white-pixel share, mean saturation, share of mid-tones, dark-pixel coverage, combined into a logistic score. Tune the weights on `tests/fixtures/kinds/{photo,flat}/`.
6. **Storage** — `app/shared/storage/r2.py`: `R2Storage` with boto3 (`endpoint_url` = R2 or MinIO), calls wrapped in `run_in_threadpool`; `signed_url` via `generate_presigned_url` with a 15-minute expiry. `local.py`: `LocalStorage` for unit tests.
7. **Database** — `app/features/uploads/adapters/sql_repository.py`: `UploadRow`; repository + `SqlUnitOfWork`; `uv run alembic revision --autogenerate -m "uploads"`, review it, then `make migrate`.
8. **IP hashing** — `client_ip_hash(request)` = HMAC-SHA256 with `IP_HASH_SECRET` over the client IP (trusted proxy rules come in B6).
9. **API** — `app/features/uploads/schemas.py`: `UploadOut`. `app/features/uploads/api.py`: `POST /uploads` (`UploadFile`), `GET /uploads/{upload_id}`. `app/container.py`: providers for `UploadService`.

**Key code**

```python
# app/features/uploads/service.py
class UploadService:
    def __init__(self, uow: Callable[[], UnitOfWork], storage: ObjectStorage, signer: UrlSigner,
                 classifier: ImageClassifier, validators: Sequence[Validator],
                 ids: IdFactory, clock: Clock, ttl: timedelta) -> None: ...

    async def create(self, data: bytes, filename: str, ip_hash: str) -> UploadView:
        info = run_validators(self._validators, data)            # raises typed errors
        clean, preview = strip_and_preview(data, info)           # pure functions, easy to test
        kind, conf = self._classifier.classify(clean)
        upload = Upload.new(self._ids.new("upl"), filename, info, kind, conf, ip_hash,
                            now=self._clock.now(), ttl=self._ttl)
        await self._storage.put(upload.original_key, clean, info.content_type)
        await self._storage.put(upload.preview_key, preview, "image/webp")
        async with self._uow() as uow:
            await uow.uploads.add(upload)
            await uow.commit()
        return UploadView.of(upload, preview_url=self._signer.signed_url(upload.preview_key))
```

**Tests:** one test per validator; `UploadService` with fakes (happy path, each error); classifier accuracy ≥ 90% on the fixture folders; API tests for 201, 400, 413, 415, 404; integration test of `R2Storage` against MinIO (testcontainers).

**Verify**

```bash
curl -s -F file=@jacket_flat.jpg localhost:8000/v1/uploads | jq
# → 201, "detected_kind": "flat_sketch", "suggested_flow": "vector"
curl -s -F file=@jacket_photo.jpg localhost:8000/v1/uploads | jq .detected_kind   # "photo"
curl -i -F file=@notes.txt localhost:8000/v1/uploads                               # 415
curl -i localhost:8000/v1/uploads/upl_doesnotexist0000000000                        # 404
```

**Commit:** `feat(b1): uploads with validation and image-kind detection`

## Slice B2 — Vector jobs (flat sketch → SVG)

**Goal:** `POST /v1/vector-jobs` with an upload id returns `202` at once; a worker vectorises the image; `GET /v1/jobs/{id}` shows the result; `GET /v1/jobs/{id}/files/svg` redirects to the SVG. This slice builds the job system every later slice reuses.

**Steps**

1. **Vectoriser as a library** — move `sketch2vector.py` into `packages/sketch2vector/sketch2vector/` and add it to the workspace (`uv add --editable ./packages/sketch2vector`, with `opencv-python-headless numpy scikit-image scipy` as its dependencies). Refactor without changing the algorithm:
   - replace the `argparse` namespace with a frozen `VectorOptions` dataclass (same defaults as the CLI);
   - input `bytes` (`cv2.imdecode`), output `VectorOutput(svg: str, layers: dict[str, int], accuracy: float)`, with no file paths and no `print`;
   - an `on_progress(stage: str, percent: int)` callback where the script prints its `[n/6]` steps;
   - keep a thin `cli.py` so `python -m sketch2vector in.jpg -o out.svg` still works.
2. **Golden test first** — `tests/golden/test_jacket.py`: vectorise the jacket fixture and assert the stitch audit numbers (0 overlapping rows, strict dash match ≥ 97%, line F1 ≥ 99%) and the groups `Garment_1`, `Garment_2`, `Zippers`, `Buttons`. Mark it `golden`; it guards every later change to the package.
3. **Domain** — `JobType`, `JobStatus` (with `is_terminal`), `Job` entity with `transition_to()` and `report()`, `ALLOWED_TRANSITIONS` in `state_machine.py`, `JobError(code, detail)`, errors `InvalidJobTransition`, `VectorizeFailed`. Ports: `JobRepository`, `JobQueue.enqueue(job)`, `Vectorizer.vectorize(image, options, on_progress)`.
4. **Unit of Work after-commit hook** — `SqlUnitOfWork.after_commit(fn)` runs callbacks only after a successful commit, so the job is enqueued only once its row exists.
5. **Use case** — `VectorJobService.create(cmd)`: loads the upload (`NotFound` if missing or expired), creates a `queued` job, registers `queue.enqueue` after commit, commits, returns the job.
6. **Runner** — `app/features/jobs/runner.py`: `JobRunner.run(job_id)` template method (load → skip if terminal → `running` → `execute()` → `succeeded` / `failed`). `VectorJobRunner.execute()` (in app/features/vector\_jobs/runner.py) reads the image from storage, calls the vectoriser in a thread, writes `results/{job_id}/vector.svg`, returns `{"files": {"svg": key}, "layers": ..., "accuracy": ...}`.
7. **Worker** — `app/features/vector_jobs/tasks.py`: `run_vector_job(job_id)` on queue `vector` with `acks_late=True`, `soft_time_limit=150`, `time_limit=180`, body `asyncio.run(build_vector_runner().run(job_id))`. Worker processes create their own engine with `NullPool` (no connections shared across fork). Compose gets a separate `worker-vector` service (`-Q vector -P prefork -c 2`).
8. **Migration** — `jobs` table with every column from the design doc (later columns nullable) and its indexes.
9. **API** — `POST /v1/vector-jobs` (only `source.type = "upload"` for now) returning `202` + `Location`; `GET /v1/jobs/{job_id}`; `GET /v1/jobs/{job_id}/files/{format}` → `302` to a signed URL with `Content-Disposition: attachment`, `409 invalid_state` if not succeeded, `404` if the format wasn't produced.

**Key code**

```python
# app/features/vector_jobs/tasks.py
@celery_app.task(name="vector.run", queue="vector", acks_late=True,
                 reject_on_worker_lost=True, soft_time_limit=150, time_limit=180)
def run_vector_job(job_id: str) -> None:
    asyncio.run(container.vector_runner().run(job_id))   # all logic lives in the runner

# app/features/jobs/adapters/celery_queue.py
class CeleryJobQueue:
    _tasks = {JobType.VECTOR: "vector.run", JobType.SKETCH: "sketch.run"}
    def enqueue(self, job: Job) -> None:
        celery_app.send_task(self._tasks[job.type], args=[job.id],
                             headers={"request_id": request_id.get()})
```

**Tests:** every pair in the 5 × 5 status table (allowed and refused); `VectorJobService` with fakes (happy path, unknown upload, enqueue happens only after commit); `VectorJobRunner` with `FakeVectorizer` (success, vectoriser error → `failed`, already-terminal job → no-op); API tests for 202, 404, 409; one integration test through a real worker; the golden test.

**Verify**

```bash
UPL=$(curl -s -F file=@jacket_flat.jpg localhost:8000/v1/uploads | jq -r .id)
JOB=$(curl -s -X POST localhost:8000/v1/vector-jobs -H 'Content-Type: application/json' \
      -d "{\"source\":{\"type\":\"upload\",\"upload_id\":\"$UPL\"}}" | jq -r .id)
watch -n2 "curl -s localhost:8000/v1/jobs/$JOB | jq '{status,stage,progress}'"
curl -L -o jacket.svg localhost:8000/v1/jobs/$JOB/files/svg   # open it in Illustrator
```

**Commit:** `feat(b2): vector jobs, worker, sketch2vector package, SVG download`

At this point the core product works end to end through the API.

## Slice B3 — Live progress over SSE

**Goal:** `GET /v1/jobs/{id}/events` streams the job's stage and percentage as Server-Sent Events, replaying the latest state first and closing after the end.

**Steps**

1. **Port** — `ProgressBus` with `publish(job_id, event)`, `last(job_id)`, and `subscribe(job_id) -> AsyncIterator[event]`. Event = `{seq, type, status, stage, progress, message}`.
2. **Adapter** — `RedisProgressBus`: publish to channel `job:{id}` and store the same event in `job:{id}:last` (TTL 1 h); `seq` from `INCR job:{id}:seq`.
3. **Runner** — wrap the vectoriser's `on_progress` so each stage change updates `Job.report()`, saves it at most once a second, and publishes an event (throttled to 4 a second). Publish `completed` or `failed` after the final commit.
4. **Endpoint** — `app/features/jobs/api.py`: a `StreamingResponse(media_type="text/event-stream")` generator that sends `last` first; returns at once if it's terminal; otherwise subscribes and yields events, sends `: ping` every 15 s, stops on a terminal event or client disconnect (`await request.is_disconnected()`). Headers: `Cache-Control: no-cache`, `X-Accel-Buffering: no`.
5. **Ordering and resume** — subscribe before reading last, so an event published in between is never lost (drop duplicates by seq); honour `Last-Event-ID`: if the stored `seq` is newer, send it straight away.

**Key code**

```python
async def event_stream(job_id: str, bus: ProgressBus, request: Request) -> AsyncIterator[str]:
    last = await bus.last(job_id)
    if last:
        yield sse(last)
        if last.is_terminal:
            return
    async for ev in bus.subscribe(job_id, heartbeat=15):
        if await request.is_disconnected():
            return
        yield sse(ev) if ev else ": ping\n\n"
        if ev and ev.is_terminal:
            return

def sse(ev: ProgressEvent) -> str:
    return f"id: {ev.seq}\nevent: {ev.type}\ndata: {ev.model_dump_json()}\n\n"
```

**Tests:** `Job.report()` never lowers progress; stream tests with a fake bus (replay, terminal close, heartbeat); integration test with real Redis and a worker emitting 4+ stages.

**Verify**

```bash
# start a vector job as in B2, then:
curl -N localhost:8000/v1/jobs/$JOB/events
# event: progress  data: {"stage":"tracing","progress":35,...}
# ...
# event: completed
```

**Commit:** `feat(b3): SSE job progress via Redis pub/sub`

## Slice B4 — Formats, vector options and layer summary

**Goal:** vector jobs accept options and produce SVG, PDF, EPS, a PNG preview and a ZIP; the job result lists path counts per layer.

**Steps**

1. **Dependencies** — `uv add cairosvg`; add `libcairo2` and `poppler-utils` to the worker image (`apt-get install -y --no-install-recommends`).
2. **Value object** — `VectorOptions` (Pydantic model + domain dataclass): `detect_stitching: bool = True`, `separate_hardware: bool = True`, `outer_line_fill: str | None = "#FFFFFF"` (hex colour validated), `keep_line_weights: bool = False`, `formats: list[ExportFormat] = all five`, no duplicates.
3. **Adapter mapping** — `Sketch2VectorAdapter` turns `VectorOptions` into the package's options: `detect_stitching=False` → the `no_dashes` switch, `keep_line_weights` → `keep_widths`, `separate_hardware=False` → hardware drawn as plain lines, `outer_line_fill=None` → no filled outer line. Add any switch the package is missing as a parameter, never as a global.
4. **Exporters (strategy + registry)** — `app/features/vector_jobs/adapters/exporters.py`:
   - `SvgExporter` — the SVG as UTF-8.
   - `PdfExporter` — `cairosvg.svg2pdf`.
   - `EpsExporter` — PDF from Cairo, then `pdftops -eps` (poppler) in a temp dir.
   - `PngExporter` — `cairosvg.svg2png(scale=2)` on a white background.
   - `ZipExporter` — the other requested files plus a `README.txt` naming the layers.
   - `ExporterRegistry.get(fmt)` raises `UnsupportedFormat` for anything unregistered.
5. **Runner** — after vectorising, report stage `exporting`, loop over `options.formats` through the registry (ZIP last), store each file under `results/{job_id}/vector.{ext}`, and put the keys, `layers` and `accuracy` in `job.result`.
6. **API** — `options` on `POST /v1/vector-jobs`; `GET /v1/config` returns defaults and allowed values; `files/{format}` serves every format with the right `Content-Type`.

**A limit to know:** Cairo-made PDF and EPS keep every path as editable vectors, but not the SVG's group names. The SVG is the file whose layers (`Garment_1`, `Stitching`, `Zippers`, `Buttons`) show up in Illustrator's Layers panel, so the download screen should recommend it for editing.

**Tests:** a unit test per exporter (output starts with the right magic bytes: `%PDF`, `%!PS-Adobe`, PNG signature, `PK`); registry test for unknown formats; option-mapping tests on the adapter; golden tests for two option sets (defaults, and `detect_stitching=false, outer_line_fill=null`); API tests for 422 on bad options and 404 for a format that wasn't requested.

**Verify**

```bash
JOB=$(curl -s -X POST localhost:8000/v1/vector-jobs -H 'Content-Type: application/json' -d '{
  "source": {"type": "upload", "upload_id": "'$UPL'"},
  "options": {"outer_line_fill": null, "formats": ["svg", "pdf", "eps", "png", "zip"]}
}' | jq -r .id)
# wait for status "succeeded", then:
curl -s localhost:8000/v1/jobs/$JOB | jq .result.layers
curl -L -o jacket.zip localhost:8000/v1/jobs/$JOB/files/zip && unzip -l jacket.zip
```

**Commit:** `feat(b4): exporters, vector options, layer summary`

## Slice B5 — AI sketch jobs (Gemini)

**Goal:** `POST /v1/sketch-jobs` turns a garment photo into up to 3 flat sketches (technical, clean, bold) using your fixed prompt; any option can then be converted with `POST /v1/vector-jobs` and `source.type = "sketch_option"`.

**Steps**

1. **Dependency and settings** — `uv add google-genai`; settings `gemini_api_key` (optional), `gemini_model` (default `gemini-2.5-flash-image`), `ai_enabled` (feature flag, default off until B6), `ai_cost_per_image_usd`.
2. **Prompt templates** — `app/features/sketch_jobs/prompts/technical_flat_v1.txt` holds your full prompt word for word (reference accuracy, unseen view, drawing style, layout). One small modifier file per style. `PromptBuilder.build(style, garment)` joins them; the template version is saved on the job for traceability.
3. **Domain** — `SketchStyle` enum, `SketchOption` entity, `SketchGenerator` port (`generate(image, mime, style, garment) -> bytes`), errors `AiRefused`, `AiUnavailable`, `AiTimeout`. Rule on `Job`: a sketch job succeeds if at least one option was made.
4. **Adapter** — `GeminiSketchGenerator`: call the async client (`client.aio.models.generate_content`) with the prompt text and the image as an inline part; take the first image part from the reply; map SDK errors (429, 5xx, timeouts) to `AiUnavailable` and a reply with no image to `AiRefused`. Check the exact SDK calls against the current Google Gen AI SDK docs when you build it. `FakeSketchGenerator` returns fixture PNGs and is used whenever no API key is set.
5. **Post-processing** — `normalise_sketch(png)`: flatten onto white, trim, pad to a square 1024 px canvas, save as PNG. It's a pure function, so it's easy to test.
6. **Use case** — `SketchJobService.create(upload_id, garment_type, styles)`: requires `ai_enabled`, checks the upload exists, creates a `queued` job with params, enqueues after commit.
7. **Worker (fan-out)** — `sketch.run` marks the job `running`, then starts a Celery `chord`: one `sketch.style` task per style on queue `ai` (thread pool, `-P threads -c 8`) and `sketch.finalize` as the callback. Each style task retries 3 times with backoff (2 s, 8 s, 30 s) on `AiUnavailable`, stores `sketches/{job_id}/{style}.png`, inserts a `sketch_options` row, and publishes progress. `finalize` decides `succeeded` (with `failed_styles`) or `failed`.
8. **Migration** — `sketch_options` table; `jobs.sketch_option_id` foreign key.
9. **API** — `POST /v1/sketch-jobs`; sketch result in `GET /v1/jobs/{id}` (`options` with signed `image_url`s, `failed_styles`); `GET /v1/sketch-options/{id}`; `source.type = "sketch_option"` added to the vector job's tagged union.

**Key code**

```python
# app/features/sketch_jobs/tasks.py
@celery_app.task(name="sketch.run", queue="ai")
def run_sketch_job(job_id: str) -> None:
    styles = asyncio.run(container.sketch_runner().start(job_id))   # marks running, returns styles
    chord(generate_style.s(job_id, s) for s in styles)(finalize_sketch_job.s(job_id))

@celery_app.task(name="sketch.style", queue="ai", bind=True, max_retries=3,
                 autoretry_for=(AiUnavailable,), retry_backoff=2, retry_backoff_max=30)
def generate_style(self, job_id: str, style: str) -> dict:
    return asyncio.run(container.sketch_runner().generate(job_id, SketchStyle(style)))

@celery_app.task(name="sketch.finalize", queue="ai")
def finalize_sketch_job(results: list[dict], job_id: str) -> None:
    asyncio.run(container.sketch_runner().finalize(job_id, results))
```

The style task catches its own final failure and returns `{"style": ..., "ok": false, "error": code}`, so a single failed style doesn't break the chord.

**Tests:** `PromptBuilder` snapshot tests; `normalise_sketch` tests; runner tests with `FakeSketchGenerator` for all-succeed, one-fails and all-fail; adapter tests on recorded replies (image, refusal, 429); one live test marked `live` (`RUN_LIVE_AI=1`) that makes a single real call.

**Verify** (with the fake: no key needed)

```bash
PHOTO=$(curl -s -F file=@jacket_photo.jpg localhost:8000/v1/uploads | jq -r .id)
SJOB=$(curl -s -X POST localhost:8000/v1/sketch-jobs -H 'Content-Type: application/json' \
       -d '{"upload_id":"'$PHOTO'","garment_type":"jacket"}' | jq -r .id)
curl -s localhost:8000/v1/jobs/$SJOB | jq '.result.options[] | {id, style}'
OPT=$(curl -s localhost:8000/v1/jobs/$SJOB | jq -r '.result.options[0].id')
curl -s -X POST localhost:8000/v1/vector-jobs -H 'Content-Type: application/json' \
     -d '{"source":{"type":"sketch_option","sketch_option_id":"'$OPT'"}}' | jq
```

Then set `GEMINI_API_KEY` and repeat once with the real model.

**Commit:** `feat(b5): AI sketch jobs with Gemini, chord fan-out, partial success`

## Slice B6 — Rate limits, AI budget, idempotency

**Goal:** per-IP limits on every costly route, a hard daily cap on Gemini spend that holds under concurrency, and safe retries of job requests. After this slice, `AI_ENABLED` can be turned on in shared environments.

**Steps**

1. **Client IP** — run Uvicorn/Gunicorn with `--forwarded-allow-ips` set to the reverse proxy only, and read `request.client.host`. Never parse `X-Forwarded-For` yourself.
2. **Rate limiter** — port `RateLimiter.hit(bucket, key) -> Decision(allowed, remaining, reset_at)`. `RedisRateLimiter`: sliding window in one Lua script (`ZREMRANGEBYSCORE`, `ZADD`, `ZCARD`, `EXPIRE`). Buckets and limits come from `Settings`: `uploads` 30/h, `sketch_jobs` 5/day, `vector_jobs` 30/h, `reads` 120/min.
3. **Where limits run** — services call `limiter.hit()` first and raise `RateLimited(retry_after)`; one middleware adds `RateLimit-Limit`, `RateLimit-Remaining` and `Retry-After` to responses. Reads (`GET /jobs`, `/events`) use a FastAPI dependency.
4. **AI budget** — port `AiBudget` with `reserve(calls) -> Reservation` and `settle(reservation, used)`. `RedisAiBudget`: key `ai:budget:{YYYY-MM-DD}` in UTC; the Lua script checks `spent + reserved + calls × cost ≤ cap` before reserving, all in one step. `SketchJobService` reserves 3 calls before queueing; `finalize` settles the calls actually made and releases the rest.
5. **Idempotency** — read the `Idempotency-Key` header (max 64 chars) on `POST /v1/sketch-jobs` and `/v1/vector-jobs`. Store it with a SHA-256 of the canonical request body on the job. A repeat with the same body returns the existing job (`202`, same id); a different body raises `IdempotencyConflict` (`409`). The unique index `(client_ip_hash, idempotency_key)` settles races between two parallel requests.
6. **Usage history** — migration `ai_usage_daily`; a `maintenance` beat task copies the Redis counters into it every hour.
7. **Errors** — `rate_limited` (429), `ai_budget_exhausted` (503), `idempotency_conflict` (409), all as problem+json with a human `detail` (for example "You can generate 5 sketch sets a day. Try again in 3 h 12 min.").

**Tests:** limiter against real Redis, including window edges; budget concurrency test: 50 tasks racing for a budget of 3 calls, exactly one reservation wins; idempotency tests (same body, different body, parallel duplicates); API tests for headers and problem bodies.

**Verify**

```bash
for i in $(seq 1 6); do
  curl -s -o /dev/null -w "%{http_code}\n" -X POST localhost:8000/v1/sketch-jobs \
       -H 'Content-Type: application/json' -d '{"upload_id":"'$PHOTO'"}'
done   # 202 × 5, then 429 with Retry-After

K=$(uuidgen)
curl -s -X POST localhost:8000/v1/vector-jobs -H "Idempotency-Key: $K" -H 'Content-Type: application/json' \
     -d '{"source":{"type":"upload","upload_id":"'$UPL'"}}' | jq -r .id   # same id
curl -s -X POST localhost:8000/v1/vector-jobs -H "Idempotency-Key: $K" -H 'Content-Type: application/json' \
     -d '{"source":{"type":"upload","upload_id":"'$UPL'"}}' | jq -r .id   # twice
```

**Commit:** `feat(b6): rate limits, daily AI budget, idempotency keys`

## Slice B7 — Cancel, stuck jobs, cleanup

**Goal:** jobs can be canceled, can't hang forever, survive a worker crash, and everything is deleted 24 hours after upload.

**Steps**

1. **Cancel** — `POST /v1/jobs/{id}/cancel`: `JobQueryService.cancel()` moves `queued` or `running` to `canceled` (`409 invalid_state` if already terminal), commits, publishes a `canceled` event, and calls `celery_app.control.revoke(task_id)` for queued tasks. Store the Celery task id on the job when enqueuing.
2. **Cooperative stop** — the runner checks `job_is_canceled(job_id)` (a cheap Redis flag `job:{id}:cancel`) between stages and raises `JobCanceled`; partial result files are deleted. The vectoriser's progress callback also checks the flag, so a long trace stops at its next stage.
3. **Crash safety** — already-set `acks_late` plus `reject_on_worker_lost=True` put a dead worker's task back on the queue; the idempotent runner (skip terminal jobs) makes the redelivery safe.
4. **Stuck-job sweep** — Celery beat (new `beat` service in compose) runs `maintenance.sweep_stuck` every 5 minutes: any job `running` longer than its hard limit + 60 s becomes `failed` with `worker_timeout`. The state machine stops a late worker from reviving it.
5. **Retention** — `maintenance.cleanup` every hour: select uploads and jobs with `expires_at < now()` in batches of 200, `delete_prefix` their R2 folders, delete the rows (sketch options cascade). Expired ids return `404 not_found`. Use `SELECT … FOR UPDATE SKIP LOCKED` so two runs never fight.
6. **R2 backstop** — a bucket lifecycle rule deleting objects older than 2 days, applied once with a small script (`scripts/apply_lifecycle.py`) that also works on MinIO.

**Tests:** cancel from each state; runner stops on the cancel flag and leaves no files; sweep and cleanup with a fake `Clock`; integration test that kills the worker container mid-job and checks the job finishes exactly once; concurrent cleanup runs don't error.

**Verify**

```bash
# start a fresh vector job as in B2 (JOB=...), then straight away:
curl -s -X POST localhost:8000/v1/jobs/$JOB/cancel | jq .status        # "canceled"
curl -i -X POST localhost:8000/v1/jobs/$JOB/cancel                     # 409
# retention: set FILE_TTL_HOURS=0, restart, upload, then
docker compose exec worker celery -A app.workers.celery_app call maintenance.cleanup
curl -i localhost:8000/v1/uploads/$UPL                                 # 404
```

**Commit:** `feat(b7): cancel, stuck-job sweep, retention cleanup`

## Slice B8 — Production readiness

**Goal:** the API runs on one small server behind HTTPS, with metrics, alerts, backups and a tested load profile.

**Steps**

1. **Process model** — API: `gunicorn app.main:create_app --factory -k uvicorn.workers.UvicornWorker -w 2 --forwarded-allow-ips=<proxy ip>`. Workers: `worker-ai` (`-Q ai -P threads -c 8`), `worker-vector` (`-Q vector -P prefork -c <cores> --max-tasks-per-child 50`), `worker-maint` (`-Q maintenance -c 1`), `beat` (one instance only).
2. **Reverse proxy** — Caddy in front with automatic HTTPS, `request_body max_size 21MB`, and buffering turned off for `/v1/jobs/*/events`.
3. **Security** — CORS limited to the web app's origin; headers `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Content-Security-Policy: default-src 'none'` on API responses; OpenAPI docs (`/docs`) off when `env=production`, or behind basic auth.
4. **Metrics** — `uv add prometheus-fastapi-instrumentator`; expose `/metrics` on an internal port only. Custom counters and histograms: `jobs_total{type,status}`, `job_duration_seconds{type}`, `gemini_calls_total{outcome}`, `ai_budget_remaining_usd`.
5. **Alerts** — job failure rate > 10% over 15 min; AI budget > 80% used; `/readyz` failing for 2 min; queue length of `vector` > 50. Sentry's free tier for exceptions is optional (`SENTRY_DSN`).
6. **Backups** — nightly `pg_dump` to R2 (`backups/`, kept 14 days by lifecycle rule). Restore once into a scratch database and write the steps in the runbook.
7. **Load test** — `tests/load/locustfile.py`: users upload a small flat sketch, create a vector job, follow SSE, download the SVG. Targets: 50 concurrent users, no lost jobs, `POST /v1/vector-jobs` p95 < 300 ms, `/healthz` < 100 ms with 200 open SSE streams.
8. **Deploy** — `docker-compose.prod.yml` with pinned image tags; `make deploy TAG=...` pulls, runs `migrate`, then restarts services; `make rollback TAG=<previous>`. A smoke test runs after each deploy (`/readyz`, an upload, a tiny vector job).
9. **Runbook** — `docs/runbook.md`: deploy, roll back, rotate R2 and Gemini keys, raise limits or the AI cap, find logs for a `request_id`, drain a worker.

**Verify:** the Locust run meets its targets; `/metrics` shows job counters moving during it; forcing a worker failure fires the failure-rate alert; a deploy and a rollback each take one command.

**Commit:** `chore(b8): production config, metrics, load test, runbook`

## Final state

After B8 the backend serves both flows through 12 endpoints, runs on one server with Docker Compose, and is ready for the Next.js app to plug in through a TypeScript client generated from `/openapi.json`.

**What it does**

- Takes a JPG/PNG upload, validates it, strips metadata, and tells photos from flat sketches.
- Flow B: turns a flat sketch into a layered SVG (garment outer lines with stitching, zippers and buttons as their own groups) plus PDF, EPS, PNG and ZIP.
- Flow A: turns a photo into up to 3 Gemini flat sketches, any of which converts like flow B.
- Streams live progress over SSE; supports cancel; survives worker crashes; fails stuck jobs.
- Stops abuse and overspend with per-IP limits, a daily AI cap and idempotency keys.
- Deletes everything after 24 hours.

**Release checklist**

- [ ] Step 0 — project scaffold, `make check` green
- [ ] B0 — compose up, `/healthz` and `/readyz` with Celery round-trip
- [ ] B1 — uploads, validation chain, image-kind detection
- [ ] B2 — vector jobs, `sketch2vector` package, golden test, SVG download
- [ ] B3 — SSE progress with replay and resume
- [ ] B4 — PDF, EPS, PNG, ZIP; vector options; layer summary
- [ ] B5 — Gemini sketch jobs with partial success
- [ ] B6 — rate limits, AI budget, idempotency; `AI_ENABLED` turned on
- [ ] B7 — cancel, stuck-job sweep, 24 h cleanup, R2 lifecycle rule
- [ ] B8 — metrics, alerts, backups, load test, deploy and rollback
- [ ] Export `openapi.json` and hand it to the web app work
