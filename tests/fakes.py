import asyncio
import itertools


class FakeCheck:
    def __init__(
        self,
        name: str,
        *,
        healthy: bool = True,
        raises: Exception | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self._name = name
        self._healthy = healthy
        self._raises = raises
        self._delay_s = delay_s

    @property
    def name(self) -> str:
        return self._name

    async def check(self) -> bool:
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        if self._raises is not None:
            raise self._raises
        return self._healthy


class SequenceIds:
    def __init__(self, prefix: str = "req_test_") -> None:
        self._prefix = prefix
        self._counter = itertools.count(1)

    def __call__(self) -> str:
        return f"{self._prefix}{next(self._counter)}"
