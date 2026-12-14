import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import structlog

from app.features.jobs.domain import Job, JobCanceled, JobType
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import CancelWatch, JobStopNotifier, stopping_callback
from tests.fakes import FakeCancelFlags, FakeProgressBus, RecordingStopHook

JOB_ID = "job_" + "1".zfill(22)


async def _until(predicate: object, timeout_s: float = 2.0) -> None:
    assert callable(predicate)
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.005)


async def test_watch_not_canceled_passes_check() -> None:
    watch = CancelWatch(JOB_ID, FakeCancelFlags(), poll_s=0.01)
    watch.start()
    await asyncio.sleep(0.03)
    watch.check()
    assert not watch.canceled
    await watch.close()


async def test_watch_sees_the_flag_and_check_raises() -> None:
    flags = FakeCancelFlags()
    watch = CancelWatch(JOB_ID, flags, poll_s=0.01)
    watch.start()
    flags.flags.add(JOB_ID)
    await _until(lambda: watch.canceled)
    with pytest.raises(JobCanceled):
        watch.check()
    await watch.close()


async def test_close_leaves_no_task_and_is_idempotent() -> None:
    before = asyncio.all_tasks()
    watch = CancelWatch(JOB_ID, FakeCancelFlags(), poll_s=0.01)
    watch.start()
    await watch.close()
    await watch.close()
    assert asyncio.all_tasks() == before


async def test_close_before_start_is_safe() -> None:
    await CancelWatch(JOB_ID, FakeCancelFlags(), poll_s=0.01).close()


async def test_a_flag_store_that_is_down_never_cancels() -> None:
    watch = CancelWatch(JOB_ID, FakeCancelFlags(fail=True), poll_s=0.01)
    watch.start()
    await asyncio.sleep(0.05)
    assert not watch.canceled
    await watch.close()


async def test_stopping_callback_calls_inner_only_when_not_canceled() -> None:
    flags = FakeCancelFlags()
    watch = CancelWatch(JOB_ID, flags, poll_s=0.01)
    seen: list[tuple[str, int]] = []
    callback = stopping_callback(watch, lambda stage, pct: seen.append((stage, pct)))
    callback("ink", 5)
    watch.start()
    flags.flags.add(JOB_ID)
    await _until(lambda: watch.canceled)
    with pytest.raises(JobCanceled):
        callback("curves", 60)
    assert seen == [("ink", 5)]
    await watch.close()


def _job() -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="u",
        params={},
        client_ip_hash="h",
        now=datetime(2026, 1, 1, tzinfo=UTC),
        ttl=timedelta(hours=1),
    )
    job.status = JobStatus.CANCELED
    return job


async def test_notifier_order_flag_then_publish_then_hooks() -> None:
    order: list[str] = []
    flags = FakeCancelFlags()
    bus = FakeProgressBus()
    hook = RecordingStopHook()
    orig_set, orig_publish = flags.set, bus.publish

    async def set_(job_id: str) -> None:
        order.append("flag")
        await orig_set(job_id)

    async def publish(job_id: str, event):  # type: ignore[no-untyped-def]
        order.append("publish")
        return await orig_publish(job_id, event)

    async def job_stopped(job: Job, *, was_running: bool) -> None:
        order.append("hook")

    flags.set = set_  # type: ignore[method-assign]
    bus.publish = publish  # type: ignore[method-assign]
    hook.job_stopped = job_stopped  # type: ignore[method-assign]
    await JobStopNotifier(flags, bus, [hook]).stopped(_job(), was_running=True)
    assert order == ["flag", "publish", "hook"]


async def test_notifier_failures_are_isolated() -> None:
    bus = FakeProgressBus()
    bus.fail_publish = ConnectionError("down")
    bad = RecordingStopHook(RuntimeError("boom"))
    good = RecordingStopHook()
    with structlog.testing.capture_logs() as logs:
        await JobStopNotifier(FakeCancelFlags(), bus, [bad, good]).stopped(_job(), was_running=False)
    assert good.calls == [(JOB_ID, False)]
    events = [entry["event"] for entry in logs]
    assert "progress_publish_failed" in events
    assert "job_stopped_hook_failed" in events
