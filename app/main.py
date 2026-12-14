from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CollectorRegistry
from prometheus_fastapi_instrumentator import Instrumentator

from app.container import build_resources, close_resources
from app.features.jobs import api as jobs_api
from app.features.meta import api as meta_api
from app.features.sketch_jobs import api as sketch_jobs_api
from app.features.uploads import api as uploads_api
from app.features.vector_jobs import api as vector_jobs_api
from app.shared.config import Settings, get_settings
from app.shared.http.middleware import BodySizeLimitMiddleware, RequestIdMiddleware
from app.shared.http.problem import register_exception_handlers
from app.shared.http.rate_limit import RateLimitHeadersMiddleware
from app.shared.http.security_headers import SecurityHeadersMiddleware
from app.shared.logging import configure_logging
from app.shared.sentry import init_sentry

FEATURE_ROUTERS: list[APIRouter] = [
    uploads_api.router,
    vector_jobs_api.router,
    jobs_api.router,
    sketch_jobs_api.router,
]  # each later slice appends its feature router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else get_settings()
    configure_logging(settings)
    init_sentry(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.resources = build_resources(settings)
        try:
            yield
        finally:
            await close_resources(app.state.resources)

    production = settings.env == "production"
    app = FastAPI(
        title="Flat to Vector API",
        version="1.0.0",
        lifespan=lifespan,
        # No interactive docs or schema on a production host; docs/openapi.json is exported at build time.
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
    )
    app.state.settings = settings
    # First added = innermost: it sees the responses built by the exception handlers.
    app.add_middleware(RateLimitHeadersMiddleware)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
        expose_headers=["X-Request-Id", "Location", "Retry-After", "RateLimit-Limit", "RateLimit-Remaining"],
    )
    # Added after CORS so it is outermost: preflight responses also carry X-Request-Id.
    app.add_middleware(RequestIdMiddleware)
    # Outermost: every response, errors and preflights included, carries the security headers.
    app.add_middleware(SecurityHeadersMiddleware)
    # Request metrics only record into the multiprocess files; /metrics is served by app.metrics_server.
    Instrumentator(registry=CollectorRegistry(), should_exclude_streaming_duration=True).instrument(app)
    register_exception_handlers(app)
    app.include_router(meta_api.router)
    for router in FEATURE_ROUTERS:
        app.include_router(router, prefix="/v1")
    return app
