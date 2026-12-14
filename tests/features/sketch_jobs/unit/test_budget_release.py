from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.budget_release import SketchBudgetRelease
from app.features.sketch_jobs.domain import BudgetReservation
from tests.fakes import FakeAiBudget

NOW = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


def _job(job_type: JobType = JobType.SKETCH, budget: object = None) -> Job:
    params = {} if budget is None else {"budget": budget}
    return Job.new(
        id=JOB_ID,
        type=job_type,
        upload_id="u",
        params=params,
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=1),
    )


async def _reserved() -> tuple[FakeAiBudget, BudgetReservation]:
    budget = FakeAiBudget()
    return budget, await budget.reserve(JOB_ID, 3)


async def test_vector_job_is_ignored() -> None:
    budget, r = await _reserved()
    await SketchBudgetRelease(budget).job_stopped(_job(JobType.VECTOR, r.to_params()), was_running=True)
    assert budget.settled == []


async def test_sketch_without_budget_is_ignored() -> None:
    budget = FakeAiBudget()
    await SketchBudgetRelease(budget).job_stopped(_job(), was_running=False)
    assert budget.settled == []


async def test_queued_cancel_releases_everything() -> None:
    budget, r = await _reserved()
    await SketchBudgetRelease(budget).job_stopped(_job(budget=r.to_params()), was_running=False)
    assert budget.settled == [(r, 0, 0)]
    assert (budget.held, budget.spent) == (0, 0)


async def test_running_stop_charges_the_full_hold() -> None:
    budget, r = await _reserved()
    await SketchBudgetRelease(budget).job_stopped(_job(budget=r.to_params()), was_running=True)
    assert budget.settled == [(r, 3, 0)]
    assert (budget.held, budget.spent) == (0, 3)


async def test_settle_errors_propagate() -> None:
    budget, r = await _reserved()
    budget.fail_settle = RuntimeError("redis down")
    with pytest.raises(RuntimeError):
        await SketchBudgetRelease(budget).job_stopped(_job(budget=r.to_params()), was_running=True)
