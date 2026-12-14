import pytest

from app import container
from app.features.jobs.domain import RUN_HARD_LIMIT_S, JobType
from app.features.vector_jobs.tasks import VECTOR_TIME_LIMIT_S, run_vector_job


def test_task_options() -> None:
    assert run_vector_job.name == "vector.run"
    assert run_vector_job.queue == "vector"  # type: ignore[attr-defined]
    assert run_vector_job.acks_late is True
    assert run_vector_job.reject_on_worker_lost is True
    assert run_vector_job.soft_time_limit == 150
    assert run_vector_job.time_limit == 180
    assert run_vector_job.ignore_result is True


def test_calls_container(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake(job_id: str) -> None:
        seen.append(job_id)

    monkeypatch.setattr(container, "run_vector_job", fake)
    run_vector_job("job_x")
    assert seen == ["job_x"]


def test_time_limit_comes_from_the_shared_hard_limit() -> None:
    assert VECTOR_TIME_LIMIT_S == RUN_HARD_LIMIT_S[JobType.VECTOR] == 180
