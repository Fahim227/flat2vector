from collections.abc import Callable

import httpx
from fastapi import FastAPI

from app.features.sketch_jobs.schemas import CreateSketchJobIn
from app.features.vector_jobs.schemas import VectorOptionsIn
from app.main import create_app
from app.shared.config import Settings

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]

FORMATS = ["svg", "pdf", "eps", "png", "zip"]
SKETCH_JOBS = {
    "enabled": True,
    "styles": ["technical", "clean", "bold"],
    "default_styles": ["technical", "clean", "bold"],
    "garment_types": ["auto", "polo", "t_shirt", "shirt", "trousers", "jacket"],
    "default_garment_type": "auto",
}


async def test_config_returns_vector_option_defaults(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([])).get("/v1/config", headers={"X-Request-Id": "rid-1"})
    assert r.status_code == 200
    assert r.headers["X-Request-Id"] == "rid-1"
    assert r.json() == {
        "vector_options": {
            "defaults": {
                "detect_stitching": True,
                "separate_hardware": True,
                "keep_line_weights": False,
                "formats": FORMATS,
            },
            "formats": FORMATS,
        },
        "sketch_jobs": SKETCH_JOBS,
    }


async def test_config_defaults_match_the_request_model(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([])).get("/v1/config")
    assert r.json()["vector_options"]["defaults"] == VectorOptionsIn().model_dump(mode="json")


async def test_config_reports_ai_enabled(
    test_settings: Settings, make_app: MakeApp, client_for: ClientFor
) -> None:
    app = create_app(test_settings.model_copy(update={"ai_enabled": False}))
    r = await client_for(app).get("/v1/config")
    assert r.json()["sketch_jobs"] == {**SKETCH_JOBS, "enabled": False}


async def test_config_is_not_rate_limited(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([])).get("/v1/config")
    assert "ratelimit-limit" not in r.headers
    assert "ratelimit-remaining" not in r.headers


async def test_sketch_config_defaults_match_the_request_model(
    make_app: MakeApp, client_for: ClientFor
) -> None:
    r = await client_for(make_app([])).get("/v1/config")
    defaults = CreateSketchJobIn(upload_id="x")
    cfg = r.json()["sketch_jobs"]
    assert cfg["default_styles"] == [s.value for s in defaults.styles]
    assert cfg["default_garment_type"] == defaults.garment_type.value
