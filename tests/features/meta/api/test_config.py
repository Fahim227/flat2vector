from collections.abc import Callable

import httpx
from fastapi import FastAPI

from app.features.vector_jobs.schemas import VectorOptionsIn

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]

FORMATS = ["svg", "pdf", "eps", "png", "zip"]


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
        }
    }


async def test_config_defaults_match_the_request_model(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([])).get("/v1/config")
    assert r.json()["vector_options"]["defaults"] == VectorOptionsIn().model_dump(mode="json")
