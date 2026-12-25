import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Date, Integer, Numeric, Text, inspect
from sqlalchemy.engine import Inspector
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]


def _alembic_config() -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    return cfg


async def _inspect[T](url: str, fn: Callable[[Inspector], T]) -> T:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(lambda sync_conn: fn(inspect(sync_conn)))
    finally:
        await engine.dispose()


def _uploads_schema(insp: Inspector) -> tuple[bool, dict[str, bool], list[str]]:
    if not insp.has_table("uploads"):
        return False, {}, []
    nullable = {c["name"]: bool(c["nullable"]) for c in insp.get_columns("uploads")}
    indexes = [str(i["name"]) for i in insp.get_indexes("uploads")]
    return True, nullable, indexes


def _jobs_schema(insp: Inspector) -> tuple[bool, dict[str, bool], list[str], list[tuple[str, str]]]:
    if not insp.has_table("jobs"):
        return False, {}, [], []
    nullable = {c["name"]: bool(c["nullable"]) for c in insp.get_columns("jobs")}
    indexes = [str(i["name"]) for i in insp.get_indexes("jobs")]
    fks = [(str(f["name"]), str(f["referred_table"])) for f in insp.get_foreign_keys("jobs")]
    return True, nullable, indexes, fks


def _sketch_options_schema(
    insp: Inspector,
) -> tuple[bool, dict[str, bool], list[tuple[str, str]], list[str]]:
    if not insp.has_table("sketch_options"):
        return False, {}, [], []
    nullable = {c["name"]: bool(c["nullable"]) for c in insp.get_columns("sketch_options")}
    fks = [(str(f["name"]), str(f["referred_table"])) for f in insp.get_foreign_keys("sketch_options")]
    uniques = [str(u["name"]) for u in insp.get_unique_constraints("sketch_options")]
    return True, nullable, fks, uniques


def _jobs_request_hash(insp: Inspector) -> tuple[bool, bool] | None:
    if not insp.has_table("jobs"):
        return None
    cols = {c["name"]: c for c in insp.get_columns("jobs")}
    col = cols.get("request_hash")
    return None if col is None else (bool(col["nullable"]), isinstance(col["type"], Text))


def _jobs_client_id_hash(insp: Inspector) -> tuple[bool, bool, bool] | None:
    if not insp.has_table("jobs"):
        return None
    cols = {c["name"]: c for c in insp.get_columns("jobs")}
    col = cols.get("client_id_hash")
    if col is None:
        return None
    has_index = "ix_jobs_client_id_hash_created_at" in {str(i["name"]) for i in insp.get_indexes("jobs")}
    return bool(col["nullable"]), isinstance(col["type"], Text), has_index


def _ai_usage_schema(insp: Inspector) -> tuple[bool, dict[str, tuple[bool, str]], list[str]]:
    if not insp.has_table("ai_usage_daily"):
        return False, {}, []
    cols = {
        c["name"]: (
            bool(c["nullable"]),
            "date"
            if isinstance(c["type"], Date)
            else "int"
            if isinstance(c["type"], Integer)
            else f"numeric({c['type'].precision},{c['type'].scale})"
            if isinstance(c["type"], Numeric)
            else "other",
        )
        for c in insp.get_columns("ai_usage_daily")
    }
    return True, cols, list(insp.get_pk_constraint("ai_usage_daily")["constrained_columns"])


async def test_upgrade_head_then_downgrade_base(database_url: str, env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=database_url,
        REDIS_URL="redis://localhost:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    cfg = _alembic_config()
    await asyncio.to_thread(command.upgrade, cfg, "head")
    exists, nullable, indexes = await _inspect(database_url, _uploads_schema)
    assert exists
    assert nullable["declared_kind"] is False
    assert not any(nullable.values())  # every column is NOT NULL
    assert "ix_uploads_expires_at" in indexes

    exists, nullable, indexes, fks = await _inspect(database_url, _jobs_schema)
    assert exists
    assert {name for name, null in nullable.items() if null} == {
        "stage",
        "sketch_option_id",
        "result",
        "error_code",
        "error_detail",
        "idempotency_key",
        "request_hash",
        "client_id_hash",
        "started_at",
        "finished_at",
    }
    assert set(nullable) >= {"id", "type", "status", "progress", "upload_id", "params", "attempts"}
    assert {
        "ix_jobs_status_created_at",
        "ix_jobs_expires_at",
        "ix_jobs_client_ip_hash_idempotency_key",
        "ix_jobs_client_id_hash_created_at",
    } <= set(indexes)
    assert set(fks) == {
        ("fk_jobs_upload_id_uploads", "uploads"),
        ("fk_jobs_sketch_option_id_sketch_options", "sketch_options"),
    }

    exists, nullable, fks, uniques = await _inspect(database_url, _sketch_options_schema)
    assert exists
    assert not any(nullable.values())  # every column is NOT NULL
    assert set(nullable) == {"id", "job_id", "style", "storage_key", "width", "height", "created_at"}
    assert fks == [("fk_sketch_options_job_id_jobs", "jobs")]
    assert uniques == ["uq_sketch_options_job_id_style"]

    assert await _inspect(database_url, _jobs_request_hash) == (True, True)
    assert await _inspect(database_url, _jobs_client_id_hash) == (True, True, True)
    exists, cols, pk = await _inspect(database_url, _ai_usage_schema)
    assert exists
    assert cols == {
        "day": (False, "date"),
        "calls": (False, "int"),
        "estimated_cost_usd": (False, "numeric(10,4)"),
    }
    assert pk == ["day"]

    await asyncio.to_thread(command.downgrade, cfg, "0005")
    assert await _inspect(database_url, _jobs_client_id_hash) is None
    assert await _inspect(database_url, _jobs_request_hash) == (True, True)  # request_hash remains
    exists, _, indexes, _ = await _inspect(database_url, _jobs_schema)
    assert exists
    assert "ix_jobs_client_id_hash_created_at" not in indexes

    await asyncio.to_thread(command.downgrade, cfg, "0004")
    assert await _inspect(database_url, _jobs_request_hash) is None
    exists, _, _ = await _inspect(database_url, _ai_usage_schema)
    assert not exists
    exists, _, _, _ = await _inspect(database_url, _jobs_schema)
    assert exists  # 0004 and earlier stay in place

    await asyncio.to_thread(command.downgrade, cfg, "base")
    exists, _, _ = await _inspect(database_url, _uploads_schema)
    assert not exists
    exists, _, _, _ = await _inspect(database_url, _jobs_schema)
    assert not exists
    exists, _, _, _ = await _inspect(database_url, _sketch_options_schema)
    assert not exists
