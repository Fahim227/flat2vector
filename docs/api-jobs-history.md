# Flat to Vector — Job history and running jobs (frontend guide)

**Last updated:** post-B8 (admin jobs), 2026-12-25. The full reference is [`api.md`](api.md) (section "GET /v1/jobs"); this page is the short version for the web app. The examples below are real responses from the local stack.

## What it is

`GET /v1/jobs` returns the jobs this browser started (vector conversions and AI sketch jobs), newest first, with status and progress. Use it for a "My jobs" panel: the running jobs and the history of finished, failed and canceled ones. There are no accounts, so a job belongs to an anonymous **client id** that the browser creates once.

## The `X-Client-Id` header

1. Generate the id once and keep it:

```js
function clientId() {
  let id = localStorage.getItem("clientId");
  if (!id) {
    id = crypto.randomUUID(); // 36 characters, fits the 22 to 64 rule
    localStorage.setItem("clientId", id);
  }
  return id;
}
```

2. Send it as `X-Client-Id` on **`POST /v1/vector-jobs`**, **`POST /v1/sketch-jobs`** and **`GET /v1/jobs`**:

```js
fetch("/v1/jobs?status=queued&status=running", { headers: { "X-Client-Id": clientId() } });
```

Rules:

- Format: 22 to 64 characters from `A-Z a-z 0-9 _ -`. Anything else is `422` (on a create endpoint no job is created).
- **Jobs created without the header work normally but never appear in the list.** Send it on every create.
- `GET /v1/jobs` requires it (`422` when missing).
- It is a secret: do not put it in URLs, logs or analytics. Anyone with the id can list that browser's jobs. The server stores only a hash.
- It is per browser. Clearing site data, private windows and other devices start with an empty list. Jobs still open by id (`GET /v1/jobs/{id}`).
- CORS: the header is allowed from the configured origins, no extra setup.

## GET /v1/jobs

| Parameter | In | Default | Notes |
| --- | --- | --- | --- |
| `X-Client-Id` | header | required | See above |
| `status` | query, repeat it | all | `queued`, `running`, `succeeded`, `failed`, `canceled`. `?status=queued&status=running` means active jobs |
| `type` | query | both | `vector` or `sketch` |
| `created_after` | query | none | ISO 8601 **with** offset (`2026-12-24T00:00:00Z`), inclusive |
| `created_before` | query | none | Same, exclusive. `created_after >= created_before` gives an empty list |
| `limit` | query | 20 | 1 to 100 |
| `cursor` | query | none | The `next_cursor` of the previous page |

- **Sorting:** newest first (`created_at`, then `id`), always. There is no other sort.
- **Pagination:** the answer is `{"items": [...], "next_cursor": "..." | null}`. While `next_cursor` is a string there is more; send it as `cursor` with **the same filters** (the cursor does not remember them). `null` means the last page. Treat the cursor as opaque. Do not page by offset.
- **Rate limit:** counts as one read in the shared `reads` bucket, 120 per minute per IP. Responses carry `RateLimit-Limit` and `RateLimit-Remaining`. Over the limit: `429 rate_limited` with `Retry-After`.
- **Retention:** a job and its files are deleted 24 hours after creation (`expires_at` on each item), so the history is the last 24 hours. Older jobs are gone from the list and from `GET /v1/jobs/{id}`. For a longer history the frontend has to keep its own copy.

### List item

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Job id |
| `url` | string | `/v1/jobs/{id}`: the full job (layers, accuracy, signed sketch images) |
| `events_url` | string | `/v1/jobs/{id}/events` (Server-Sent Events) |
| `type` | `vector` \| `sketch` | |
| `status` | string | `queued`, `running`, `succeeded`, `failed`, `canceled` |
| `stage` | string \| null | `null` while queued |
| `progress` | integer | 0 to 100 |
| `created_at` | string | UTC, `Z` suffix |
| `started_at` | string \| null | `null` while queued |
| `finished_at` | string \| null | `null` until it ends |
| `expires_at` | string | When the job and its files are deleted |
| `source` | object | `{type, upload_id, sketch_option_id}`; `type` is `upload` or `sketch_option` (a conversion of an AI sketch). `upload_id` is always the original upload |
| `files` | object \| null | Succeeded vector job: `{format: "/v1/jobs/{id}/files/{format}"}`. These paths redirect to a signed download when you request them (not signed links). Otherwise `null` |
| `sketch_options` | integer \| null | Succeeded sketch job: how many sketches. The images are not in the list: fetch `url` |
| `error` | object \| null | `{code, detail, stage}` for a failed job, else `null` |

