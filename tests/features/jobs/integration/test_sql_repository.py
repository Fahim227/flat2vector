import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

import app.features.sketch_jobs.adapters.sql_repository  # noqa: F401  (registers SketchOptionRow for the FK)
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.domain import Job, JobCursor, JobError, JobListQuery, JobType
from app.features.jobs.ports import DuplicateIdempotencyKey
from app.features.jobs.state_machine import JobStatus
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork  # registers UploadRow (FK)
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
_counter = iter(range(1, 10_000))


@pytest.fixture
async def session_factory(
    database_url: str, env: Callable[..., None]
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    env(
        DATABASE_URL=database_url,
        REDIS_URL="redis://localhost:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine: AsyncEngine = create_async_engine(database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _upload(factory: async_sessionmaker[AsyncSession]) -> str:
    uid = "upl_" + str(next(_counter)).zfill(22)
    upload = Upload.new(
        id=uid,
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.75,
        sha256="ab" * 32,
        client_ip_hash="cd" * 32,
        now=NOW,
        ttl=timedelta(hours=24),
    )
    async with SqlUploadsUnitOfWork(factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()
    return uid


def _job(upload_id: str, *, ip: str = "cd" * 32, key: str | None = None) -> Job:
    return Job.new(
        id="job_" + str(next(_counter)).zfill(22),
        type=JobType.VECTOR,
        upload_id=upload_id,
        params={"source": {"type": "upload", "upload_id": upload_id}},
        client_ip_hash=ip,
        now=NOW,
        ttl=timedelta(hours=24),
        idempotency_key=key,
        request_hash=None if key is None else "hash-" + key,
    )


async def test_roundtrip_with_jsonb_and_error(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get(job.id) == job

    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.fail(JobError("vectorize_failed", "nope"), now=NOW + timedelta(seconds=3))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.save(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(job.id)
    assert loaded == job
    assert loaded is not None
    assert loaded.error == JobError("vectorize_failed", "nope")
    assert loaded.status is JobStatus.FAILED


async def test_result_jsonb_roundtrip(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.succeed({"files": {"svg": "k"}, "layers": {"garments": 2}, "accuracy": None}, now=NOW)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(job.id)
    assert loaded is not None
    assert loaded.result == {"files": {"svg": "k"}, "layers": {"garments": 2}, "accuracy": None}
    assert loaded.error is None


async def test_get_missing_returns_none(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get("job_" + "9" * 22) is None


async def test_for_update_blocks_a_second_locker(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()

    async with SqlJobsUnitOfWork(session_factory) as first:
        assert await first.jobs.get(job.id, for_update=True) is not None

        async def second() -> None:
            async with SqlJobsUnitOfWork(session_factory) as uow:
                await uow.jobs.get(job.id, for_update=True)

        task = asyncio.create_task(second())
        done, _ = await asyncio.wait({task}, timeout=0.5)
        assert not done  # still waiting for the row lock
    await asyncio.wait_for(task, 5)  # released when the first transaction ends


async def test_after_commit_runs_on_commit_not_on_rollback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    seen: list[str] = []
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        uow.after_commit(lambda: seen.append("committed"))
    assert seen == []  # rolled back, never committed
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get(job.id) is None

    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        uow.after_commit(lambda: seen.append("committed"))
        await uow.commit()
    assert seen == ["committed"]


async def _commit(factory: async_sessionmaker[AsyncSession], job: Job) -> None:
    async with SqlJobsUnitOfWork(factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()


async def test_request_hash_round_trip_and_find_by_idempotency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    job = _job(upload_id, key="key-find")
    await _commit(session_factory, job)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        found = await uow.jobs.find_by_idempotency(job.client_ip_hash, "key-find")
        assert found == job
        assert found is not None and found.request_hash == "hash-key-find"
        assert await uow.jobs.find_by_idempotency(job.client_ip_hash, "other") is None
        assert await uow.jobs.find_by_idempotency("ef" * 32, "key-find") is None


async def test_duplicate_key_raises_and_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    await _commit(session_factory, _job(upload_id, key="key-dup"))
    loser = _job(upload_id, key="key-dup")
    ran: list[str] = []
    with pytest.raises(DuplicateIdempotencyKey):
        async with SqlJobsUnitOfWork(session_factory) as uow:
            await uow.jobs.add(loser)
            uow.after_commit(lambda: ran.append("enqueued"))
            await uow.commit()
    assert ran == []
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get(loser.id) is None


async def test_same_key_on_another_ip_and_null_keys_are_fine(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    await _commit(session_factory, _job(upload_id, key="key-ip"))
    await _commit(session_factory, _job(upload_id, ip="ef" * 32, key="key-ip"))
    for _ in range(3):
        await _commit(session_factory, _job(upload_id))


async def test_concurrent_commits_of_one_key_yield_exactly_one_duplicate_error(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)

    async def attempt() -> bool:
        try:
            await _commit(session_factory, _job(upload_id, key="key-race"))
        except DuplicateIdempotencyKey:
            return True
        return False

    results = await asyncio.gather(attempt(), attempt())
    assert sorted(results) == [False, True]


async def test_lock_running_started_before_filters_orders_and_limits(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload = await _upload(session_factory)
    cutoff = NOW + timedelta(minutes=10)
    jobs: dict[str, Job] = {}
    async with SqlJobsUnitOfWork(session_factory) as uow:
        for name, status, job_type, started in (
            ("old", JobStatus.RUNNING, JobType.VECTOR, cutoff - timedelta(minutes=5)),
            ("oldest", JobStatus.RUNNING, JobType.VECTOR, cutoff - timedelta(minutes=9)),
            ("edge", JobStatus.RUNNING, JobType.VECTOR, cutoff),
            ("queued", JobStatus.QUEUED, JobType.VECTOR, None),
            ("sketch", JobStatus.RUNNING, JobType.SKETCH, cutoff - timedelta(minutes=5)),
        ):
            job = _job(upload)
            job.type, job.status, job.started_at = job_type, status, started
            jobs[name] = job
            await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        found = await uow.jobs.lock_running_started_before(JobType.VECTOR, cutoff, 10)
        assert [j.id for j in found] == [jobs["oldest"].id, jobs["old"].id]
        limited = await uow.jobs.lock_running_started_before(JobType.VECTOR, cutoff, 1)
        assert [j.id for j in limited] == [jobs["oldest"].id]


async def test_lock_running_started_before_skips_rows_locked_elsewhere(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload = await _upload(session_factory)
    cutoff = NOW + timedelta(minutes=10)
    job = _job(upload)
    job.status, job.started_at = JobStatus.RUNNING, cutoff - timedelta(minutes=1)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as holder:
        assert await holder.jobs.get(job.id, for_update=True) is not None
        async with SqlJobsUnitOfWork(session_factory) as other:
            async with asyncio.timeout(5):  # would hang on a plain FOR UPDATE
                found = await other.jobs.lock_running_started_before(JobType.VECTOR, cutoff, 10)
            assert job.id not in [j.id for j in found]


OWNER = "ow" * 32


def _owner() -> str:
    """A fresh owner per test: the database is shared by the tests of this module."""
    return f"owner-{next(_counter)}".ljust(64, "0")


def _owned(upload_id: str, *, owner: str | None = OWNER, at: datetime = NOW, **kw: object) -> Job:
    job = _job(upload_id)
    job.client_id_hash = owner
    job.created_at = at
    job.expires_at = at + timedelta(hours=24)
    for name, value in kw.items():
        setattr(job, name, value)
    return job


def _query(owner: str | None = OWNER, **kw: object) -> JobListQuery:
    args: dict[str, object] = {"client_id_hash": owner, "now": NOW, "limit": 20}
    args.update(kw)
    return JobListQuery(**args)  # type: ignore[arg-type]


async def _list(factory: async_sessionmaker[AsyncSession], query: JobListQuery, fetch: int = 50) -> list[Job]:
    async with SqlJobsUnitOfWork(factory) as uow:
        return await uow.jobs.list_jobs(query, fetch)


async def test_client_id_hash_round_trip_survives_saves(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    job = _owned(await _upload(session_factory))
    await _commit(session_factory, job)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(job.id)
        assert loaded is not None and loaded.client_id_hash == OWNER
        loaded.transition_to(JobStatus.RUNNING, now=NOW)  # what a runner, cancel or sweep does
        await uow.jobs.save(loaded)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        again = await uow.jobs.get(job.id)
    assert again is not None
    assert again.client_id_hash == OWNER
    assert again.status is JobStatus.RUNNING


async def test_list_scopes_to_owner_and_skips_expired(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    owner = _owner()
    mine = _owned(upload_id, owner=owner)
    for job in (
        mine,
        _owned(upload_id, owner="other" * 12),
        _owned(upload_id, owner=None),
        _owned(upload_id, owner=owner, at=NOW - timedelta(hours=25)),
        _owned(upload_id, owner=owner, at=NOW - timedelta(hours=24)),  # expires_at == now
    ):
        await _commit(session_factory, job)
    found = await _list(session_factory, _query(owner))
    assert [j.id for j in found] == [mine.id]
    assert found[0] == mine


async def test_list_filters(session_factory: async_sessionmaker[AsyncSession]) -> None:
    upload_id = await _upload(session_factory)
    o = _owner()
    a = _owned(upload_id, owner=o, at=NOW - timedelta(minutes=3))
    b = _owned(upload_id, owner=o, at=NOW - timedelta(minutes=2), status=JobStatus.RUNNING)
    c = _owned(
        upload_id, owner=o, at=NOW - timedelta(minutes=1), status=JobStatus.SUCCEEDED, type=JobType.SKETCH
    )
    for job in (a, b, c):
        await _commit(session_factory, job)
    assert [j.id for j in await _list(session_factory, _query(o))] == [c.id, b.id, a.id]
    active = _query(o, statuses=frozenset({JobStatus.QUEUED, JobStatus.RUNNING}))
    assert [j.id for j in await _list(session_factory, active)] == [b.id, a.id]
    assert [j.id for j in await _list(session_factory, _query(o, type=JobType.SKETCH))] == [c.id]
    window = _query(o, created_after=b.created_at, created_before=c.created_at)  # inclusive, exclusive
    assert [j.id for j in await _list(session_factory, window)] == [b.id]


async def test_list_keyset_across_equal_created_at_and_fetch(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    o = _owner()
    jobs = [_owned(upload_id, owner=o) for _ in range(5)]  # same created_at
    for job in jobs:
        await _commit(session_factory, job)
    expected = sorted((j.id for j in jobs), reverse=True)
    assert [j.id for j in await _list(session_factory, _query(o), fetch=3)] == expected[:3]
    cursor = JobCursor(NOW, expected[2])
    rest = await _list(session_factory, _query(o, after=cursor), fetch=10)
    assert [j.id for j in rest] == expected[3:]


async def test_list_all_owners_includes_unowned_and_filters(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload_id = await _upload(session_factory)
    owned = _owned(upload_id, owner=_owner(), at=NOW)
    other = _owned(upload_id, owner=_owner(), at=NOW + timedelta(seconds=1), status=JobStatus.RUNNING)
    unowned = _owned(upload_id, owner=None, at=NOW + timedelta(seconds=2))
    expired = _owned(upload_id, owner=None, at=NOW - timedelta(hours=24))  # expires_at == now
    for job in (owned, other, unowned, expired):
        await _commit(session_factory, job)
    ids = {owned.id, other.id, unowned.id}
    found = await _list(session_factory, _query(None, all_owners=True, created_after=NOW))
    assert [j.id for j in found if j.id in ids] == [unowned.id, other.id, owned.id]
    assert expired.id not in {j.id for j in found}
    running = await _list(
        session_factory, _query(None, all_owners=True, statuses=frozenset({JobStatus.RUNNING}))
    )
    assert other.id in {j.id for j in running} and unowned.id not in {j.id for j in running}
    first = await _list(session_factory, _query(None, all_owners=True, created_after=NOW), fetch=1)
    assert [j.id for j in first] == [unowned.id]
