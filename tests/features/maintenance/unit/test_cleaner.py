from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import Job, JobType
from app.features.maintenance.domain import job_prefixes, upload_prefix
from app.features.maintenance.service import RetentionCleaner
from app.features.sketch_jobs.domain import SketchOption, SketchStyle, sketch_key
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import result_key
from tests.fakes import FakeClock, FakeRetentionUoW, InMemoryStorage, JobStore

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _upload(n: int, expires: datetime) -> Upload:
    return Upload.new(
        id="upl_" + str(n).zfill(22),
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=4,
        height=4,
        declared_kind=DeclaredKind.PHOTO,
        kind=ImageKind.PHOTO,
        confidence=0.75,
        sha256="ab" * 32,
        client_ip_hash="cd",
        now=expires - timedelta(hours=24),
        ttl=timedelta(hours=24),
    )


def _job(n: int, expires: datetime, upload_id: str, job_type: JobType = JobType.VECTOR) -> Job:
    return Job.new(
        id="job_" + str(n).zfill(22),
        type=job_type,
        upload_id=upload_id,
        params={},
        client_ip_hash="h",
        now=expires - timedelta(hours=24),
        ttl=timedelta(hours=24),
    )


class Env:
    def __init__(self, batch_size: int = 200) -> None:
        self.jobs = JobStore()
        self.uploads: dict[str, Upload] = {}
        self.storage = InMemoryStorage()
        self.uows: list[FakeRetentionUoW] = []

        def factory() -> FakeRetentionUoW:
            uow = FakeRetentionUoW(self.jobs, self.uploads)
            self.uows.append(uow)
            return uow

        self.cleaner = RetentionCleaner(factory, self.storage, FakeClock(NOW), batch_size=batch_size)

    async def put(self, *keys: str) -> None:
        for k in keys:
            await self.storage.put(k, b"x", "application/octet-stream")


async def test_expired_jobs_and_files_go_live_ones_stay() -> None:
    env = Env()
    up = _upload(1, NOW - timedelta(days=5))
    env.uploads[up.id] = up
    old = _job(1, NOW - timedelta(hours=1), up.id)
    live = _job(2, NOW + timedelta(hours=1), up.id)
    env.jobs.jobs.update({old.id: old, live.id: live})
    await env.put(
        result_key(old.id, "svg"),
        sketch_key(old.id, SketchStyle.TECHNICAL),
        result_key(live.id, "svg"),
        "other/key",
    )
    report = await env.cleaner.run()
    assert set(env.jobs.jobs) == {live.id}
    assert set(env.storage.objects) == {result_key(live.id, "svg"), "other/key"}
    assert (report.jobs, report.uploads, report.objects) == (1, 0, 2)
    assert up.id in env.uploads  # still used by the live job


async def test_expires_at_equal_to_now_is_kept() -> None:
    env = Env()
    up = _upload(1, NOW + timedelta(days=1))
    env.uploads[up.id] = up
    job = _job(1, NOW, up.id)
    env.jobs.jobs[job.id] = job
    assert (await env.cleaner.run()).jobs == 0
    assert job.id in env.jobs.jobs


async def test_upload_is_deleted_once_no_job_uses_it() -> None:
    env = Env()
    up = _upload(1, NOW - timedelta(hours=2))
    env.uploads[up.id] = up
    job = _job(1, NOW + timedelta(hours=1), up.id)
    env.jobs.jobs[job.id] = job
    await env.put(f"uploads/{up.id}/original.jpg", f"uploads/{up.id}/preview.webp")
    first = await env.cleaner.run()
    assert (first.uploads, up.id in env.uploads) == (0, True)
    assert len(env.storage.objects) == 2
    job.expires_at = NOW - timedelta(seconds=1)
    second = await env.cleaner.run()
    assert (second.jobs, second.uploads, second.objects) == (1, 1, 2)
    assert env.uploads == {} and env.storage.objects == {}


async def test_options_cascade_and_vector_job_loses_its_option_link() -> None:
    env = Env()
    up = _upload(1, NOW + timedelta(days=1))
    env.uploads[up.id] = up
    sketch = _job(1, NOW - timedelta(hours=1), up.id, JobType.SKETCH)
    opt = SketchOption.new(
        id="opt_" + "1".zfill(22), job_id=sketch.id, style=SketchStyle.TECHNICAL, width=1, height=1, now=NOW
    )
    vec = _job(2, NOW + timedelta(hours=1), up.id)
    vec.sketch_option_id = opt.id
    env.jobs.jobs.update({sketch.id: sketch, vec.id: vec})
    env.jobs.options[opt.id] = opt
    await env.cleaner.run()
    assert env.jobs.options == {}
    assert env.jobs.jobs[vec.id].sketch_option_id is None


async def test_batches() -> None:
    env = Env(batch_size=2)
    up = _upload(1, NOW + timedelta(days=1))
    env.uploads[up.id] = up
    for i in range(1, 6):
        j = _job(i, NOW - timedelta(hours=i), up.id)
        env.jobs.jobs[j.id] = j
    report = await env.cleaner.run()
    assert report.jobs == 5
    assert sum(u.commits for u in env.uows) == 3


async def test_storage_failure_rolls_back_that_batch_only() -> None:
    env = Env(batch_size=2)
    up = _upload(1, NOW + timedelta(days=1))
    env.uploads[up.id] = up
    for i in range(1, 5):
        j = _job(i, NOW - timedelta(hours=10 - i), up.id)
        env.jobs.jobs[j.id] = j
    calls = 0
    real = env.storage.delete_prefix

    async def flaky(prefix: str) -> int:
        nonlocal calls
        calls += 1
        if calls > 4:  # batch 1 = 2 jobs x 2 prefixes; fail in batch 2
            raise RuntimeError("store down")
        return await real(prefix)

    env.storage.delete_prefix = flaky  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await env.cleaner.run()
    assert len(env.jobs.jobs) == 2  # batch 1 committed, batch 2 rows still present


def test_prefixes_match_the_feature_key_layouts() -> None:
    jid = "job_" + "1".zfill(22)
    up = _upload(1, NOW)
    assert job_prefixes(jid) == (
        result_key(jid, "svg").removesuffix("vector.svg"),
        sketch_key(jid, SketchStyle.CLEAN).removesuffix("clean.png"),
    )
    assert up.storage_key.startswith(upload_prefix(up.id))
    assert up.preview_key.startswith(upload_prefix(up.id))
