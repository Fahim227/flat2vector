# Flat to Vector — API Reference

What the API does **today**, as built. `docs/design.md` describes the target design; this file describes what is merged on `master`. It is updated in the same commit as any endpoint change.

- **Base URL (local):** `http://localhost:8000`
- **Interactive docs:** `http://localhost:8000/docs` (Swagger), schema at `/openapi.json`
- **Last updated:** slice B2 (tag `b2`)

| Method | Path | Purpose | Since |
| --- | --- | --- | --- |
| GET | `/healthz` | Liveness: the process is up | B0 |
| GET | `/readyz` | Readiness: every dependency answers | B0 |
| POST | `/v1/uploads` | Upload a JPG/PNG image | B1 |
| GET | `/v1/uploads/{upload_id}` | Fetch an upload's details | B1 |
| POST | `/v1/vector-jobs` | Start converting an upload to SVG | B2 |
| GET | `/v1/jobs/{job_id}` | Poll a job's status and result | B2 |
| GET | `/v1/jobs/{job_id}/files/{format}` | Download a finished job's file | B2 |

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
| 400 | `invalid_image` | Empty file, file can't be decoded, wrong dimensions, too many pixels |
| 404 | `not_found` | Unknown or expired resource |
| 409 | `invalid_state` | Files requested before the job succeeded |
| 413 | `file_too_large` | File over 20 MB, or request body over 21 MB |
| 415 | `unsupported_media_type` | File bytes are not JPG or PNG |
| 422 | `validation_error` | Missing or invalid request field; the body adds `errors: [{loc, msg, type}]` |
| 500 | `internal_error` | Unexpected server error (details only in the logs) |
| 503 | `service_unavailable` | `/readyz` when a dependency is down |

**CORS.** Origins from the `CORS_ORIGINS` setting; methods `GET`, `POST`; exposed headers `X-Request-Id`, `Location`, `Retry-After`.

**Times** are UTC, ISO 8601 with a `Z` suffix (`2026-12-11T11:55:47Z`).

---

## GET /healthz

Liveness check. No dependencies are called.

```bash
curl -i localhost:8000/healthz
```

**200**

```json
{ "status": "ok" }
```

## GET /readyz

Checks `database` (`SELECT 1`), `redis` (`PING`), `storage` (bucket exists, or local directory writable) and `worker` (a Celery `ping` round trip) in parallel, 2 s each. Each check is `"up"` or `"down"`.

```bash
curl -i localhost:8000/readyz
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
curl -s -F file=@jacket_1.jpeg -F declared_kind=flat_sketch localhost:8000/v1/uploads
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

**Errors:** 400 `invalid_image`, 413 `file_too_large`, 415 `unsupported_media_type`, 422 `validation_error` (missing `file`, or `declared_kind` missing / not one of the two values).

> **Known limitation (local Docker):** `preview_url` is signed for `minio:9000`, a hostname only reachable inside Docker. A public storage URL setting is still to come.

## GET /v1/uploads/{upload_id}

Returns the same body as the `201` above, with a freshly signed `preview_url`.

```bash
curl -s localhost:8000/v1/uploads/upl_as0OYb1H5mi5Lo3QcmLoDn
```

**200** — the upload. **404** `not_found` — unknown id, malformed id, or expired upload.

---

## Jobs

Conversions run in the background as **jobs**. Creating one returns `202` straight away; poll `GET /v1/jobs/{job_id}` until `status` is terminal, then download the file.

The vector conversion runs the project's `sketch2vector_v3.py` with its default settings. There are no options in B2.

**Status**

| `status` | Meaning | Can become |
| --- | --- | --- |
| `queued` | Waiting for a worker | `running`, `canceled` |
| `running` | A worker is converting | `succeeded`, `failed`, `canceled`, `queued` (worker lost, retried once) |
| `succeeded` | Done; `result.files` lists the downloads | — (terminal) |
| `failed` | Done; `error` says why | — (terminal) |
| `canceled` | Stopped (no cancel endpoint yet) | — (terminal) |

**Progress.** In B2 a poll sees `queued` / `null` / `0` → `running` / `preparing` / `0` → `succeeded` / `done` / `100`. Live stages and percentages come in B3.

**Job failures are not HTTP errors.** `GET /v1/jobs/{job_id}` still returns `200`; the job has `status: "failed"` and an `error`:

```json
{ "code": "vectorize_timeout", "detail": "…" }
```

| `error.code` | When |
| --- | --- |
| `source_not_found` | The upload expired or its file is gone by the time the worker starts |
| `vectorize_failed` | The vectoriser exited with an error |
| `vectorize_timeout` | The vectoriser ran longer than 140 s |
| `worker_lost` | The worker died twice while running this job |
| `internal_error` | Any other unexpected error (details only in the logs) |

**Expiry.** A job and its files expire `FILE_TTL_HOURS` (default 24 h) after it was created; after that every job endpoint returns `404`.

## POST /v1/vector-jobs

Starts converting an upload to a layered SVG. It works for uploads declared `flat_sketch` and also for uploads declared `photo`.

**Request** — `application/json`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `source.type` | string | yes | `"upload"` (the only source in B2) |
| `source.upload_id` | string | yes | An id from `POST /v1/uploads` |

Unknown fields are rejected with `422`.

```bash
curl -si -X POST localhost:8000/v1/vector-jobs -H 'Content-Type: application/json' \
     -d '{"source":{"type":"upload","upload_id":"upl_H9DBsQ5O2plA24igwlkyOP"}}'
