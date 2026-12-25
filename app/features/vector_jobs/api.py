from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response

from app.container import get_vector_job_service
from app.features.jobs.domain import IDEMPOTENCY_KEY_PATTERN
from app.features.jobs.schemas import JobOut
from app.features.vector_jobs.schemas import CreateVectorJobIn
from app.features.vector_jobs.service import VectorJobService
from app.shared.http.client_id import optional_client_id_hash
from app.shared.http.client_ip import client_ip_hash
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["vector-jobs"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.post(
    "/vector-jobs",
    status_code=202,
    response_model=JobOut,
    responses={404: PROBLEM, 409: PROBLEM, 422: PROBLEM, 429: PROBLEM},
)
async def create_vector_job(
    body: CreateVectorJobIn,
    response: Response,
    ip_hash: Annotated[str, Depends(client_ip_hash)],
    owner: Annotated[str | None, Depends(optional_client_id_hash)],
    svc: Annotated[VectorJobService, Depends(get_vector_job_service)],
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", min_length=1, max_length=64, pattern=IDEMPOTENCY_KEY_PATTERN),
    ] = None,
) -> JobOut:
    job = await svc.create(body.to_command(ip_hash, idempotency_key, owner))
    response.headers["Location"] = f"/v1/jobs/{job.id}"
    return JobOut.from_domain(job)
