from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import IDEMPOTENCY_DIFFERENT_REQUEST, IDEMPOTENCY_EXPIRED, IdempotencyConflict
from app.features.jobs.state_machine import JobStatus
from app.features.vector_jobs.domain import ExportFormat, SourceImage, SourceRef, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.errors import NotFound, RateLimited
from tests.fakes import (
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakeRateLimiter,
    FakeSourceResolver,
    JobStore,
    fake_jobs_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)
OPTION_ID = "opt_" + "1".zfill(22)


class Env:
    def __init__(self, limit: int = 1000) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.clock = FakeClock(NOW)
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.resolver = FakeSourceResolver(
            {
                UPLOAD_ID: SourceImage(UPLOAD_ID, "uploads/x/original.jpg"),
                OPTION_ID: SourceImage(UPLOAD_ID, "sketches/job_x/bold.png", OPTION_ID),
            }
        )
        self.svc = VectorJobService(
            uow=fake_jobs_uow_factory(self.store),
            resolver=self.resolver,
            queue=self.queue,
            ids=FakeIds(),
            clock=self.clock,
            ttl=timedelta(hours=24),
            limiter=self.limiter,
        )


async def test_happy_path_enqueues_once_after_commit() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h" * 64))
    assert job.id == "job_" + "1".zfill(22)
    assert job.status is JobStatus.QUEUED
    assert job.params == {
        "source": {"type": "upload", "upload_id": UPLOAD_ID},
        "options": VectorOptions().to_params(),
    }
    assert job.expires_at == NOW + timedelta(hours=24)
    assert job.id in env.store.jobs
    assert env.queue.enqueued == [(job.id, True)]  # the row was committed before the enqueue


async def test_custom_options_are_persisted() -> None:
    env = Env()
    options = VectorOptions(detect_stitching=False, formats=(ExportFormat.ZIP, ExportFormat.PDF))
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h", options))
    assert job.params["options"] == {
        "detect_stitching": False,
        "separate_hardware": True,
        "keep_line_weights": False,
        "formats": ["zip", "pdf"],
    }
    assert env.store.jobs[job.id].params == job.params


async def test_unknown_upload_stores_and_enqueues_nothing() -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.create(CreateVectorJob(SourceRef.upload("upl_" + "9".zfill(22)), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_failed_commit_enqueues_nothing() -> None:
    env = Env()
    env.store.fail_commit = RuntimeError("db down")
    with pytest.raises(RuntimeError):
        await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_sketch_option_source_sets_the_option_and_keeps_the_upload() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.sketch_option(OPTION_ID), "h"))
    assert job.sketch_option_id == OPTION_ID
    assert job.upload_id == UPLOAD_ID
    assert job.params == {
        "source": {"type": "sketch_option", "sketch_option_id": OPTION_ID},
        "options": VectorOptions().to_params(),
    }
    assert env.store.jobs[job.id].sketch_option_id == OPTION_ID
    assert env.queue.enqueued == [(job.id, True)]


async def test_upload_source_has_no_sketch_option() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h"))
    assert job.sketch_option_id is None


async def test_unknown_sketch_option_is_not_found() -> None:
    env = Env()
    with pytest.raises(NotFound, match="Sketch option not found"):
        await env.svc.create(CreateVectorJob(SourceRef.sketch_option("opt_" + "9".zfill(22)), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


IP = "h" * 64


def _cmd(key: str | None = None, options: VectorOptions | None = None) -> CreateVectorJob:
    return CreateVectorJob(SourceRef.upload(UPLOAD_ID), IP, options or VectorOptions(), idempotency_key=key)


async def test_limiter_is_hit_before_the_resolver() -> None:
    env = Env()
    await env.svc.create(_cmd())
    assert env.limiter.hits == [("vector_jobs", IP)]
    assert env.resolver.calls == [UPLOAD_ID]


async def test_denied_hit_skips_resolver_and_job() -> None:
    env = Env(limit=1)
    await env.svc.create(_cmd())
    with pytest.raises(RateLimited):
        await env.svc.create(_cmd())
    assert env.resolver.calls == [UPLOAD_ID]
    assert len(env.store.jobs) == 1
    assert len(env.queue.enqueued) == 1


async def test_same_key_and_body_replays_without_hit_or_enqueue() -> None:
    env = Env()
    first = await env.svc.create(_cmd("k1"))
    second = await env.svc.create(_cmd("k1"))
    assert second.id == first.id
    assert len(env.limiter.hits) == 1
    assert len(env.queue.enqueued) == 1
    assert len(env.store.jobs) == 1
    assert first.idempotency_key == "k1"
    assert first.request_hash is not None


async def test_same_key_other_options_conflicts() -> None:
    env = Env()
    await env.svc.create(_cmd("k1"))
    with pytest.raises(IdempotencyConflict) as exc:
        await env.svc.create(_cmd("k1", VectorOptions(detect_stitching=False)))
    assert exc.value.message == IDEMPOTENCY_DIFFERENT_REQUEST
    assert exc.value.status == 409


async def test_expired_prior_job_conflicts() -> None:
    env = Env()
    await env.svc.create(_cmd("k1"))
    env.clock.set(NOW + timedelta(hours=25))
    with pytest.raises(IdempotencyConflict) as exc:
        await env.svc.create(_cmd("k1"))
    assert exc.value.message == IDEMPOTENCY_EXPIRED


async def test_no_key_means_no_request_hash() -> None:
    env = Env()
    job = await env.svc.create(_cmd())
    assert job.idempotency_key is None
    assert job.request_hash is None


async def test_same_key_from_another_ip_is_a_new_job() -> None:
    env = Env()
    a = await env.svc.create(_cmd("k1"))
    b = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "o" * 64, idempotency_key="k1"))
    assert a.id != b.id


async def test_lost_race_returns_the_winner_and_enqueues_once() -> None:
    env = Env()
    winner = await env.svc.create(_cmd("k1"))
    env.store.hide_idempotency_once = True  # the loser's first lookup misses the winner's row
    loser = await env.svc.create(_cmd("k1"))
    assert loser.id == winner.id
    assert len(env.store.jobs) == 1
    assert len(env.queue.enqueued) == 1


async def test_lost_race_with_another_body_conflicts() -> None:
    env = Env()
    await env.svc.create(_cmd("k1"))
    env.store.hide_idempotency_once = True
    with pytest.raises(IdempotencyConflict):
        await env.svc.create(_cmd("k1", VectorOptions(detect_stitching=False)))
    assert len(env.store.jobs) == 1
