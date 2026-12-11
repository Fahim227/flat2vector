from datetime import UTC, date, datetime

import pytest

from app.features.sketch_jobs.domain import AiBudgetUnavailable, AiUsage
from app.features.sketch_jobs.usage import AiUsageRollup
from tests.fakes import FakeAiUsageRepository, FakeClock

NOW = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
TODAY, YESTERDAY, OLDER = date(2026, 12, 11), date(2026, 12, 10), date(2026, 12, 9)


class StubBudget:
    def __init__(self, usages: dict[date, AiUsage], fail: Exception | None = None) -> None:
        self._usages = usages
        self._fail = fail

    async def usage(self, day: date) -> AiUsage | None:
        if self._fail is not None:
            raise self._fail
        return self._usages.get(day)


def _usage(day: date, calls: int) -> AiUsage:
    return AiUsage(day, calls=calls, images=calls, spent_micros=calls * 39000, reserved_micros=0)


async def test_upserts_days_with_usage_and_skips_the_rest() -> None:
    repo = FakeAiUsageRepository()
    budget = StubBudget({TODAY: _usage(TODAY, 2), OLDER: _usage(OLDER, 9)})
    days = await AiUsageRollup(budget, repo, FakeClock(NOW)).run()  # type: ignore[arg-type]
    assert days == [TODAY]
    assert set(repo.rows) == {TODAY}


async def test_yesterday_and_today_are_both_rolled_up() -> None:
    repo = FakeAiUsageRepository()
    budget = StubBudget({TODAY: _usage(TODAY, 2), YESTERDAY: _usage(YESTERDAY, 1)})
    days = await AiUsageRollup(budget, repo, FakeClock(NOW)).run()  # type: ignore[arg-type]
    assert days == [YESTERDAY, TODAY]
    assert repo.rows[YESTERDAY].calls == 1


async def test_nothing_recorded_writes_nothing() -> None:
    repo = FakeAiUsageRepository()
    assert await AiUsageRollup(StubBudget({}), repo, FakeClock(NOW)).run() == []  # type: ignore[arg-type]
    assert repo.rows == {}


async def test_budget_unavailable_propagates() -> None:
    rollup = AiUsageRollup(
        StubBudget({}, fail=AiBudgetUnavailable()),  # type: ignore[arg-type]
        FakeAiUsageRepository(),
        FakeClock(NOW),
    )
    with pytest.raises(AiBudgetUnavailable):
        await rollup.run()
