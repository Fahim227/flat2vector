import time

import pytest

from app.features.meta.service import CheckStatus, ReadinessService
from tests.fakes import FakeCheck


async def test_all_checks_up_is_ready() -> None:
    report = await ReadinessService([FakeCheck("database"), FakeCheck("redis")], 1.0).check()
    assert report.ready
    assert report.failing == []
    assert set(report.checks.values()) == {CheckStatus.UP}


async def test_failed_check_reported_down_others_up() -> None:
    svc = ReadinessService(
        [FakeCheck("database", healthy=False), FakeCheck("redis"), FakeCheck("worker")], 1.0
    )
    report = await svc.check()
    assert not report.ready
    assert report.failing == ["database"]
    assert report.checks["redis"] is CheckStatus.UP
    assert list(report.checks) == ["database", "redis", "worker"]


async def test_raising_check_reported_down(caplog: pytest.LogCaptureFixture) -> None:
    svc = ReadinessService([FakeCheck("redis", raises=ConnectionError("x"))], 1.0)
    with caplog.at_level("WARNING"):
        report = await svc.check()
    assert report.failing == ["redis"]
    assert any(r.getMessage() == "readiness_check_failed" for r in caplog.records)


async def test_slow_check_times_out_as_down() -> None:
    start = time.perf_counter()
    report = await ReadinessService([FakeCheck("worker", delay_s=1.0)], 0.1).check()
    assert time.perf_counter() - start < 0.5
    assert report.failing == ["worker"]


async def test_checks_run_concurrently() -> None:
    checks = [FakeCheck(n, delay_s=0.2) for n in ("database", "redis", "worker")]
    start = time.perf_counter()
    report = await ReadinessService(checks, 1.0).check()
    assert time.perf_counter() - start < 0.4
    assert report.ready


def test_duplicate_check_names_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        ReadinessService([FakeCheck("a"), FakeCheck("a")], 1.0)


def test_non_positive_timeout_rejected() -> None:
    with pytest.raises(ValueError, match="timeout"):
        ReadinessService([FakeCheck("a")], 0)


async def test_failing_preserves_check_order() -> None:
    checks = [
        FakeCheck("worker", healthy=False),
        FakeCheck("database", healthy=False),
        FakeCheck("redis"),
    ]
    report = await ReadinessService(checks, 1.0).check()
    assert report.failing == ["worker", "database"]
