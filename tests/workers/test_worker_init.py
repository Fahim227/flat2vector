import importlib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from app.shared.config import ConfigError
from tests.conftest import TEST_IP_SECRET


@pytest.fixture
def celery_app_module(env: Callable[..., None]) -> ModuleType:
    # The module reads the environment when imported.
    env(
        DATABASE_URL="postgresql+asyncpg://u:p@localhost/db",
        REDIS_URL="redis://localhost:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    return importlib.import_module("app.workers.celery_app")


def test_missing_script_refuses_to_start(
    celery_app_module: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(celery_app_module.settings, "vectorizer_script", tmp_path / "nope.py")
    with pytest.raises(ConfigError, match="VECTORIZER_SCRIPT not found"):
        celery_app_module._check_vectorizer_script()


def test_existing_script_passes(
    celery_app_module: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = tmp_path / "s.py"
    script.write_text("")
    monkeypatch.setattr(celery_app_module.settings, "vectorizer_script", script)
    celery_app_module._check_vectorizer_script()


def test_default_script_is_the_repo_root_script(celery_app_module: ModuleType) -> None:
    celery_app_module._check_vectorizer_script()  # the real default exists in the repo
