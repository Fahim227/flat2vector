from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.container import get_app_config, get_readiness_service
from app.features.meta.schemas import ChecksOut, ConfigOut, HealthOut, ReadinessOut, ReadinessProblemOut
from app.features.meta.service import ReadinessService
from app.shared.http.problem import problem_response

router = APIRouter(tags=["meta"])


@router.get("/healthz", response_model=HealthOut)
async def healthz() -> HealthOut:
    return HealthOut(status="ok")


@router.get(
    "/readyz",
    response_model=ReadinessOut,
    responses={503: {"model": ReadinessProblemOut, "content": {"application/problem+json": {}}}},
)
async def readyz(
    request: Request,
    svc: Annotated[ReadinessService, Depends(get_readiness_service)],
) -> ReadinessOut | JSONResponse:
    report = await svc.check()
    checks = ChecksOut.model_validate(dict(report.checks))
    if report.ready:
        return ReadinessOut(status="ok", checks=checks)
    return problem_response(
        status=503,
        code="service_unavailable",
        title="Service unavailable",
        detail=f"Unavailable dependencies: {', '.join(report.failing)}",
        request_id=getattr(request.state, "request_id", None),
        extra={"checks": checks.model_dump()},
    )


@router.get("/v1/config", response_model=ConfigOut)
async def get_config(cfg: Annotated[ConfigOut, Depends(get_app_config)]) -> ConfigOut:
    return cfg
