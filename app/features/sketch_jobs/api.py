from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response

from app.container import get_sketch_job_service, get_sketch_option_service, limit_reads
from app.features.jobs.domain import IDEMPOTENCY_KEY_PATTERN
from app.features.jobs.schemas import JobOut
from app.features.sketch_jobs.schemas import CreateSketchJobIn, SketchOptionOut
from app.features.sketch_jobs.service import SketchJobService, SketchOptionQueryService
from app.shared.http.client_id import optional_client_id_hash
from app.shared.http.client_ip import client_ip_hash
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["sketch-jobs"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.post(
    "/sketch-jobs",
    status_code=202,
    response_model=JobOut,
    responses={404: PROBLEM, 409: PROBLEM, 422: PROBLEM, 429: PROBLEM, 503: PROBLEM},
)
async def create_sketch_job(
    body: CreateSketchJobIn,
    response: Response,
    ip_hash: Annotated[str, Depends(client_ip_hash)],
    owner: Annotated[str | None, Depends(optional_client_id_hash)],
    svc: Annotated[SketchJobService, Depends(get_sketch_job_service)],
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=1, max_length=64, pattern=IDEMPOTENCY_KEY_PATTERN),
    ] = None,
) -> JobOut:
    job = await svc.create(body.to_command(ip_hash, idempotency_key, owner))
    response.headers["Location"] = f"/v1/jobs/{job.id}"
    return JobOut.from_domain(job)


@router.get(
    "/sketch-options/{option_id}",
    response_model=SketchOptionOut,
    responses={404: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def get_sketch_option(
    option_id: str,
    svc: Annotated[SketchOptionQueryService, Depends(get_sketch_option_service)],
) -> SketchOptionOut:
    option, url = await svc.get(option_id)
    return SketchOptionOut.from_domain(option, url)
