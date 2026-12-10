# Flat to Vector — API Reference

What the API does **today**, as built. `docs/design.md` describes the target design; this file describes what is merged on `master`. It is updated in the same commit as any endpoint change.

- **Base URL (local):** `http://localhost:8000`
- **Interactive docs:** `http://localhost:8000/docs` (Swagger), schema at `/openapi.json`
- **Last updated:** slice B1 (tag `b1`)

| Method | Path | Purpose | Since |
| --- | --- | --- | --- |
| GET | `/healthz` | Liveness: the process is up | B0 |
| GET | `/readyz` | Readiness: every dependency answers | B0 |
| POST | `/v1/uploads` | Upload a JPG/PNG image | B1 |
| GET | `/v1/uploads/{upload_id}` | Fetch an upload's details | B1 |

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
| 409 | `invalid_state` | Action not allowed in the resource's current state (used from B2) |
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

## Changelog

| Slice | Change |
| --- | --- |
| B0 | `GET /healthz`, `GET /readyz` |
| B1 | `POST /v1/uploads`, `GET /v1/uploads/{upload_id}`; `declared_kind` is a required field (deviation from `docs/design.md`, where the kind was only detected) |
