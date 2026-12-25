from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import InvalidCursor, Job, JobType
from app.features.jobs.service import JobQueryService
from app.features.jobs.state_machine import JobStatus
from tests.fakes import FakeClock, InMemoryStorage, JobStore, fake_jobs_uow_factory

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
OWNER = "o" * 64


class _Spy:
    def __init__(self, store: JobStore) -> None:
        self.factory = fake_jobs_uow_factory(store)
        self.calls = 0

    def __call__(self):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.factory()


def _add(
    store: JobStore,
    n: int,
    *,
    owner: str | None = OWNER,
    at: datetime = NOW,
    type: JobType = JobType.VECTOR,
    status: JobStatus = JobStatus.QUEUED,
    ttl: timedelta = timedelta(hours=24),
) -> Job:
    job = Job.new(
        id="job_" + str(n).zfill(22),
        type=type,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=at,
        ttl=ttl,
        client_id_hash=owner,
    )
    job.status = status
    store.jobs[job.id] = job
    return job


def _svc(store: JobStore) -> tuple[JobQueryService, _Spy]:
    spy = _Spy(store)
    return JobQueryService(spy, InMemoryStorage(), FakeClock(NOW)), spy  # type: ignore[arg-type]


async def _list(svc: JobQueryService, **kw: object):  # type: ignore[no-untyped-def]
    args: dict[str, object] = {
        "client_id_hash": OWNER,
        "statuses": None,
        "type": None,
        "created_after": None,
        "created_before": None,
        "limit": 20,
        "cursor": None,
    }
    args.update(kw)
    return await svc.list(**args)  # type: ignore[arg-type]


async def test_page_size_and_cursor_null_on_exact_last_page() -> None:
    store = JobStore()
    for n in range(1, 4):
        _add(store, n)
    svc, _ = _svc(store)
    page = await _list(svc, limit=2)
    assert len(page.items) == 2
    assert page.next_cursor is not None
    exact = await _list(svc, limit=3)
    assert len(exact.items) == 3
    assert exact.next_cursor is None


async def test_45_jobs_in_one_second_page_exactly_once_in_descending_id_order() -> None:
    store = JobStore()
    for n in range(1, 46):
        _add(store, n)
    svc, _ = _svc(store)
    seen: list[str] = []
    sizes: list[int] = []
    cursor: str | None = None
    while True:
        page = await _list(svc, limit=20, cursor=cursor)
        sizes.append(len(page.items))
        seen += [j.id for j in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert sizes == [20, 20, 5]
    assert len(set(seen)) == 45
    assert seen == sorted(seen, reverse=True)


async def test_newest_first_across_seconds() -> None:
    store = JobStore()
    old = _add(store, 1, at=NOW - timedelta(minutes=5))
    new = _add(store, 2, at=NOW - timedelta(minutes=1))
    svc, _ = _svc(store)
    page = await _list(svc)
    assert [j.id for j in page.items] == [new.id, old.id]


async def test_filters() -> None:
    store = JobStore()
    q = _add(store, 1, at=NOW - timedelta(minutes=4))
    r = _add(store, 2, at=NOW - timedelta(minutes=3), status=JobStatus.RUNNING)
    s = _add(store, 3, at=NOW - timedelta(minutes=2), type=JobType.SKETCH, status=JobStatus.SUCCEEDED)
    svc, _ = _svc(store)
    active = await _list(svc, statuses=frozenset({JobStatus.QUEUED, JobStatus.RUNNING}))
    assert [j.id for j in active.items] == [r.id, q.id]
    sketch = await _list(svc, type=JobType.SKETCH)
    assert [j.id for j in sketch.items] == [s.id]
    # after is inclusive, before is exclusive
    window = await _list(svc, created_after=r.created_at, created_before=s.created_at)
    assert [j.id for j in window.items] == [r.id]


async def test_expired_and_other_owners_are_excluded() -> None:
    store = JobStore()
    mine = _add(store, 1)
    _add(store, 2, at=NOW - timedelta(hours=25))  # expires_at <= now
    _add(store, 3, at=NOW - timedelta(hours=24))  # expires exactly now
    _add(store, 4, owner="x" * 64)
    _add(store, 5, owner=None)
    svc, _ = _svc(store)
    page = await _list(svc)
    assert [j.id for j in page.items] == [mine.id]


async def test_inverted_range_is_empty_without_a_repo_call() -> None:
    store = JobStore()
    _add(store, 1)
    svc, spy = _svc(store)
    page = await _list(svc, created_after=NOW, created_before=NOW)
    assert (page.items, page.next_cursor) == ([], None)
    assert spy.calls == 0


async def test_bad_cursor_raises_without_a_repo_call() -> None:
    svc, spy = _svc(JobStore())
    with pytest.raises(InvalidCursor):
        await _list(svc, cursor="!!!")
    assert spy.calls == 0


async def test_list_all_spans_owners_and_unowned_and_skips_expired() -> None:
    store = JobStore()
    a = _add(store, 1, owner=OWNER)
    b = _add(store, 2, owner="p" * 64, at=NOW + timedelta(seconds=1))
    c = _add(store, 3, owner=None, at=NOW + timedelta(seconds=2))
    _add(store, 4, owner=OWNER, ttl=timedelta(hours=-1))
    svc = JobQueryService(fake_jobs_uow_factory(store), InMemoryStorage(), FakeClock(NOW))
    page = await svc.list_all(
        statuses=None, type=None, created_after=None, created_before=None, limit=2, cursor=None
    )
    assert [j.id for j in page.items] == [c.id, b.id]
    assert page.next_cursor is not None
    page2 = await svc.list_all(
        statuses=None, type=None, created_after=None, created_before=None, limit=2, cursor=page.next_cursor
    )
    assert [j.id for j in page2.items] == [a.id]
    assert page2.next_cursor is None


def test_list_query_needs_exactly_one_scope() -> None:
    from app.features.jobs.domain import JobListQuery

    with pytest.raises(ValueError):
        JobListQuery(client_id_hash=None, now=NOW, limit=1)
    with pytest.raises(ValueError):
        JobListQuery(client_id_hash=OWNER, now=NOW, limit=1, all_owners=True)
