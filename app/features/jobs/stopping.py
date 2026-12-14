import asyncio
import contextlib
from collections.abc import Sequence

import structlog

from app.features.jobs.domain import Job, JobCanceled, ProgressEvent
from app.features.jobs.ports import CancelFlags, JobStoppedHook, ProgressBus, ProgressCallback

log = structlog.get_logger(__name__)

CANCEL_POLL_S = 1.0


class CancelWatch:
    """Polls a job's stop flag so sync code (the progress callback) can see it without I/O."""

    def __init__(self, job_id: str, flags: CancelFlags, *, poll_s: float = CANCEL_POLL_S) -> None:
        self._job_id = job_id
        self._flags = flags
        self._poll_s = poll_s
        self._seen = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._poll())

    async def _poll(self) -> None:
        while not self._seen:
            if await self._flags.is_set(self._job_id):
                self._seen = True
                return
            await asyncio.sleep(self._poll_s)

    @property
    def canceled(self) -> bool:
        return self._seen

    def check(self) -> None:
        if self._seen:
            raise JobCanceled(self._job_id)

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def stopping_callback(watch: CancelWatch, inner: ProgressCallback) -> ProgressCallback:
    def callback(stage: str, pct: int) -> None:
        watch.check()
        inner(stage, pct)

    return callback


class JobStopNotifier:
    """What happens after something other than the runner ended a job (cancel, sweep)."""

    def __init__(self, flags: CancelFlags, bus: ProgressBus, hooks: Sequence[JobStoppedHook] = ()) -> None:
        self._flags = flags
        self._bus = bus
        self._hooks = tuple(hooks)

    async def stopped(self, job: Job, *, was_running: bool) -> None:
        await self._flags.set(job.id)
        try:
            await self._bus.publish(job.id, ProgressEvent.from_job(job))
        except Exception:
            log.warning("progress_publish_failed", exc_info=True)
        for hook in self._hooks:
            try:
                await hook.job_stopped(job, was_running=was_running)
            except Exception:
                log.error("job_stopped_hook_failed", exc_info=True)
