from datetime import UTC, datetime
from typing import Any, cast

import pytest
from prometheus_client import REGISTRY

from app.features.jobs.domain import Job
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.adapters.budget_metrics import AiBudgetCollector
from app.features.sketch_jobs.adapters.metered import MeteredSketchGenerator
from app.features.sketch_jobs.domain import (
    AiRefused,
    AiRequestRejected,
    AiTimeout,
    AiUnavailable,
    SketchParams,
    SketchStyle,
)
from tests.fakes import FakeClock, RecordingJobMetrics, ScriptedSketchGenerator
from tests.features.sketch_jobs.unit.test_runner import JOB_ID, Env, _job

T = SketchStyle.TECHNICAL


def _calls(outcome: str) -> float:
    return REGISTRY.get_sample_value("gemini_calls_total", {"outcome": outcome}) or 0.0


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (None, "ok"),
        (AiRefused("x"), "ai_refused"),
        (AiTimeout("x"), "ai_timeout"),
        (AiUnavailable("x"), "ai_unavailable"),
        (AiRequestRejected("x"), "ai_request_rejected"),
        (RuntimeError("sdk bug"), "error"),
    ],
)
async def test_every_call_is_counted_by_outcome(error: Exception | None, outcome: str) -> None:
    inner = ScriptedSketchGenerator({T: [error]} if error is not None else {})
    generator = MeteredSketchGenerator(inner)
    before = _calls(outcome)
    if error is None:
        assert await generator.generate(b"i", "image/jpeg", T, "p")
    else:
        with pytest.raises(type(error)):
            await generator.generate(b"i", "image/jpeg", T, "p")
    assert _calls(outcome) == before + 1


async def test_aclose_is_passed_on_when_the_inner_generator_has_one() -> None:
    closed: list[bool] = []

    class Closable(ScriptedSketchGenerator):
        async def aclose(self) -> None:
            closed.append(True)

    await MeteredSketchGenerator(Closable()).aclose()
    await MeteredSketchGenerator(ScriptedSketchGenerator()).aclose()  # no aclose: fine
    assert closed == [True]


# ---- the sketch runner reports its terminal jobs ----


async def _finish_with(env: Env, results: list[dict[str, Any]]) -> None:
    await env.runner.finalize(JOB_ID, results)


async def test_finalize_reports_succeeded_and_failed() -> None:
    env = Env(_job(JobStatus.RUNNING, params=SketchParams(styles=(T,)).to_params()))
    metrics = RecordingJobMetrics()
    env.runner._metrics = metrics
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    await _finish_with(env, [out.to_dict()])
    assert metrics.finished == [("sketch", "succeeded")]

    env2 = Env(_job(JobStatus.RUNNING, params=SketchParams(styles=(T,)).to_params()), {T: [AiRefused("no")]})
    metrics2 = RecordingJobMetrics()
    env2.runner._metrics = metrics2
    out2 = await env2.runner.generate(JOB_ID, T, attempt=1, final=False)
    await _finish_with(env2, [out2.to_dict()])
    assert metrics2.finished == [("sketch", "failed")]


async def test_start_with_invalid_params_reports_failed() -> None:
    job: Job = _job(params={"styles": ["sepia"]})
    env = Env(job)
    metrics = RecordingJobMetrics()
    env.runner._metrics = metrics
    assert await env.runner.start(JOB_ID) is None
    assert metrics.finished == [("sketch", "failed")]


async def test_a_skipped_finalize_reports_nothing() -> None:
    env = Env(_job(JobStatus.SUCCEEDED))
    metrics = RecordingJobMetrics()
    env.runner._metrics = metrics
    await env.runner.finalize(JOB_ID, [])
    assert metrics.finished == []


# ---- the AI budget gauge ----


class FakeSyncRedis:
    def __init__(self, fields: dict[str, str] | None = None, error: Exception | None = None) -> None:
        self.fields = fields or {}
        self.error = error
        self.keys: list[str] = []

    def hmget(self, key: str, *names: str) -> list[str | None]:
        self.keys.append(key)
        if self.error is not None:
            raise self.error
        return [self.fields.get(n) for n in names]


def _collector(redis: FakeSyncRedis, when: datetime) -> AiBudgetCollector:
    return AiBudgetCollector(cast(Any, redis), cap_usd=5.0, clock=FakeClock(when))


def _values(collector: AiBudgetCollector) -> dict[str, float]:
    return {m.name: m.samples[0].value for m in collector.collect()}


DAY = datetime(2026, 12, 14, 1, tzinfo=UTC)


def test_budget_gauge_is_cap_minus_spent_minus_reserved() -> None:
    redis = FakeSyncRedis({"spent": "1500000", "reserved": "500000"})
    collector = _collector(redis, datetime(2026, 12, 14, 23, 59, tzinfo=UTC))
    assert _values(collector) == {"ai_budget_remaining_usd": 3.0, "ai_budget_cap_usd": 5.0}
    assert redis.keys == ["ai:budget:2026-12-14"]


def test_budget_gauge_with_nothing_spent_and_never_negative() -> None:
    assert _values(_collector(FakeSyncRedis(), DAY))["ai_budget_remaining_usd"] == 5.0
    over = FakeSyncRedis({"spent": "9000000"})
    assert _values(_collector(over, DAY))["ai_budget_remaining_usd"] == 0.0


def test_budget_gauge_is_left_out_when_redis_is_down() -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    redis = FakeSyncRedis(error=RedisConnectionError("down"))
    assert list(_collector(redis, DAY).collect()) == []