```

**202**, with `Location: /v1/jobs/job_sWlYg5CvfaxpPFmoeC19IE`

```json
{
  "id": "job_sWlYg5CvfaxpPFmoeC19IE",
  "type": "vector",
  "status": "queued",
  "stage": null,
  "progress": 0,
  "created_at": "2026-12-10T18:35:53Z",
  "finished_at": null,
  "result": null,
  "error": null
}
```

**Errors:** 404 `not_found` (unknown or expired upload), 422 `validation_error` (for example a missing `source`).

## GET /v1/jobs/{job_id}

```bash
curl -s localhost:8000/v1/jobs/job_sWlYg5CvfaxpPFmoeC19IE
```

**200** — the queued body is shown above; this is the same job once it has succeeded (17 s later):

```json
{
  "id": "job_sWlYg5CvfaxpPFmoeC19IE",
  "type": "vector",
  "status": "succeeded",
  "stage": "done",
  "progress": 100,
  "created_at": "2026-12-10T18:35:53Z",
  "finished_at": "2026-12-10T18:36:10Z",
  "result": { "files": { "svg": "/v1/jobs/job_sWlYg5CvfaxpPFmoeC19IE/files/svg" } },
  "error": null
}
```

| Field | Meaning |
| --- | --- |
| `id` | `job_` + 22 characters |
| `type` | `vector` |
| `status` | See the status table above |
| `stage` | `null` while queued, then `preparing`, then `done` |
| `progress` | 0–100 |
| `created_at`, `finished_at` | `finished_at` is `null` until the job is terminal |
| `result` | Only when `succeeded`: `files` maps each format to its download path |
| `error` | Only when `failed`: `{code, detail}` |

**404** `not_found` — unknown, malformed or expired job id.

## GET /v1/jobs/{job_id}/files/{format}

Downloads a finished job's file. Only `svg` exists in B2.

```bash
curl -si localhost:8000/v1/jobs/job_sWlYg5CvfaxpPFmoeC19IE/files/svg
```

**302** to a signed link, valid 15 minutes. Following it returns the file with `Content-Type: image/svg+xml` and `Content-Disposition: attachment; filename="job_sWlYg5CvfaxpPFmoeC19IE.svg"`. The SVG has one group per garment (`Garment_1`, `Garment_2`, …, each with `_Outlines`, `_Seams`, `_Stitching`, `_Fine_Lines` and, where present, `_Fills`) plus `Buttons` and `Zippers`.

**Errors**, checked in this order:
1. **404** `not_found` — unknown job.
2. **409** `invalid_state` — the job has not succeeded yet.
3. **404** `not_found` — the job has no file in that format (for example `pdf`).

> **Known limitation (local Docker):** the redirect points at `minio:9000`, only reachable inside Docker. To fetch it locally, follow the link from a container:
> ```bash
> LOC=$(curl -s -o /dev/null -w '%{redirect_url}' localhost:8000/v1/jobs/$JOB/files/svg)
> docker compose exec -T api python -c "import sys,urllib.request as u; sys.stdout.buffer.write(u.urlopen(sys.argv[1]).read())" "$LOC" > out.svg
> ```

---

## Changelog

| Slice | Change |
| --- | --- |
| B0 | `GET /healthz`, `GET /readyz` |
| B1 | `POST /v1/uploads`, `GET /v1/uploads/{upload_id}`; `declared_kind` is a required field (deviation from `docs/design.md`, where the kind was only detected) |
| B2 | `POST /v1/vector-jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/files/{format}` (`svg` only). Deviations from `docs/design.md`: no `events_url`, `options`, `sketch_option` or `warnings` yet; `result` exposes only `files`; job error codes `source_not_found`, `vectorize_failed`, `vectorize_timeout`, `worker_lost`, `internal_error`; `/readyz` does not check the vector worker |
