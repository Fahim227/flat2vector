from typing import Protocol


class HealthCheck(Protocol):
    @property
    def name(self) -> str:
        """One of ``database``, ``redis``, ``storage``, ``worker``."""
        ...

    async def check(self) -> bool:
        """True when reachable. May return False, raise or hang; the caller bounds it."""
        ...
