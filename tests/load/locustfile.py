"""Load test: users upload a small flat sketch, create a vector job, follow its SSE stream and
download the SVG. Run it against a running stack:

    make load-test HOST=http://localhost:8000 USERS=10 RUN=2m

Targets (checked when the run ends; a miss sets a non-zero exit code):
  * no lost jobs: every job created reaches a terminal status within JOB_TIMEOUT_S
  * POST /v1/vector-jobs p95 < 300 ms
  * GET /healthz p95 < 100 ms while SSE streams are open (SseHolder users keep them open)

Settings (environment): JOB_TIMEOUT_S (180), SSE_HOLDERS_WEIGHT (0 = no idle streams),
VECTOR_USERS_WEIGHT (10), INSECURE_TLS=1 (Caddy's internal CA),
DOWNLOAD_CONNECT_TO ("minio:9000=127.0.0.1:9000": really fetch the redirect target, connecting to the
second address with the first as Host header, for the local MinIO stand-in; unset = only check the 302).
The per-IP rate limits apply to the load generator's IP: raise RATE_LIMIT_* on the target for a run.
"""

import os
import random
import threading
import time
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from locust import HttpUser, between, events, task
from locust.env import Environment
from PIL import Image, ImageDraw

JOB_TIMEOUT_S = float(os.environ.get("JOB_TIMEOUT_S", "180"))
SSE_HOLDERS_WEIGHT = int(os.environ.get("SSE_HOLDERS_WEIGHT", "0"))
VECTOR_USERS_WEIGHT = int(os.environ.get("VECTOR_USERS_WEIGHT", "10"))
INSECURE_TLS = os.environ.get("INSECURE_TLS") == "1"  # Caddy internal CA in a local trial
DOWNLOAD_CONNECT_TO = os.environ.get("DOWNLOAD_CONNECT_TO", "")

POST_JOB_P95_MS = 300
HEALTHZ_P95_MS = 100
TERMINAL = {"completed", "failed", "canceled"}

_lock = threading.Lock()
created: set[str] = set()
finished: dict[str, str] = {}  # job id -> terminal status


def sketch_png(seed: int) -> bytes:
    """A 320x320 line drawing of a coat; the seed moves the lines so uploads differ."""
    rnd = random.Random(seed)
    image = Image.new("L", (320, 320), 255)
    draw = ImageDraw.Draw(image)
    j = rnd.randint(0, 6)
    outline = [
        (110, 40),
        (210, 40),
        (280 - j, 90),
        (260, 140),
        (225, 120),
        (225, 290),
        (95, 290),
        (95, 120),
        (60, 140),
        (40 + j, 90),
        (110, 40),
    ]
    draw.line(outline, fill=0, width=3)
    draw.line([(160, 40), (160, 290)], fill=0, width=3)
    draw.line([(110, 40), (160, 80), (210, 40)], fill=0, width=3)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _record(job_id: str, status: str) -> None:
    with _lock:
        finished[job_id] = status


class BaseUser(HttpUser):
    abstract = True

    def on_start(self) -> None:
        if INSECURE_TLS:
            self.client.verify = False


