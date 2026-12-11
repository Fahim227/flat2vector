from typing import Any

import pytest

from app import container
from app.features.sketch_jobs import tasks
from app.features.sketch_jobs.tasks import finalize_sketch_job, generate_sketch_style, run_sketch_job
from app.shared.logging import request_id


class Sentinel(Exception):
    pass


def test_task_options() -> None:
    assert [t.name for t in (run_sketch_job, generate_sketch_style, finalize_sketch_job)] == [
        "sketch.run",
        "sketch.style",
        "sketch.finalize",
    ]
    for task in (run_sketch_job, generate_sketch_style, finalize_sketch_job):
        assert task.queue == "ai"  # type: ignore[attr-defined]
        assert task.acks_late is True
        assert task.reject_on_worker_lost is True
    assert generate_sketch_style.max_retries == 3
    assert generate_sketch_style.ignore_result is False
    assert run_sketch_job.ignore_result is True
    assert finalize_sketch_job.ignore_result is True
    assert not getattr(run_sketch_job, "soft_time_limit", None)
    assert not getattr(generate_sketch_style, "time_limit", None)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[list[Any], Any]] = []

    def __call__(self, header: list[Any], app: Any = None) -> Any:
        def apply(callback: Any) -> None:
            self.calls.append((header, callback))

        return apply


def _sig(sig: Any) -> tuple[str, tuple[Any, ...], str | None, Any]:
    opts = sig.options
    return sig.task, tuple(sig.args), opts.get("queue"), opts.get("headers")


def test_run_builds_a_chord(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_start(job_id: str) -> list[str]:
        return ["technical", "clean"]

    recorder = Recorder()
    monkeypatch.setattr(container, "start_sketch_job", fake_start)
    monkeypatch.setattr(tasks, "chord", recorder)
    token = request_id.set("rid-7")
    try:
        run_sketch_job("job_x")
    finally:
        request_id.reset(token)
    ((header, callback),) = recorder.calls
    headers = {"request_id": "rid-7"}
    assert [_sig(s) for s in header] == [
        ("sketch.style", ("job_x", "technical"), "ai", headers),
        ("sketch.style", ("job_x", "clean"), "ai", headers),
    ]
    assert _sig(callback) == ("sketch.finalize", ("job_x",), "ai", headers)


def test_run_without_request_id_has_no_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_start(job_id: str) -> list[str]:
        return ["bold"]

    recorder = Recorder()
    monkeypatch.setattr(container, "start_sketch_job", fake_start)
    monkeypatch.setattr(tasks, "chord", recorder)
    run_sketch_job("job_x")
    ((header, callback),) = recorder.calls
    assert _sig(header[0])[3] is None
    assert _sig(callback)[3] is None


@pytest.mark.parametrize("result", [None, []])
def test_run_does_nothing_when_start_declines(
    monkeypatch: pytest.MonkeyPatch, result: list[str] | None
) -> None:
    async def fake_start(job_id: str) -> list[str] | None:
        return result

    recorder = Recorder()
    monkeypatch.setattr(container, "start_sketch_job", fake_start)
    monkeypatch.setattr(tasks, "chord", recorder)
    run_sketch_job("job_x")
    assert recorder.calls == []


def _fake_style(monkeypatch: pytest.MonkeyPatch, outcome: dict[str, Any]) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def fake(job_id: str, style: str, *, attempt: int, final: bool) -> dict[str, Any]:
        seen.append({"job_id": job_id, "style": style, "attempt": attempt, "final": final})
        return outcome

    monkeypatch.setattr(container, "run_sketch_style", fake)
    return seen


def test_style_returns_the_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = {"style": "bold", "ok": True, "retry": False}
    seen = _fake_style(monkeypatch, outcome)
    assert generate_sketch_style("job_x", "bold") == outcome
    assert seen == [{"job_id": "job_x", "style": "bold", "attempt": 1, "final": False}]


def test_style_final_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _fake_style(monkeypatch, {"retry": False})
    generate_sketch_style.push_request(retries=3)
    try:
        generate_sketch_style("job_x", "bold")
    finally:
        generate_sketch_style.pop_request()
    assert (seen[0]["attempt"], seen[0]["final"]) == (4, True)


def test_style_retries_with_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_style(monkeypatch, {"retry": True})
    kwargs: list[dict[str, Any]] = []

    def fake_retry(**kw: Any) -> Exception:
        kwargs.append(kw)
        return Sentinel()

    monkeypatch.setattr(generate_sketch_style, "retry", fake_retry)
    generate_sketch_style.push_request(retries=1)
    try:
        with pytest.raises(Sentinel):
            generate_sketch_style("job_x", "bold")
    finally:
        generate_sketch_style.pop_request()
    assert kwargs == [{"countdown": 8}]


def test_finalize_calls_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, list[Any]]] = []

    async def fake(job_id: str, results: list[Any]) -> None:
        seen.append((job_id, results))

    monkeypatch.setattr(container, "finalize_sketch_job", fake)
    finalize_sketch_job([{"a": 1}], "job_x")
    assert seen == [("job_x", [{"a": 1}])]


def test_rollup_task_options_and_beat_schedule(monkeypatch: pytest.MonkeyPatch, test_settings: Any) -> None:
    from app.workers.config import create_celery

    assert tasks.rollup_ai_usage.name == "maintenance.ai_usage_rollup"
    assert tasks.rollup_ai_usage.queue == "maintenance"  # type: ignore[attr-defined]
    called: list[bool] = []

    async def fake_rollup() -> list[str]:
        called.append(True)
        return []

    monkeypatch.setattr(container, "rollup_ai_usage", fake_rollup)
    tasks.rollup_ai_usage()
    assert called == [True]
    schedule = create_celery(test_settings).conf.beat_schedule
    assert schedule == {
        "ai-usage-rollup": {
            "task": "maintenance.ai_usage_rollup",
            "schedule": 3600.0,
            "options": {"queue": "maintenance"},
        }
    }
