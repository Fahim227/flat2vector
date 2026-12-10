from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from app.container import get_job_query_service
from app.features.jobs.schemas import JobOut
from app.features.jobs.service import JobQueryService
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["jobs"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.get("/jobs/{job_id}", response_model=JobOut, responses={404: PROBLEM})
async def get_job(
    job_id: str,
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
) -> JobOut:
    return JobOut.from_domain(await svc.get(job_id))


@router.get(
    "/jobs/{job_id}/files/{format}",
    status_code=302,
    response_class=RedirectResponse,
    responses={404: PROBLEM, 409: PROBLEM},
)
async def get_job_file(
    job_id: str,
    format: str,
    svc: Annotated[JobQueryService, Depends(get_job_query_service)],
) -> RedirectResponse:
    return RedirectResponse(await svc.file_url(job_id, format), status_code=302)
