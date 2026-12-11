from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile

from app.container import get_upload_service, limit_reads
from app.features.uploads.domain import MAX_UPLOAD_BYTES, DeclaredKind
from app.features.uploads.schemas import UploadOut
from app.features.uploads.service import UploadService
from app.shared.http.client_ip import client_ip_hash
from app.shared.http.problem import ProblemOut

router = APIRouter(tags=["uploads"])

PROBLEM = {"model": ProblemOut, "content": {"application/problem+json": {}}}


@router.post(
    "/uploads",
    status_code=201,
    response_model=UploadOut,
    responses={400: PROBLEM, 413: PROBLEM, 415: PROBLEM, 422: PROBLEM, 429: PROBLEM},
)
async def create_upload(
    file: Annotated[UploadFile, File()],
    declared_kind: Annotated[DeclaredKind, Form()],
    ip_hash: Annotated[str, Depends(client_ip_hash)],
    svc: Annotated[UploadService, Depends(get_upload_service)],
) -> UploadOut:
    data = await file.read(MAX_UPLOAD_BYTES + 1)  # bounded read; MaxBytes decides
    return UploadOut.from_view(await svc.create(data, file.filename, declared_kind, ip_hash))


@router.get(
    "/uploads/{upload_id}",
    response_model=UploadOut,
    responses={404: PROBLEM, 429: PROBLEM},
    dependencies=[Depends(limit_reads)],
)
async def get_upload(
    upload_id: str,
    svc: Annotated[UploadService, Depends(get_upload_service)],
) -> UploadOut:
    return UploadOut.from_view(await svc.get(upload_id))
