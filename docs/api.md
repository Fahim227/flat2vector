# Flat to Vector — API Reference

What the API does **today**, as built. `docs/design.md` describes the target design; this file describes what is merged on `master`. It is updated in the same commit as any endpoint change.

- **Base URL (local):** `http://localhost:8000`
- **Interactive docs:** `http://localhost:8000/docs` (Swagger), schema at `/openapi.json`
- **Last updated:** slice B4 (tag `b4`)

| Method | Path | Purpose | Since |
| --- | --- | --- | --- |
| GET | `/healthz` | Liveness: the process is up | B0 |
| GET | `/readyz` | Readiness: every dependency answers | B0 |
| POST | `/v1/uploads` | Upload a JPG/PNG image | B1 |
| GET | `/v1/uploads/{upload_id}` | Fetch an upload's details | B1 |
| GET | `/v1/config` | Option defaults and allowed values for the UI | B4 |
| POST | `/v1/vector-jobs` | Start converting an upload to SVG, PDF, EPS, PNG and ZIP | B2 |
| GET | `/v1/jobs/{job_id}` | Poll a job's status and result | B2 |
| GET | `/v1/jobs/{job_id}/files/{format}` | Download a finished job's file | B2 |
| GET | `/v1/jobs/{job_id}/events` | Live job progress (Server-Sent Events) | B3 |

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

Conversions run in the background as **jobs**. Creating one returns `202` straight away. Follow it live with `GET /v1/jobs/{job_id}/events` (SSE), or poll `GET /v1/jobs/{job_id}` until `status` is terminal, then download the file.

The vector conversion runs the project's `sketch2vector_v3.py`. Which settings it uses and which files it produces is chosen with the optional `options` of `POST /v1/vector-jobs`.

**Status**

| `status` | Meaning | Can become |
| --- | --- | --- |
| `queued` | Waiting for a worker | `running`, `canceled` |
| `running` | A worker is converting | `succeeded`, `failed`, `canceled`, `queued` (worker lost, retried once) |
| `succeeded` | Done; `result.files` lists the downloads | — (terminal) |
| `failed` | Done; `error` says why | — (terminal) |
| `canceled` | Stopped (no cancel endpoint yet) | — (terminal) |

**Progress.** A job reports a `stage` and a `progress` (0–100). The stage list for vector jobs is in the events section below. `GET /v1/jobs/{job_id}` shows the latest stage and progress saved to the database (saved at most once a second while running); the events stream is the live view.

**Job failures are not HTTP errors.** `GET /v1/jobs/{job_id}` still returns `200`; the job has `status: "failed"` and an `error`:

```json
{ "code": "vectorize_timeout", "detail": "…" }
```

| `error.code` | When |
| --- | --- |
| `source_not_found` | The upload expired or its file is gone by the time the worker starts |
| `vectorize_failed` | The vectoriser exited with an error |
| `vectorize_timeout` | The vectoriser ran longer than 140 s |
| `export_failed` | Creating the PDF, EPS, PNG or ZIP file failed |
| `unsupported_format` | The server has no exporter for a requested format (a server misconfiguration, not a client error) |
| `worker_lost` | The worker died twice while running this job |
| `internal_error` | Any other unexpected error (details only in the logs) |

**Expiry.** A job and its files expire `FILE_TTL_HOURS` (default 24 h) after it was created; after that every job endpoint returns `404`.

## POST /v1/vector-jobs

Starts converting an upload to a layered SVG and the other formats you ask for. It works for uploads declared `flat_sketch` and also for uploads declared `photo`.

**Request** — `application/json`

| Field | Type | Required | Notes |
| --- | --- | --- | --- |
| `source.type` | string | yes | `"upload"` (the only source for now) |
| `source.upload_id` | string | yes | An id from `POST /v1/uploads` |
| `options` | object | no | Omit it for all defaults. `null` is rejected |

`options` fields (all optional; `GET /v1/config` returns the defaults):

| Field | Type | Default | Script flag | Meaning |
| --- | --- | --- | --- | --- |
| `detect_stitching` | boolean | `true` | `false` → `--no-dashes` | Rebuild dashed top-stitching as dashed paths. `false`: no `Stitching` groups and no `stroke-dasharray` in the SVG |
| `separate_hardware` | boolean | `true` | `false` → `--no-details` | Zippers and buttons as their own groups (`false`: traced as plain lines, no `Zippers`/`Buttons` groups) |
| `keep_line_weights` | boolean | `false` | `true` → `--keep-widths` | Keep each line's measured width instead of one weight per layer |
| `formats` | list of strings | `["svg","pdf","eps","png","zip"]` | none (our exporters) | Files to produce: `svg`, `pdf`, `eps`, `png`, `zip`. `zip` bundles the other requested formats |

