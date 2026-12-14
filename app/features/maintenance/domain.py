from dataclasses import dataclass
from datetime import datetime, timedelta

from app.features.jobs.domain import RUN_HARD_LIMIT_S, JobError, JobType

STUCK_MARGIN_S = 60
CLEANUP_BATCH_SIZE = 200
WORKER_TIMEOUT = JobError("worker_timeout", "The job took too long and was stopped.")


def stuck_cutoff(now: datetime, job_type: JobType) -> datetime:
    """Running jobs that started before this are stuck: hard limit plus a margin."""
    return now - timedelta(seconds=RUN_HARD_LIMIT_S[job_type] + STUCK_MARGIN_S)


# These duplicate the key layouts of vector_jobs, sketch_jobs and uploads, which this feature can't
# import; a unit test asserts they match.
def job_prefixes(job_id: str) -> tuple[str, str]:
    return f"results/{job_id}/", f"sketches/{job_id}/"


def upload_prefix(upload_id: str) -> str:
    return f"uploads/{upload_id}/"


@dataclass(frozen=True)
class CleanupReport:
    jobs: int
    uploads: int
    objects: int
