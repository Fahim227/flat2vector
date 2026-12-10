import itertools

import pytest

from app.features.jobs.state_machine import ALLOWED_TRANSITIONS, JobStatus, can_transition

Q, R, S, F, C = (
    JobStatus.QUEUED,
    JobStatus.RUNNING,
    JobStatus.SUCCEEDED,
    JobStatus.FAILED,
    JobStatus.CANCELED,
)
ALLOWED = {(Q, R), (Q, C), (R, S), (R, F), (R, C), (R, Q)}


@pytest.mark.parametrize(("src", "dst"), list(itertools.product(JobStatus, JobStatus)))
def test_all_25_pairs(src: JobStatus, dst: JobStatus) -> None:
    assert can_transition(src, dst) is ((src, dst) in ALLOWED)


def test_table_matches_pairs() -> None:
    assert {(s, d) for s, ds in ALLOWED_TRANSITIONS.items() for d in ds} == ALLOWED


def test_is_terminal() -> None:
    assert {s for s in JobStatus if s.is_terminal} == {S, F, C}
