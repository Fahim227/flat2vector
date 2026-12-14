import asyncio
from collections.abc import Callable, Sequence

import structlog

from app.features.jobs.domain import Job, JobError, ProgressEvent
from app.features.jobs.metrics import record_finished
from app.features.jobs.ports import JobMetrics, ProgressBus
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.domain import (
    ALL_STYLES,
    JOB_NOT_RUNNING,
    SKETCH_FAILURE_DETAILS,
    SKETCH_STAGE_MESSAGES,
    START_PROGRESS,
    BudgetReservation,
    SketchGenerationError,
    SketchOption,
    SketchParams,
    SketchStyle,
    StyleOutcome,
    build_sketch_result,
    next_progress,
    sketch_failure,
)
from app.features.sketch_jobs.imaging import InvalidSketchImage, normalise_sketch, prepare_photo
from app.features.sketch_jobs.ports import AiBudget, PhotoResolver, SketchGenerator, SketchUnitOfWork
from app.features.sketch_jobs.prompt import PromptBuilder
from app.shared.errors import NotFound
from app.shared.ports import Clock, IdFactory, ObjectNotFound, ObjectStorage

log = structlog.get_logger(__name__)

_STAGE = "generating"


class SketchJobRunner:
    """The three steps of a sketch job (start, one generate per style, finalize).

    It does not subclass JobRunner because the work spans three Celery tasks.
    """

    def __init__(
        self,
        *,
        uow: Callable[[], SketchUnitOfWork],
        clock: Clock,
        bus: ProgressBus,
        photos: PhotoResolver,
        storage: ObjectStorage,
        generator: SketchGenerator,
        prompts: PromptBuilder,
        ids: IdFactory,
        cost_per_image_usd: float,
        budget: AiBudget,
        metrics: JobMetrics | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._bus = bus
        self._photos = photos
        self._storage = storage
        self._generator = generator
        self._prompts = prompts
        self._ids = ids
        self._cost = cost_per_image_usd
        self._budget = budget
        self._metrics = metrics

    async def _publish(self, job_id: str, event: ProgressEvent) -> None:
        try:
            await self._bus.publish(job_id, event)
        except Exception:
            log.warning("progress_publish_failed", exc_info=True)

    async def _settle(self, job: Job, *, images: int, calls: int) -> None:
        reservation = BudgetReservation.from_params(job.id, job.params.get("budget"))
        if reservation is None:
            log.info("ai_budget_no_reservation")
            return
        try:
            await self._budget.settle(reservation, images=images, calls=calls)
        except Exception:
            log.error("ai_budget_settle_failed", exc_info=True)  # never fails the job

    async def _publish_progress(self, job: Job) -> None:
        message = SKETCH_STAGE_MESSAGES.get(job.stage) if job.stage is not None else None
        await self._publish(job.id, ProgressEvent.from_job(job, message=message))

    async def start(self, job_id: str) -> list[SketchStyle] | None:
        with structlog.contextvars.bound_contextvars(job_id=job_id):
            async with self._uow() as uow:
                job = await uow.jobs.get(job_id, for_update=True)
                if job is None:
                    log.warning("job_missing")
                    return None
                if job.status.is_terminal:
                    log.info("job_already_terminal", status=job.status.value)
                    return None
                if job.status is JobStatus.RUNNING:
                    log.warning("sketch_job_already_started")
                    return None
                job.transition_to(JobStatus.RUNNING, now=self._clock.now())
                try:
                    params = SketchParams.from_params(job.params)
                except ValueError:
                    log.exception("sketch_params_invalid")
                    job.fail(
                        JobError("internal_error", SKETCH_FAILURE_DETAILS["internal_error"]),
                        now=self._clock.now(),
                    )
                    await uow.jobs.save(job)
                    await uow.commit()
                    failed = True
                else:
                    job.report(_STAGE, START_PROGRESS)
                    await uow.jobs.save(job)
                    await uow.commit()
                    failed = False
            if failed:
                record_finished(self._metrics, job)
                await self._settle(job, images=0, calls=0)
                await self._publish(job_id, ProgressEvent.from_job(job))
                return None
            await self._publish_progress(job)
            return list(params.styles)

    async def generate(self, job_id: str, style: SketchStyle, *, attempt: int, final: bool) -> StyleOutcome:
        with structlog.contextvars.bound_contextvars(job_id=job_id, style=style.value, attempt=attempt):
            state = _GenerateState(attempt=attempt)
            try:
                return await self._generate(job_id, style, attempt=attempt, final=final, state=state)
            except Exception:
                log.exception("sketch_style_failed_unexpectedly")
                calls = attempt if state.called else attempt - 1
                try:
                    return await self._final_failure(job_id, style, "internal_error", calls, state.n_styles)
                except Exception:
                    log.exception("sketch_style_failure_not_recorded")
                    return StyleOutcome(style, ok=False, error="internal_error", calls=calls)

    async def _generate(
        self, job_id: str, style: SketchStyle, *, attempt: int, final: bool, state: "_GenerateState"
    ) -> StyleOutcome:
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id)
            if job is None or job.status is not JobStatus.RUNNING:
                return StyleOutcome(style, ok=False, error=JOB_NOT_RUNNING, calls=attempt - 1)
            existing = await uow.options.get_for_style(job_id, style)
            if existing is not None:
                return StyleOutcome(style, ok=True, option_id=existing.id, calls=attempt - 1)
            params = SketchParams.from_params(job.params)
        state.n_styles = len(params.styles)
        upload_id = job.upload_id

        try:
            photo = await self._photos.resolve(upload_id)
            data = await self._storage.get(photo.storage_key)
            image = await asyncio.to_thread(prepare_photo, data)
        except (NotFound, ObjectNotFound, InvalidSketchImage):
            return await self._final_failure(job_id, style, "source_not_found", attempt - 1, state.n_styles)

        prompt = self._prompts.build(style, params.garment)
        state.called = True
        try:
            raw = await self._generator.generate(image, "image/jpeg", style, prompt)
        except SketchGenerationError as exc:
            if exc.retryable and not final:
                log.warning("sketch_style_retry", code=exc.code)
                return StyleOutcome(style, ok=False, error=exc.code, calls=attempt, retry=True)
            log.warning("sketch_style_failed", code=exc.code)
            return await self._final_failure(job_id, style, exc.code, attempt, state.n_styles)

        try:
            sketch = await asyncio.to_thread(normalise_sketch, raw)
        except InvalidSketchImage:
            log.warning("sketch_image_invalid")
            return await self._final_failure(job_id, style, "ai_refused", attempt, state.n_styles)

        option = SketchOption.new(
            id=self._ids.new("opt"),
            job_id=job_id,
            style=style,
            width=sketch.width,
            height=sketch.height,
            now=self._clock.now(),
        )
        await self._storage.put(option.storage_key, sketch.png, "image/png")

        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None or job.status is not JobStatus.RUNNING:
                try:
                    await self._storage.delete_prefix(option.storage_key)
                except Exception:
                    log.warning("sketch_orphan_delete_failed", exc_info=True)
                return StyleOutcome(style, ok=False, error=JOB_NOT_RUNNING, calls=attempt)
            await uow.options.add(option)
            job.report(_STAGE, next_progress(job.progress, state.n_styles))
            await uow.jobs.save(job)
            await uow.commit()
        await self._publish_progress(job)
        return StyleOutcome(style, ok=True, option_id=option.id, calls=attempt)

    async def _final_failure(
        self, job_id: str, style: SketchStyle, code: str, calls: int, n_styles: int
    ) -> StyleOutcome:
        job: Job | None = None
        async with self._uow() as uow:
            current = await uow.jobs.get(job_id, for_update=True)
            if current is not None and current.status is JobStatus.RUNNING:
                current.report(_STAGE, next_progress(current.progress, n_styles))
                await uow.jobs.save(current)
                await uow.commit()
                job = current
        if job is not None:
            await self._publish_progress(job)
        return StyleOutcome(style, ok=False, error=code, calls=calls)

    async def finalize(self, job_id: str, results: Sequence[object]) -> None:
        with structlog.contextvars.bound_contextvars(job_id=job_id):
            parsed = [StyleOutcome.from_dict(r) for r in results]
            outcomes = [o for o in parsed if o is not None]
            if len(outcomes) != len(results):
                log.warning("sketch_result_malformed", dropped=len(results) - len(outcomes))
            calls = sum(o.calls for o in outcomes)
            async with self._uow() as uow:
                job = await uow.jobs.get(job_id, for_update=True)
                if job is None or job.status.is_terminal:
                    log.info("job_finish_skipped", status=job.status.value if job else None)
                    return
                now = self._clock.now()
                try:
                    params = SketchParams.from_params(job.params)
                except ValueError:
                    log.exception("sketch_params_invalid")
                    job.fail(JobError("internal_error", SKETCH_FAILURE_DETAILS["internal_error"]), now=now)
                    await uow.jobs.save(job)
                    await uow.commit()
                    options: list[SketchOption] = []
                    failed: list[SketchStyle] = []
                else:
                    options = await uow.options.list_for_job(job_id)
                    done = {o.style for o in options}
                    failed = [s for s in ALL_STYLES if s in params.styles and s not in done]
                    if options:
                        job.succeed(build_sketch_result(options, failed, calls, self._cost), now=now)
                    else:
                        by_style = {o.style: o.error for o in outcomes}
                        job.fail(
                            sketch_failure([by_style.get(s) or "internal_error" for s in failed]),
                            now=now,
                        )
                    await uow.jobs.save(job)
                    await uow.commit()
                    log.info(
                        "sketch_job_usage",
                        calls=calls,
                        images=len(options),
                        estimated_cost_usd=round(len(options) * self._cost, 4),
                        failed_styles=[s.value for s in failed],
                        status=job.status.value,
                    )
            record_finished(self._metrics, job)
            await self._settle(job, images=len(options), calls=calls)
            await self._publish(job_id, ProgressEvent.from_job(job))


class _GenerateState:
    """What the failure handler needs to know about how far one generate call got."""

    def __init__(self, *, attempt: int) -> None:
        self.attempt = attempt
        self.called = False
        self.n_styles = 1
