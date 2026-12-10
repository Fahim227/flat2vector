from typing import Any, cast

import pytest

from app.shared.db.uow import SqlUnitOfWork


class FakeSession:
    def __init__(self, commit_error: Exception | None = None) -> None:
        self.commit_error = commit_error
        self.commits = 0

    async def commit(self) -> None:
        if self.commit_error is not None:
            raise self.commit_error
        self.commits += 1

    async def rollback(self) -> None: ...

    async def close(self) -> None: ...


def _uow(session: FakeSession) -> SqlUnitOfWork:
    return SqlUnitOfWork(cast("Any", lambda: session))


async def test_callbacks_run_after_commit_in_order_once() -> None:
    session = FakeSession()
    seen: list[str] = []
    async with _uow(session) as uow:
        uow.after_commit(lambda: seen.append(f"a{session.commits}"))
        uow.after_commit(lambda: seen.append(f"b{session.commits}"))
        assert seen == []
        await uow.commit()
        await uow.commit()
    assert seen == ["a1", "b1"]


async def test_callbacks_dropped_without_commit() -> None:
    seen: list[str] = []
    async with _uow(FakeSession()) as uow:
        uow.after_commit(lambda: seen.append("x"))
    assert seen == []


async def test_callbacks_not_run_when_commit_raises() -> None:
    seen: list[str] = []
    with pytest.raises(RuntimeError, match="db"):
        async with _uow(FakeSession(RuntimeError("db"))) as uow:
            uow.after_commit(lambda: seen.append("x"))
            await uow.commit()
    assert seen == []


async def test_raising_callback_does_not_stop_others_and_is_reraised() -> None:
    seen: list[str] = []

    def boom() -> None:
        raise ValueError("first")

    def boom2() -> None:
        raise KeyError("second")

    with pytest.raises(ValueError, match="first"):
        async with _uow(FakeSession()) as uow:
            uow.after_commit(boom)
            uow.after_commit(boom2)
            uow.after_commit(lambda: seen.append("last"))
            await uow.commit()
    assert seen == ["last"]


async def test_list_resets_on_reenter() -> None:
    uow = _uow(FakeSession())
    seen: list[str] = []
    async with uow:
        uow.after_commit(lambda: seen.append("old"))
    async with uow:
        await uow.commit()
    assert seen == []
