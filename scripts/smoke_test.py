"""Post-deploy smoke test: /readyz, one upload, one tiny vector job. Standard library only.

    python3 scripts/smoke_test.py https://api.example.com
    python3 scripts/smoke_test.py https://localhost --insecure   # Caddy's internal CA (local trial)

Exit code 0 = every step passed. Uses one upload and one vector job of the caller's rate limits.
"""

import argparse
import itertools
import json
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from typing import Any


def make_sketch_png(size: int = 320) -> bytes:
    """A white square with a black outlined garment-like shape (a coat: body, sleeves, a zip line)."""
    rows = [bytearray(b"\xff" * size) for _ in range(size)]

    def line(x0: int, y0: int, x1: int, y1: int) -> None:
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            x = x0 + (x1 - x0) * i // steps
            y = y0 + (y1 - y0) * i // steps
            for dx in (0, 1, 2):
                for dy in (0, 1, 2):
                    if 0 <= x + dx < size and 0 <= y + dy < size:
                        rows[y + dy][x + dx] = 0

    outline = [
        (110, 40),
        (210, 40),
        (280, 90),
        (260, 140),
        (225, 120),
        (225, 290),
        (95, 290),
        (95, 120),
        (60, 140),
        (40, 90),
        (110, 40),
    ]
    for a, b in itertools.pairwise(outline):
        line(*a, *b)
    line(160, 40, 160, 290)  # zip
    line(110, 40, 160, 80)
    line(210, 40, 160, 80)
    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)  # 8-bit grayscale
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Client:
    def __init__(self, base: str, insecure: bool) -> None:
        self.base = base.rstrip("/")
        context = ssl.create_default_context()
        if insecure:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), NoRedirect)

    def request(
        self, method: str, path: str, *, body: bytes | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=20) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()


def multipart(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, v in fields.items()
    ]
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode()
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def step(name: str) -> None:
    print(f"[smoke] {name} ...", flush=True)


def fail(message: str) -> None:
    print(f"[smoke] FAILED: {message}", file=sys.stderr)
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("base_url")
    parser.add_argument("--insecure", action="store_true", help="do not verify the TLS certificate")
    parser.add_argument("--wait", type=float, default=90, help="seconds to wait for /readyz")
    parser.add_argument("--job-timeout", type=float, default=120, help="seconds to wait for the vector job")
    args = parser.parse_args(argv)
    client = Client(args.base_url, args.insecure)
    started = time.monotonic()

    step("GET /readyz")
    deadline = time.monotonic() + args.wait
    while True:
        try:
            status, _, body = client.request("GET", "/readyz")
        except OSError as exc:  # connection refused while the stack starts
            status, body = 0, str(exc).encode()
        if status == 200:
            break
        if time.monotonic() > deadline:
            fail(f"/readyz not 200 after {args.wait:.0f}s (last: {status} {body[:200]!r})")
        time.sleep(2)

    step("POST /v1/uploads")
    data, content_type = multipart({"declared_kind": "flat_sketch"}, "smoke.png", make_sketch_png())
    status, _, body = client.request("POST", "/v1/uploads", body=data, headers={"Content-Type": content_type})
    if status != 201:
        fail(f"upload answered {status}: {body[:300]!r}")
    upload_id = json.loads(body)["id"]

    step("POST /v1/vector-jobs")
    payload = json.dumps(
        {"source": {"type": "upload", "upload_id": upload_id}, "options": {"formats": ["svg"]}}
    )
    status, _, body = client.request(
        "POST",
        "/v1/vector-jobs",
        body=payload.encode(),
        headers={"Content-Type": "application/json", "Idempotency-Key": f"smoke-{uuid.uuid4().hex[:16]}"},
    )
    if status != 202:
        fail(f"vector job answered {status}: {body[:300]!r}")
    job_id = json.loads(body)["id"]

    step(f"wait for {job_id}")
    deadline = time.monotonic() + args.job_timeout
    while True:
        status, _, body = client.request("GET", f"/v1/jobs/{job_id}")
        job = json.loads(body)
        if job["status"] in ("succeeded", "failed", "canceled"):
            break
        if time.monotonic() > deadline:
            fail(f"job still {job['status']} after {args.job_timeout:.0f}s")
        time.sleep(1)
    if job["status"] != "succeeded":
        fail(f"job ended {job['status']}: {job.get('error')}")

    step("GET /v1/jobs/{id}/files/svg")
    status, headers, _ = client.request("GET", f"/v1/jobs/{job_id}/files/svg")
    if status != 302 or "Location" not in headers:
        fail(f"file endpoint answered {status}, expected a 302 with Location")

    print(f"[smoke] OK in {time.monotonic() - started:.1f}s (job {job_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
