import contextlib
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import RedirectResponse, StreamingResponse

from app.container import (
    get_job_cancel_service,
    get_job_events_service,
    get_job_query_service,
    limit_reads,
)
from app.features.jobs.schemas import JobOut, ProgressEventOut
from app.features.jobs.service import JobCancelService, JobEventsService, JobQueryService
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["jobs"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.get(
    "/jobs/{job_id}",
    response_model=JobOut,
    responses={404: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def get_job(
    job_id: str,
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
) -> JobOut:
    return JobOut.from_domain(await svc.get(job_id), sign=svc.sign_image)


@router.get(
    "/jobs/{job_id}/files/{format}",
    status_code=302,
    response_class=RedirectResponse,
    responses={404: PROBLEM, 409: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def get_job_file(
    job_id: str,
    format: str,
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
) -> RedirectResponse:
    return RedirectResponse(await svc.file_url(job_id, format), status_code=302)


@router.post(
    "/jobs/{job_id}/cancel",
    status_code=202,
    response_model=JobOut,
    responses={404: PROBLEM, 409: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def cancel_job(
    job_id: str,
    svc: Annotated[JobCancelService, Depends(get_job_cancel_service)],
    queries: Annotated[JobQueryService, Depends(get_job_query_service)],
) -> JobOut:
    return JobOut.from_domain(await svc.cancel(job_id), sign=queries.sign_image)


def sse_frame(out: ProgressEventOut) -> str:
    return f"id: {out.seq}\nevent: {out.type}\ndata: {out.model_dump_json()}\n\n"


@router.get(
    "/jobs/{job_id}/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "Server-Sent Events; the last event is completed, failed or canceled.",
        },
        404: PROBLEM,
        429: PROBLEM,
    },
    dependencies=[Depends(limit_reads)],
)
async def job_events(
    job_id: str,
    request: Request,
    svc: Annotated[JobEventsService, Depends(get_job_events_service)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    events = await svc.open(job_id, last_event_id)  # a 404 is raised before anything is streamed

    async def body() -> AsyncIterator[str]:
        async with contextlib.aclosing(events):
            async for ev in events:
                if await request.is_disconnected():
                    break
                yield ": ping\n\n" if ev is None else sse_frame(ProgressEventOut.from_domain(job_id, ev))

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
