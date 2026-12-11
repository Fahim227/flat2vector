from datetime import date, timedelta

import structlog

from app.features.sketch_jobs.ports import AiBudget, AiUsageRepository
from app.shared.ports import Clock

log = structlog.get_logger(__name__)


class AiUsageRollup:
    """Copies yesterday's and today's AI counters from the budget store into ``ai_usage_daily``."""

    def __init__(self, budget: AiBudget, repo: AiUsageRepository, clock: Clock) -> None:
        self._budget = budget
        self._repo = repo
        self._clock = clock

    async def run(self) -> list[date]:
        today = self._clock.now().date()
        done: list[date] = []
        for day in (today - timedelta(days=1), today):
            usage = await self._budget.usage(day)
            if usage is None:
                continue
            await self._repo.upsert(usage)
            done.append(day)
        log.info("ai_usage_rolled_up", days=[d.isoformat() for d in done])
        return done
