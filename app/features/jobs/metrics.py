import structlog

from app.features.jobs.domain import Job
from app.features.jobs.ports import JobMetrics

log = structlog.get_logger(__name__)


def record_finished(metrics: JobMetrics | None, job: Job) -> None:
    """Count a terminal job. Metrics never fail a job, so errors are only logged."""
    if metrics is None:
        return
    try:
        metrics.job_finished(job)
    except Exception:
        log.warning("job_metrics_failed", exc_info=True)


class JobStoppedMetrics:
    """JobStoppedHook that counts jobs ended by a cancel or a sweep."""

    def __init__(self, metrics: JobMetrics) -> None:
        self._metrics = metrics

    async def job_stopped(self, job: Job, *, was_running: bool) -> None:
        self._metrics.job_finished(job)
