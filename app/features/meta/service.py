import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.features.meta.ports import HealthCheck

logger = logging.getLogger(__name__)


class CheckStatus(StrEnum):
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True)
class ReadinessReport:
    checks: Mapping[str, CheckStatus]

    @property
    def ready(self) -> bool:
        return all(s is CheckStatus.UP for s in self.checks.values())

    @property
    def failing(self) -> list[str]:
        return [n for n, s in self.checks.items() if s is CheckStatus.DOWN]


class ReadinessService:
    def __init__(self, checks: Sequence[HealthCheck], timeout_s: float) -> None:
        names = [c.name for c in checks]
        if len(set(names)) != len(names):
            raise ValueError("duplicate check names")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        self._checks = list(checks)
        self._timeout_s = timeout_s

    async def _run(self, check: HealthCheck) -> CheckStatus:
        try:
            ok = await asyncio.wait_for(check.check(), self._timeout_s)
        except Exception as exc:  # TimeoutError is an Exception
            logger.warning(
                "readiness_check_failed",
                extra={"check": check.name, "error_type": type(exc).__name__},
            )
            return CheckStatus.DOWN
        return CheckStatus.UP if ok else CheckStatus.DOWN

    async def check(self) -> ReadinessReport:
        results = await asyncio.gather(*(self._run(c) for c in self._checks))
        return ReadinessReport(checks={c.name: r for c, r in zip(self._checks, results, strict=True)})