**Validation** (all `422 validation_error`): unknown fields (including `outer_line_fill`, see the changelog), a boolean sent as anything else (`"yes"`, `1`), `formats` empty, with a duplicate or with an unknown value (`"dxf"`). The order of `formats` is kept in the stored job but does not matter: files are always produced in the order svg, pdf, eps, png, zip.

```bash
curl -si -X POST localhost:8000/v1/vector-jobs -H 'Content-Type: application/json' \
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

**Errors:** 404 `not_found` (unknown or expired upload), 422 `validation_error` (for example a missing `source` or an invalid option).

## GET /v1/jobs/{job_id}

```bash
curl -s localhost:8000/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz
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
| `type` | `vector` |
| `status` | See the status table above |
| `stage` | `null` while queued, then the stages in the events section (`preparing` … `done`) |
| `progress` | 0–100 |
| `created_at`, `finished_at` | `finished_at` is `null` until the job is terminal |
| `result` | Only when `succeeded`; fields below |
| `error` | Only when `failed`: `{code, detail}` |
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

**404** `not_found` — unknown, malformed or expired job id.

## GET /v1/jobs/{job_id}/files/{format}

Downloads a finished job's file. `format` is one of the formats requested in `options.formats` (all five by default).

```bash
curl -si localhost:8000/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/files/pdf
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
1. **404** `not_found` — unknown job.
2. **409** `invalid_state` — the job has not succeeded yet.
3. **404** `not_found` — the job has no file in that format (it was not requested).

> **Known limitation (local Docker):** the redirect points at `minio:9000`, only reachable inside Docker. To fetch it locally, follow the link from a container:
> ```bash
> LOC=$(curl -s -o /dev/null -w '%{redirect_url}' localhost:8000/v1/jobs/$JOB/files/svg)
> docker compose exec -T api python -c "import sys,urllib.request as u; sys.stdout.buffer.write(u.urlopen(sys.argv[1]).read())" "$LOC" > out.svg
> ```

## GET /v1/jobs/{job_id}/events

Live progress of a job as **Server-Sent Events** (`text/event-stream`). It works for any job, in any state. The stream ends by itself after the last event, so a client that is not an `EventSource` can simply read until the connection closes.

```bash
curl -N -i localhost:8000/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events
```

A real run for `jacket_1.jpeg` with all five formats, connected right after the job was created (the worker had not started yet, so the first event is the database snapshot with `id: 0`):

```
id: 0
event: progress
data: {"seq":0,"type":"progress","status":"queued","stage":null,"progress":0,"message":null,"job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 1
event: progress
data: {"seq":1,"type":"progress","status":"running","stage":"preparing","progress":0,"message":"Preparing","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 2
event: progress
data: {"seq":2,"type":"progress","status":"running","stage":"ink","progress":5,"message":"Ink","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 3
event: progress
data: {"seq":3,"type":"progress","status":"running","stage":"centre_lines","progress":15,"message":"Centre lines","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 4
event: progress
data: {"seq":4,"type":"progress","status":"running","stage":"stitching","progress":35,"message":"Weights, stitching, details","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 5
event: progress
data: {"seq":5,"type":"progress","status":"running","stage":"curves","progress":60,"message":"Curves","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 6
event: progress
data: {"seq":6,"type":"progress","status":"running","stage":"writing","progress":85,"message":"Writing SVG","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 7
event: progress
data: {"seq":7,"type":"progress","status":"running","stage":"exporting","progress":90,"message":"Exporting files","job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}

id: 8
event: completed
data: {"seq":8,"type":"completed","status":"succeeded","stage":"done","progress":100,"message":null,"job_url":"/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz"}
```

After the `completed` event the server closes the connection.

**Event types** (the SSE `event:` field, repeated in `data.type`)

| `type` | Meaning | Last event? |
| --- | --- | --- |
| `progress` | The job is queued or running; `stage` and `progress` moved | no |
| `completed` | The job succeeded; download from `result.files` on the job | yes |
| `failed` | The job failed; `message` is the error detail (`GET /v1/jobs/{job_id}` has the error `code`) | yes |
| `canceled` | The job was canceled (no cancel endpoint yet) | yes |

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
| progress | `ink` | 5 | Ink |
| progress | `centre_lines` | 15 | Centre lines |
| progress | `stitching` | 35 | Weights, stitching, details |
| progress | `curves` | 60 | Curves |
| progress | `writing` | 85 | Writing SVG |
| progress | `exporting` | 90 | Exporting files (the vectoriser has finished; PDF, EPS, PNG and ZIP are made and every file is stored) |
| completed | `done` | 100 | `null` |

`done` / 100 arrives only with the `completed` event (before B4 there was also a `done` progress event). A failed job ends with a `failed` event that keeps the stage and progress it had reached. Progress events are rate limited (about 4 a second) and several quick updates of the same stage are merged, but a stage is never skipped.

**What the server sends when you connect**
- The latest event it has for the job (kept in Redis for 1 hour). If the job has already finished you get exactly one event, the terminal one, and the stream closes.
- If there is no stored event (the job is still queued, or the record expired), you get one snapshot built from the database with `id: 0`. A finished job gets its terminal event this way.
- Then live events, until a terminal one.
- A `: ping` comment line every 15 seconds of silence. Each time, the server also re-checks the database; if the job has finished it sends the terminal event and closes, so a lost update cannot leave a client waiting for ever.

**Resuming.** An `EventSource` that reconnects sends `Last-Event-ID`. Events with an id up to that value are not sent again, but a terminal event is always sent, so a reconnecting client still learns how the job ended. An empty or invalid `Last-Event-ID` is ignored.

```bash
curl -N -H 'Last-Event-ID: 2' localhost:8000/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events   # ids 3 … 8 only
curl -N -H 'Last-Event-ID: 3' localhost:8000/v1/jobs/job_e8zIrDllhjOfXy1EWFIYaz/events   # finished job: only id 8, completed
```

**Redis down.** There is no `503`. The stream sends the job's current state from the database and closes; for a running job the client reconnects and gets another snapshot (this is polling). If Redis fails while you are connected, the stream closes and `EventSource` reconnects with `Last-Event-ID`.

**Response headers:** `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache`, `X-Accel-Buffering: no` (so nginx does not buffer), plus `X-Request-Id`. There is no rate limit on this endpoint yet.

**404** `not_found` (problem+json, nothing is streamed) — unknown, malformed or expired job id.

---

## GET /v1/config

Defaults and allowed values for the vector options, so a UI can build its form without hard-coding them. Only vector options for now.

```bash
curl -s localhost:8000/v1/config
```

**200**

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
  }
}
```

---

## Changelog

| Slice | Change |
| --- | --- |
| B0 | `GET /healthz`, `GET /readyz` |
| B1 | `POST /v1/uploads`, `GET /v1/uploads/{upload_id}`; `declared_kind` is a required field (deviation from `docs/design.md`, where the kind was only detected) |
| B2 | `POST /v1/vector-jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/files/{format}` (`svg` only). Deviations from `docs/design.md`: no `events_url`, `options`, `sketch_option` or `warnings` yet; `result` exposes only `files`; job error codes `source_not_found`, `vectorize_failed`, `vectorize_timeout`, `worker_lost`, `internal_error`; `/readyz` does not check the vector worker |
| B3 | `GET /v1/jobs/{job_id}/events` (SSE live progress over Redis pub/sub); `events_url` added to the job body. Deviations from `docs/design.md`: stages are the vectoriser's own (`preparing`, `ink`, `centre_lines`, `stitching`, `curves`, `writing`, `done`) rather than the design list; every event carries `seq, type, status, stage, progress, message, job_url`; a job's `stage`/`progress` in the database now follow the live progress |
| B4 | `options` on `POST /v1/vector-jobs`, formats `pdf`, `eps`, `png`, `zip` on the files endpoint, `GET /v1/config`, `result.garments`, `result.layers`, `result.accuracy`; job error codes `export_failed`, `unsupported_format`. Deviations from `docs/design.md`: `outer_line_fill` is not supported (the script has no switch for it, so sending it is a `422`); `accuracy` is `{line_f1}` read from the script's `--report` (`null` if the report line is missing); `layers` is a list of `{name, paths}` in a fixed order with empty layers left out, and `garments` is a separate field; the `done` / 100 progress event is replaced by `exporting` / 90 (`done` now only comes with `completed`); the ZIP layout is flat plus `README.txt`; PNG is capped at 4096 px on the longest side; `/v1/config` only has the vector options (no limits, garment types or styles yet) |
