import asyncio
import contextlib
import copy
import time
from collections import deque
from collections.abc import Callable, Mapping

import structlog

from app.features.jobs.domain import Job, ProgressEvent
from app.features.jobs.ports import JobsUnitOfWork, ProgressBus, ProgressCallback
from app.features.jobs.state_machine import JobStatus

log = structlog.get_logger(__name__)


class ProgressReporter:
    """Turns the vectoriser's sync progress callback into rate-limited publishes and DB saves.

    The callback is thread-safe and never blocks; a pump task on the loop that ran ``start()`` does the I/O.
    """

    def __init__(
        self,
        job: Job,
        *,
        bus: ProgressBus,
        uow: Callable[[], JobsUnitOfWork],
        messages: Mapping[str, str],
        publish_interval_s: float = 0.25,
        save_interval_s: float = 1.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._job = copy.deepcopy(job)
        self._bus = bus
        self._uow = uow
        self._messages = messages
        self._publish_interval_s = publish_interval_s
        self._save_interval_s = save_interval_s
        self._monotonic = monotonic
        self._pending: deque[ProgressEvent] = deque()
        self._last_queued: tuple[str | None, int] | None = None
        self._dirty = False
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._queue_event()
        self._task = asyncio.create_task(self._pump(), name="progress-pump")

    @property
    def reached(self) -> tuple[str | None, int]:
        """The latest (stage, progress) reported, whether or not it was saved or published yet."""
        return self._job.stage, self._job.progress

    @property
    def callback(self) -> ProgressCallback:
        return self._on_progress

    def _on_progress(self, stage: str, percent: int) -> None:
        log.info("job_progress", stage=stage, percent=percent)
        loop = self._loop
        if loop is None or self._closed:
            return
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(self._apply, stage, percent)

    def _apply(self, stage: str, percent: int) -> None:
        if self._closed:
            return
        self._job.report(stage, percent)
        self._queue_event()

    def _queue_event(self) -> None:
        job = self._job
        key = (job.stage, job.progress)
        if key == self._last_queued:
            return
        self._last_queued = key
        event = ProgressEvent.from_job(job, message=self._messages.get(job.stage) if job.stage else None)
        if self._pending and self._pending[-1].stage == event.stage:
            self._pending[-1] = event
        else:
            self._pending.append(event)
        self._dirty = True
        if self._wake is not None:
            self._wake.set()

    async def _publish(self, event: ProgressEvent) -> None:
        try:
            await self._bus.publish(self._job.id, event)
        except Exception:
            log.warning("progress_publish_failed", exc_info=True)

    async def _save(self) -> None:
        stage, progress = self._job.stage, self._job.progress
        self._dirty = False
        if stage is None:
            return
        try:
            async with self._uow() as uow:
                stored = await uow.jobs.get(self._job.id, for_update=True)
                if stored is None or stored.status is not JobStatus.RUNNING:
                    return
                stored.report(stage, progress)
                await uow.jobs.save(stored)
                await uow.commit()
        except Exception:
            log.warning("progress_save_failed", exc_info=True)

    async def _pump(self) -> None:
        assert self._wake is not None
        last_publish: float | None = None
        last_save: float | None = None
        while True:
            if self._closed:
                while self._pending:  # flush without the rate limit; _finish writes the final state
                    await self._publish(self._pending.popleft())
                return
            now = self._monotonic()
            publish_wait = 0.0
            if self._pending:
                publish_wait = 0.0 if last_publish is None else last_publish + self._publish_interval_s - now
                if publish_wait <= 0:
                    last_publish = now
                    await self._publish(self._pending.popleft())
                    continue
            save_wait = 0.0
            if self._dirty:
                save_wait = 0.0 if last_save is None else last_save + self._save_interval_s - now
                if save_wait <= 0:
                    last_save = now
                    await self._save()
                    continue
            waits = [
                w for w, active in ((publish_wait, bool(self._pending)), (save_wait, self._dirty)) if active
            ]
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=min(waits) if waits else None)

    async def close(self, timeout_s: float = 5.0) -> None:
        task = self._task
        if task is None:
            self._closed = True
            return
        try:
            if not self._closed:
                await asyncio.sleep(0)  # run callbacks already scheduled from other threads
                self._closed = True
                assert self._wake is not None
                self._wake.set()
            with contextlib.suppress(TimeoutError):
                if not task.done():
                    await asyncio.wait_for(asyncio.shield(task), timeout_s)
        finally:
            if not task.done():
                task.cancel()