class VectorUser(BaseUser):
    wait_time = between(1, 3)
    weight = VECTOR_USERS_WEIGHT

    @task
    def convert(self) -> None:
        upload = self.client.post(
            "/v1/uploads",
            files={"file": ("sketch.png", sketch_png(random.getrandbits(32)), "image/png")},
            data={"declared_kind": "flat_sketch"},
            name="POST /v1/uploads",
        )
        if upload.status_code != 201:
            upload.failure(f"upload {upload.status_code}")
            return
        job = self.client.post(
            "/v1/vector-jobs",
            json={
                "source": {"type": "upload", "upload_id": upload.json()["id"]},
                "options": {"formats": ["svg"]},
            },
            name="POST /v1/vector-jobs",
        )
        if job.status_code != 202:
            job.failure(f"vector job {job.status_code}")
            return
        job_id = job.json()["id"]
        with _lock:
            created.add(job_id)
        status = self._follow(job_id)
        if status is None:
            return
        _record(job_id, status)
        if status == "completed":
            self._download(job_id)

    def _follow(self, job_id: str) -> str | None:
        """Read the SSE stream to its last event; None when the job did not end in time."""
        deadline = time.monotonic() + JOB_TIMEOUT_S
        started = time.perf_counter()
        status: str | None = None
        with self.client.get(
            f"/v1/jobs/{job_id}/events",
            stream=True,
            name="GET /v1/jobs/{id}/events",
            catch_response=True,
            timeout=JOB_TIMEOUT_S,
        ) as response:
            try:
                for line in response.iter_lines():
                    if time.monotonic() > deadline:
                        break
                    if line.startswith(b"event:"):
                        event = line.split(b":", 1)[1].strip().decode()
                        if event in TERMINAL:
                            status = event
                            break
            except Exception as exc:
                response.failure(f"stream broke: {exc!r}")
                return None
            if status is None:
                response.failure(f"no terminal event after {time.perf_counter() - started:.0f}s")
            elif status != "completed":
                response.failure(f"job ended {status}")
            else:
                response.success()
        return status

    def _download(self, job_id: str) -> None:
        with self.client.get(
            f"/v1/jobs/{job_id}/files/svg",
            allow_redirects=False,
            name="GET /v1/jobs/{id}/files/svg",
            catch_response=True,
        ) as response:
            location = response.headers.get("Location")
            if response.status_code != 302 or not location:
                response.failure(f"file endpoint answered {response.status_code}")
                return
            response.success()
        if not DOWNLOAD_CONNECT_TO:
            return

        import requests

        host, _, target = DOWNLOAD_CONNECT_TO.partition("=")
        parts = urlsplit(location)
        if parts.netloc != host:
            return
        start = time.perf_counter()
        direct = requests.get(urlunsplit(parts._replace(netloc=target)), headers={"Host": host}, timeout=30)
        ok = direct.status_code == 200 and direct.content.lstrip().startswith((b"<?xml", b"<svg"))
        events.request.fire(
            request_type="GET",
            name="GET signed SVG url (storage)",
            response_time=(time.perf_counter() - start) * 1000,
            response_length=len(direct.content),
            exception=None if ok else RuntimeError(f"svg download {direct.status_code}"),
            context={},
        )


class SseHolder(BaseUser):
    """Opens a job's SSE stream and reads it until the server ends it. With the vector worker stopped the
    jobs stay queued, so the streams stay open (heartbeats only): that is the "many open streams" load."""

    wait_time = between(1, 1)
    weight = SSE_HOLDERS_WEIGHT

    @task
    def hold(self) -> None:
        upload = self.client.post(
            "/v1/uploads",
            files={"file": ("sketch.png", sketch_png(random.getrandbits(32)), "image/png")},
            data={"declared_kind": "flat_sketch"},
            name="POST /v1/uploads",
        )
        if upload.status_code != 201:
            upload.failure(f"upload {upload.status_code}")
            return
        job = self.client.post(
            "/v1/vector-jobs",
            json={
                "source": {"type": "upload", "upload_id": upload.json()["id"]},
                "options": {"formats": ["svg"]},
            },
            name="POST /v1/vector-jobs",
        )
        if job.status_code != 202:
            job.failure(f"vector job {job.status_code}")
            return
        with self.client.get(
            f"/v1/jobs/{job.json()['id']}/events",
            stream=True,
            name="GET /v1/jobs/{id}/events (held)",
            catch_response=True,
            timeout=3600,
        ) as response:
            for _ in response.iter_lines():
                pass
            response.success()


class HealthProbe(BaseUser):
    """One user polling /healthz, so its latency is measured under the same load."""

    wait_time = between(0.5, 1)
    weight = 1

    @task
    def healthz(self) -> None:
        self.client.get("/healthz", name="GET /healthz")


@events.quitting.add_listener
def _check_targets(environment: Environment, **_: Any) -> None:
    stats = environment.stats
    problems: list[str] = []
    with _lock:
        lost = sorted(created - finished.keys())
        done = len(finished)
        total = len(created)
    print(f"\njobs created={total} ended={done} lost={len(lost)}")
    if lost:
        problems.append(f"{len(lost)} job(s) never ended: {lost[:5]}")
    for method, name, limit in (
        ("POST", "POST /v1/vector-jobs", POST_JOB_P95_MS),
        ("GET", "GET /healthz", HEALTHZ_P95_MS),
    ):
        entry = stats.get(name, method)
        if entry.num_requests == 0:
            continue
        p95 = entry.get_response_time_percentile(0.95)
        print(
            f"{name}: n={entry.num_requests} p50={entry.median_response_time} ms "
            f"p95={p95} ms (target < {limit} ms)"
        )
        if p95 is not None and p95 >= limit:
            problems.append(f"{name} p95 {p95} ms >= {limit} ms")
    if stats.total.num_failures:
        problems.append(f"{stats.total.num_failures} failed request(s)")
    for problem in problems:
        print(f"TARGET MISSED: {problem}")
    if problems:
        environment.process_exit_code = 1