The list has no thumbnails. For a preview, call `GET /v1/jobs/{id}` (sketch jobs return signed image links) or `GET /v1/uploads/{upload_id}` (`preview_url`, while that upload still exists).

## Errors

| Status | `code` | When |
| --- | --- | --- |
| 400 | `invalid_cursor` | The `cursor` cannot be decoded. Drop it and load the first page again |
| 422 | `validation_error` | Missing or malformed `X-Client-Id`; bad `status`, `type`, `limit`; a datetime without offset. `errors[].loc` says which (`["header","X-Client-Id"]`, `["query","limit"]`) |
| 429 | `rate_limited` | More than 120 reads a minute. Wait `Retry-After` seconds |

All are `application/problem+json`; branch on `code`.

## Recipes

**Running jobs.** `GET /v1/jobs?status=queued&status=running`. A client rarely has more than a few, so one page is enough.

**History.** `GET /v1/jobs?limit=20`, then `GET /v1/jobs?limit=20&cursor=<next_cursor>` until `next_cursor` is `null`. Add `status=succeeded&status=failed&status=canceled` for finished jobs only, or `type=vector`. For "today" use `created_after` with the local midnight converted to an ISO string with offset.

**Live updates.** There is no stream of the whole list.
- For each active job on screen (usually one or two) open `new EventSource(job.events_url)`. When a `completed`, `failed` or `canceled` event arrives, close it and reload the first page of the list.
- Or poll `GET /v1/jobs?status=queued&status=running` every **5 seconds or slower**, and only while it returns items; stop when it is empty. Each poll is one read against the 120 a minute limit.
- After creating a job, add it to the list from the `202` answer, or reload the first page.

## Real examples (from a run against the local stack)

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

## Errors in practice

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

See also: [`api.md`](api.md) for every endpoint, the error table and the changelog.

## Admin: all jobs

`GET /v1/admin/jobs` is for the operator, not the web app. It lists **every** job on the server (all clients, plus jobs created without an `X-Client-Id` or before client ids existed), newest first, so you can see what is running or failing without opening the database. Reference: [`api.md`](api.md) (section "GET /v1/admin/jobs").

### Get a key

1. Generate a key: `openssl rand -hex 32` (64 hex characters). In production it must be at least 32 characters, or the API refuses to start.
2. Put `ADMIN_API_KEY=<the key>` in the server's flat2vector `.env`, then apply it with `docker compose up -d --force-recreate api`.
3. While `ADMIN_API_KEY` is unset or empty the endpoint answers `404` (it is off and not advertised).
4. The key is a server secret: keep it in a password manager or the operator's shell, never in frontend code, a URL, a repository or a chat. The API never logs it.
5. To rotate, put a new value in `.env` and run `docker compose up -d --force-recreate api`; the old key stops working at once. To switch the endpoint off, empty the value and recreate `api`.

### Call it

Send the key in the `Authorization` header. No `X-Client-Id` is needed.

```bash
curl -s "localhost:8002/v1/admin/jobs?limit=1&type=vector" -H "Authorization: Bearer <ADMIN_API_KEY>"
```

Parameters, all optional and identical to `GET /v1/jobs`:

| Parameter | Default | Notes |
| --- | --- | --- |
| `status` | all | Repeat it: `status=queued&status=running` is everything active on the server |
| `type` | both | `vector` or `sketch` |
| `created_after` | none | ISO 8601 with offset, inclusive |
| `created_before` | none | Same, exclusive |
| `limit` | 20 | 1 to 100 |
| `cursor` | none | The `next_cursor` of the previous page, sent with the same filters |

Sorting, pagination, the item fields and the 24 hour retention are the same as above: newest first, `next_cursor` is `null` on the last page, expired jobs are gone. Items do not say whose job it is. The call counts as a read in the `reads` limit (120 per minute per IP).

Real response (the local stack held three jobs from two clients and one unowned job, `limit=1` shows the first page):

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

### Errors

| Status | `code` | When |
| --- | --- | --- |
| 401 | `unauthorized` | The header is missing or the key is wrong. The response carries `WWW-Authenticate: Bearer` |
| 404 | `not_found` | `ADMIN_API_KEY` is not set on the server: the endpoint is off |
| 400 | `invalid_cursor` | The `cursor` cannot be decoded |
| 422 | `validation_error` | Bad `status`, `type`, `limit` or a datetime without offset |
| 429 | `rate_limited` | More than 120 reads a minute (failed key attempts count too). Wait `Retry-After` seconds |

`401` (real response; `WWW-Authenticate: Bearer` is a header):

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

`404` while the key is unset:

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

`400` and `422` have the same bodies as in "Errors in practice" above.
