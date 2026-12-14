import re
from pathlib import Path
from typing import Any

import pytest

from app import container
from app.features.maintenance import tasks
from app.features.sketch_jobs.tasks import SKETCH_RETRY_BACKOFF_S
from app.shared.config import Settings
from app.workers.config import create_celery


def test_task_names_and_queues() -> None:
    assert tasks.sweep_stuck_jobs.name == "maintenance.sweep_stuck"
    assert tasks.cleanup_expired.name == "maintenance.cleanup"
    for t in (tasks.sweep_stuck_jobs, tasks.cleanup_expired):
        assert t.queue == "maintenance"  # type: ignore[attr-defined]


def test_tasks_call_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    async def sweep() -> list[str]:
        called.append("sweep")
        return []

    async def cleanup() -> dict[str, int]:
        called.append("cleanup")
        return {}

    monkeypatch.setattr(container, "sweep_stuck_jobs", sweep)
    monkeypatch.setattr(container, "cleanup_expired", cleanup)
    tasks.sweep_stuck_jobs()
    tasks.cleanup_expired()
    assert called == ["sweep", "cleanup"]


def test_celery_config(test_settings: Settings) -> None:
    conf = create_celery(test_settings).conf
    assert conf.beat_schedule["stuck-job-sweep"] == {
        "task": "maintenance.sweep_stuck",
        "schedule": 300.0,
        "options": {"queue": "maintenance"},
    }
    assert conf.beat_schedule["retention-cleanup"] == {
        "task": "maintenance.cleanup",
        "schedule": 3600.0,
        "options": {"queue": "maintenance"},
    }
    assert "ai-usage-rollup" in conf.beat_schedule
    assert conf.task_routes == {"maintenance.*": {"queue": "maintenance"}}
    assert "app.features.maintenance.tasks" in conf.include


def test_visibility_timeout_follows_the_setting_everywhere(test_settings: Settings) -> None:
    custom = test_settings.model_copy(update={"celery_visibility_timeout_s": 7})
    conf = create_celery(custom).conf
    assert conf.broker_transport_options["visibility_timeout"] == 7
    assert conf.result_backend_transport_options["visibility_timeout"] == 7
    assert conf.visibility_timeout == 7
    assert conf.broker_transport_options["unacked_restore_throttle"] == 1


def test_countdowns_stay_well_below_the_visibility_timeout(test_settings: Settings) -> None:
    """A task with a countdown/ETA longer than the visibility timeout is redelivered in a loop."""
    timeout = Settings.model_fields["celery_visibility_timeout_s"].default
    assert timeout == 210
    assert max(SKETCH_RETRY_BACKOFF_S) * 4 <= timeout
    app_dir = Path(container.__file__).parent
    users = {
        str(p.relative_to(app_dir))
        for p in app_dir.rglob("*.py")
        if re.search(r"\b(countdown|eta)\s*=", p.read_text())
    }
    assert users == {"features/sketch_jobs/tasks.py"}  # any new use must be checked against the timeout


def test_defaults_are_ordered_vector_limit_below_timeout_below_sweep() -> None:
    from app.features.jobs.domain import RUN_HARD_LIMIT_S, JobType
    from app.features.maintenance.domain import STUCK_MARGIN_S

    timeout: Any = Settings.model_fields["celery_visibility_timeout_s"].default
    assert RUN_HARD_LIMIT_S[JobType.VECTOR] < timeout < RUN_HARD_LIMIT_S[JobType.VECTOR] + STUCK_MARGIN_S
