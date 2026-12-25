import contextlib
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import AwareDatetime

from app.container import (
    get_job_cancel_service,
    get_job_events_service,
    get_job_query_service,
    limit_reads,
)
from app.features.jobs.domain import LIST_LIMIT_DEFAULT, LIST_LIMIT_MAX, JobType
from app.features.jobs.schemas import JobListOut, JobOut, ProgressEventOut
from app.features.jobs.service import JobCancelService, JobEventsService, JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.shared.http.admin_auth import admin_enabled, require_admin_key
from app.shared.http.client_id import client_id_hash
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["jobs"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.get(
    "/jobs",
    response_model=JobListOut,
    responses={400: PROBLEM, 422: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def list_jobs(
    owner: Annotated[str, Depends(client_id_hash)],
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
    status: Annotated[
        list[Literal["queued", "running", "succeeded", "failed", "canceled"]] | None, Query()
    ] = None,
    type: Annotated[Literal["vector", "sketch"] | None, Query()] = None,
    created_after: Annotated[AwareDatetime | None, Query()] = None,
    created_before: Annotated[AwareDatetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=LIST_LIMIT_MAX)] = LIST_LIMIT_DEFAULT,
    cursor: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
) -> JobListOut:
    page = await svc.list(
        client_id_hash=owner,
        statuses=frozenset(JobStatus(s) for s in status) if status else None,
        type=JobType(type) if type is not None else None,
        created_after=created_after,
        created_before=created_before,
        limit=limit,
        cursor=cursor,
    )
    return JobListOut.from_page(page)


@router.get(
    "/admin/jobs",
    response_model=JobListOut,
    responses={400: PROBLEM, 401: PROBLEM, 404: PROBLEM, 422: PROBLEM, 429: PROBLEM},
    # Order matters: 404 (feature off) first, then the read limit (bounds key guessing), then the key.
    dependencies=[Depends(admin_enabled), Depends(limit_reads), Depends(require_admin_key)],
)
async def list_all_jobs(
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
    status: Annotated[
        list[Literal["queued", "running", "succeeded", "failed", "canceled"]] | None, Query()
    ] = None,
    type: Annotated[Literal["vector", "sketch"] | None, Query()] = None,
    created_after: Annotated[AwareDatetime | None, Query()] = None,
    created_before: Annotated[AwareDatetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=LIST_LIMIT_MAX)] = LIST_LIMIT_DEFAULT,
    cursor: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
) -> JobListOut:
    page = await svc.list_all(
        statuses=frozenset(JobStatus(s) for s in status) if status else None,
        type=JobType(type) if type is not None else None,
        created_after=created_after,
        created_before=created_before,
        limit=limit,
        cursor=cursor,
    )
    return JobListOut.from_page(page)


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
