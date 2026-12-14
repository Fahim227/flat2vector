import asyncio
import re
from collections.abc import AsyncGenerator, Callable

import structlog

from app.features.jobs.domain import CANCEL_NOT_ALLOWED, JOB_ID_RE, Job, ProgressEvent
from app.features.jobs.ports import JobQueue, JobsUnitOfWork, ProgressBus, ProgressBusUnavailable
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import JobStopNotifier
from app.shared.errors import InvalidState, NotFound
from app.shared.ports import Clock, UrlSigner

log = structlog.get_logger(__name__)

SSE_HEARTBEAT_S = 15.0
_EVENT_ID_RE = re.compile(r"^\d{1,18}$")


class JobQueryService:
    def __init__(self, uow: Callable[[], JobsUnitOfWork], signer: UrlSigner, clock: Clock) -> None:
        self._uow = uow
        self._signer = signer
        self._clock = clock

    async def get(self, job_id: str) -> Job:
        if not JOB_ID_RE.fullmatch(job_id):
            raise NotFound("Job not found")
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id)
        if job is None or job.is_expired(self._clock.now()):
            raise NotFound("Job not found")
        return job

    def sign_image(self, key: str) -> str:
        """An inline (not download) URL, for an <img>."""
        return self._signer.signed_url(key)

    async def file_url(self, job_id: str, fmt: str) -> str:
        job = await self.get(job_id)
        if job.status is not JobStatus.SUCCEEDED:
            raise InvalidState("Files are available once the job has succeeded.")
        files = (job.result or {}).get("files", {})
        key = files.get(fmt)
        if key is None:
            raise NotFound("File not found")
        return self._signer.signed_url(key, download_name=f"{job.id}.{fmt}")


class JobCancelService:
    def __init__(
        self,
        uow: Callable[[], JobsUnitOfWork],
        queue: JobQueue,
        notifier: JobStopNotifier,
        clock: Clock,
    ) -> None:
        self._uow = uow
        self._queue = queue
        self._notifier = notifier
        self._clock = clock

    async def cancel(self, job_id: str) -> Job:
        if not JOB_ID_RE.fullmatch(job_id):
            raise NotFound("Job not found")
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            now = self._clock.now()
            if job is None or job.is_expired(now):
                raise NotFound("Job not found")
            if job.status.is_terminal:
                raise InvalidState(CANCEL_NOT_ALLOWED)
            was_running = job.status is JobStatus.RUNNING
            from_status = job.status.value
            job.transition_to(JobStatus.CANCELED, now=now)
            await uow.jobs.save(job)
            await uow.commit()
        log.info("job_canceled", job_id=job.id, from_status=from_status)
        if not was_running:
            try:
                await asyncio.to_thread(self._queue.revoke, job)
            except Exception:
                log.warning("job_revoke_failed", exc_info=True)
        await self._notifier.stopped(job, was_running=was_running)
        return job


class JobEventsService:
    def __init__(
        self, queries: JobQueryService, bus: ProgressBus, heartbeat_s: float = SSE_HEARTBEAT_S
    ) -> None:
        self._queries = queries
        self._bus = bus
        self._heartbeat_s = heartbeat_s

    async def open(self, job_id: str, last_event_id: str | None) -> AsyncGenerator[ProgressEvent | None]:
        """Raise NotFound now (malformed/unknown/expired); otherwise return the not-yet-started stream."""
        await self._queries.get(job_id)
        after = int(last_event_id) if last_event_id and _EVENT_ID_RE.fullmatch(last_event_id) else 0
        return self._stream(job_id, after)

    async def _fresh(self, job_id: str) -> Job | None:
        try:
            return await self._queries.get(job_id)
        except NotFound:
            return None

    async def _stream(self, job_id: str, after: int) -> AsyncGenerator[ProgressEvent | None]:
        """Yields events in order; ``None`` is a heartbeat."""
        sent = after
        yielded = False
        try:
            async with self._bus.subscribe(job_id) as sub:
                last = await self._bus.last(job_id)
                job = await self._fresh(job_id)
                if job is None:
                    return
                if job.status.is_terminal and (last is None or not last.is_terminal):
                    yield ProgressEvent.from_job(job)
                    return
                if last is None:
                    yielded = True
                    yield ProgressEvent.from_job(job)
                elif last.is_terminal:
                    yield last
                    return
                elif last.seq > sent:
                    yielded = True
                    sent = last.seq
                    yield last
                async for ev in sub.events(self._heartbeat_s):
                    if ev is None:
                        try:
                            current = await self._fresh(job_id)
                        except Exception:
                            log.warning("job_events_recheck_failed", exc_info=True)
                            yield None
                            continue
                        if current is None:
                            return
                        if current.status.is_terminal:
                            yield ProgressEvent.from_job(current)
                            return
                        yield None
                        continue
                    if ev.seq <= sent:
                        continue
                    sent = ev.seq
                    yielded = True
                    yield ev
                    if ev.is_terminal:
                        return
        except ProgressBusUnavailable:
            log.warning("job_events_bus_unavailable", exc_info=True)
            if not yielded:
                current = await self._fresh(job_id)
                if current is not None:
                    yield ProgressEvent.from_job(current)
