"""Shared behavioural contract for ProgressBus adapters. Not a test module."""

import asyncio
from collections.abc import AsyncIterator

from app.features.jobs.domain import EventType, ProgressEvent
from app.features.jobs.ports import ProgressBus
from app.features.jobs.state_machine import JobStatus


def make_event(
    stage: str | None,
    progress: int,
    *,
    type: EventType = EventType.PROGRESS,
    status: JobStatus = JobStatus.RUNNING,
    message: str | None = None,
) -> ProgressEvent:
    return ProgressEvent(seq=0, type=type, status=status, stage=stage, progress=progress, message=message)


async def next_item(it: AsyncIterator[ProgressEvent | None], timeout_s: float = 5.0) -> ProgressEvent | None:
    async with asyncio.timeout(timeout_s):
        return await anext(it)


async def next_event(it: AsyncIterator[ProgressEvent | None], timeout_s: float = 5.0) -> ProgressEvent:
    async with asyncio.timeout(timeout_s):
        while True:
            item = await anext(it)
            if item is not None:
                return item


async def _close(it: AsyncIterator[ProgressEvent | None]) -> None:
    aclose = getattr(it, "aclose", None)
    if aclose is not None:
        await aclose()


async def check_progress_bus_contract(bus: ProgressBus, job_id: str) -> None:
    assert await bus.last(job_id) is None

    first = await bus.publish(job_id, make_event("preparing", 0, message="Preparing"))
    assert first.seq == 1
    assert (first.stage, first.progress, first.message) == ("preparing", 0, "Preparing")
    assert await bus.last(job_id) == first

    async with bus.subscribe(job_id) as sub_a:
        it_a = sub_a.events(0.2)
        try:
            async with bus.subscribe(job_id) as sub_b:
                it_b = sub_b.events(0.2)
                try:
                    assert await next_item(it_a) is None  # nothing published since subscribing: heartbeat
                    assert await next_item(it_b) is None

                    second = await bus.publish(job_id, make_event("ink", 5, message="Ink"))
                    third = await bus.publish(job_id, make_event(None, 7, message="é — ünï"))
                    assert (second.seq, third.seq) == (2, 3)
                    assert await bus.last(job_id) == third

                    for it in (it_a, it_b):
                        assert await next_event(it) == second
                        assert await next_event(it) == third
                        assert await next_item(it) is None  # exactly once
                finally:
                    await _close(it_b)

            # the second subscription is gone; the first keeps working
            fourth = await bus.publish(
                job_id, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
            )
            assert fourth.seq == 4
            assert await next_event(it_a) == fourth
        finally:
            await _close(it_a)
    assert await bus.last(job_id) == fourth
