"""Job counters and durations for Prometheus.

Process model: the API (gunicorn workers) and every Celery worker finish jobs, so these use
prometheus_client's multiprocess mode (PROMETHEUS_MULTIPROC_DIR) and each service exposes the
merged values on its own internal metrics port. Prometheus sums the series across services.
"""

from prometheus_client import Counter, Histogram

from app.features.jobs.domain import Job, JobType
from app.features.jobs.state_machine import JobStatus

TERMINAL_STATUSES = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELED)
DURATION_BUCKETS = (0.5, 1, 2, 5, 10, 20, 30, 60, 120, 180, 300, 600)

JOBS_TOTAL = Counter("jobs_total", "Jobs that reached a terminal status", ["type", "status"])
JOB_DURATION = Histogram(
    "job_duration_seconds",
    "Seconds from start to the terminal status, for jobs that started",
    ["type"],
    buckets=DURATION_BUCKETS,
)


def init_series() -> None:
    """Create every series at 0. A counter first seen at 1 hides that increment from increase()/rate().

    Call it once from the process that owns the metrics port, after PROMETHEUS_MULTIPROC_DIR was
    emptied (not at import: files created before the reset would be unlinked under the process).
    """
    for job_type in JobType:
        JOB_DURATION.labels(job_type.value)
        for status in TERMINAL_STATUSES:
            JOBS_TOTAL.labels(job_type.value, status.value)


class PrometheusJobMetrics:
    def job_finished(self, job: Job) -> None:
        JOBS_TOTAL.labels(job.type.value, job.status.value).inc()
        if job.started_at is not None and job.finished_at is not None:
            JOB_DURATION.labels(job.type.value).observe(
                max((job.finished_at - job.started_at).total_seconds(), 0.0)
            )
