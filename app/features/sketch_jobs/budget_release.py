import structlog

from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.domain import BudgetReservation
from app.features.sketch_jobs.ports import AiBudget

log = structlog.get_logger(__name__)


class SketchBudgetRelease:
    """Settles a sketch job's AI budget hold when something else (cancel, sweep) ended the job."""

    def __init__(self, budget: AiBudget) -> None:
        self._budget = budget

    async def job_stopped(self, job: Job, *, was_running: bool) -> None:
        if job.type is not JobType.SKETCH:
            return
        reservation = BudgetReservation.from_params(job.id, job.params.get("budget"))
        if reservation is None:
            return
        # Queued: nothing was generated, release it all.
        # Running: calls in flight may still bill, so charge the whole hold.
        images = reservation.images if was_running else 0
        await self._budget.settle(reservation, images=images, calls=0)
        log.info("ai_budget_released_on_stop", job_id=job.id, charged_images=images)
