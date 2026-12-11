from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import IDEMPOTENCY_DIFFERENT_REQUEST, IdempotencyConflict, JobType
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.domain import (
    AiBudgetExhausted,
    AiBudgetUnavailable,
    AiDisabled,
    GarmentType,
    PhotoSource,
    SketchParams,
    SketchStyle,
)
from app.features.sketch_jobs.service import CreateSketchJob, SketchJobService
from app.shared.errors import NotFound, RateLimited
from tests.fakes import (
    FakeAiBudget,
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakePhotoResolver,
    FakeRateLimiter,
    JobStore,
    fake_sketch_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)


class Env:
    def __init__(
        self,
        ai_enabled: bool = True,
        limit: int = 1000,
        budget: FakeAiBudget | None = None,
    ) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.budget = budget or FakeAiBudget()
        self.clock = FakeClock(NOW)
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.photos = FakePhotoResolver({UPLOAD_ID: PhotoSource(UPLOAD_ID, "uploads/x/original.jpg")})
        self.svc = SketchJobService(
            uow=fake_sketch_uow_factory(self.store),
            photos=self.photos,
            queue=self.queue,
            ids=FakeIds(),
            clock=self.clock,
            ttl=timedelta(hours=24),
            ai_enabled=ai_enabled,
            limiter=self.limiter,
            budget=self.budget,
        )


async def test_disabled_runs_nothing() -> None:
    env = Env(ai_enabled=False)
    with pytest.raises(AiDisabled):
        await env.svc.create(CreateSketchJob(UPLOAD_ID, "h"))
    assert env.photos.calls == []
    assert env.limiter.hits == []
    assert env.budget.reserved == []
    assert env.store.jobs == {}
    assert env.store.committed == 0
    assert env.queue.enqueued == []


async def test_unknown_upload() -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.create(CreateSketchJob("upl_" + "9".zfill(22), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_happy_path() -> None:
    env = Env()
    params = SketchParams(GarmentType.JACKET, (SketchStyle.BOLD, SketchStyle.TECHNICAL))
    job = await env.svc.create(CreateSketchJob(UPLOAD_ID, "h" * 64, params))
    assert job.type is JobType.SKETCH
    assert job.status is JobStatus.QUEUED
    assert job.upload_id == UPLOAD_ID
    assert job.params == {
        "garment_type": "jacket",
        "styles": ["bold", "technical"],
        "prompt_version": "technical_flat_v1",
        "budget": {"day": "2026-12-11", "images": 2, "unit_cost_micros": 39000},
    }
    assert env.limiter.hits == [("sketch_jobs", "h" * 64)]
    assert env.budget.reserved == [(job.id, 2)]
    assert job.expires_at == job.created_at + timedelta(hours=24)
    assert env.queue.enqueued == [(job.id, True)]
    assert job.id in env.store.jobs


IP = "h" * 64


def _cmd(key: str | None = None, params: SketchParams | None = None) -> CreateSketchJob:
    return CreateSketchJob(UPLOAD_ID, IP, params or SketchParams(), idempotency_key=key)


async def test_default_request_reserves_three_images() -> None:
    env = Env()
    await env.svc.create(_cmd())
    assert [n for _, n in env.budget.reserved] == [3]


async def test_denied_hit_reserves_nothing() -> None:
    env = Env(limit=1)
    await env.svc.create(_cmd())
    with pytest.raises(RateLimited):
        await env.svc.create(_cmd())
    assert len(env.budget.reserved) == 1
    assert len(env.photos.calls) == 1


async def test_unknown_upload_does_not_reserve() -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.create(CreateSketchJob("upl_" + "9".zfill(22), IP))
    assert env.budget.reserved == []
    assert env.limiter.hits == [("sketch_jobs", IP)]  # a 404 after the limiter still counts


async def test_exhausted_budget_creates_nothing() -> None:
    env = Env(budget=FakeAiBudget(cap_images=2))
    with pytest.raises(AiBudgetExhausted):
        await env.svc.create(_cmd())
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_unavailable_budget_creates_nothing() -> None:
    env = Env(budget=FakeAiBudget(fail=AiBudgetUnavailable()))
    with pytest.raises(AiBudgetUnavailable):
        await env.svc.create(_cmd())
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_replay_hits_nothing_and_reserves_nothing() -> None:
    env = Env()
    first = await env.svc.create(_cmd("k1"))
    second = await env.svc.create(_cmd("k1"))
    assert second.id == first.id
    assert len(env.limiter.hits) == 1
    assert len(env.budget.reserved) == 1
    assert len(env.queue.enqueued) == 1
    assert first.request_hash is not None


async def test_replay_while_ai_disabled_is_still_refused() -> None:
    env = Env(ai_enabled=False)
    with pytest.raises(AiDisabled):
        await env.svc.create(_cmd("k1"))


@pytest.mark.parametrize(
    "other",
    [
        SketchParams(GarmentType.JACKET),
        SketchParams(styles=(SketchStyle.BOLD, SketchStyle.CLEAN, SketchStyle.TECHNICAL)),  # another order
        SketchParams(styles=(SketchStyle.TECHNICAL,)),
    ],
)
async def test_same_key_other_body_conflicts(other: SketchParams) -> None:
    env = Env()
    await env.svc.create(_cmd("k1"))
    with pytest.raises(IdempotencyConflict) as exc:
        await env.svc.create(_cmd("k1", other))
    assert exc.value.message == IDEMPOTENCY_DIFFERENT_REQUEST
    assert len(env.budget.reserved) == 1


async def test_lost_race_releases_the_reservation_and_returns_the_winner() -> None:
    env = Env()
    winner = await env.svc.create(_cmd("k1"))
    env.store.hide_idempotency_once = True
    loser = await env.svc.create(_cmd("k1"))
    assert loser.id == winner.id
    assert len(env.store.jobs) == 1
    assert len(env.queue.enqueued) == 1
    assert len(env.budget.reserved) == 2
    reservation, images, calls = env.budget.settled[-1]
    assert (reservation.job_id, images, calls) == (env.budget.reserved[1][0], 0, 0)
    assert env.budget.held == 3  # only the winner's hold remains


async def test_other_commit_error_does_not_release() -> None:
    env = Env()
    env.store.fail_commit = RuntimeError("db down")
    with pytest.raises(RuntimeError):
        await env.svc.create(_cmd("k1"))
    assert env.budget.settled == []
    assert env.queue.enqueued == []
