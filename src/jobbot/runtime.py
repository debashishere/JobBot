"""Local asyncio Pipeline Stage runtime backed by DurableJobQueue."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import logging
from jobbot.models import Application, ApplicationStatus, Stage, StagePayload
from jobbot.queue import DurableJobQueue

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class StageResult:
    """Result returned by a Pipeline Stage handler upon successful execution."""

    next_status: ApplicationStatus
    payload: StagePayload | None = None
    audit_detail: str | None = None


StageHandler = Callable[[Application], Awaitable[StageResult]]


class PipelineRuntime:
    """Single-machine asyncio orchestrator running bounded Pipeline Stage workers."""

    def __init__(
        self,
        queue: DurableJobQueue,
        handlers: Mapping[Stage, StageHandler],
        poll_interval: float = 0.01,
        *,
        max_claims: Mapping[Stage, int] | None = None,
    ) -> None:
        self._queue = queue
        self._handlers = dict(handlers)
        self._poll_interval = poll_interval
        self._max_claims: dict[Stage, int] = {}
        if max_claims is not None:
            for stage, limit in max_claims.items():
                if limit < 0:
                    raise ValueError(
                        f"max_claims for {stage.value} must be non-negative, got {limit}"
                    )
                self._max_claims[stage] = limit
        self._claims_by_stage: dict[Stage, int] = {stage: 0 for stage in self._handlers}
        self._in_flight = 0
        self._tasks: list[asyncio.Task[None]] = []
        self._stage_wake_events: dict[Stage, asyncio.Event] = {}
        self._progress_event = asyncio.Event()
        self._transition_listener: Callable[[Any], None] | None = None

    def _stage_has_capacity(self, stage: Stage) -> bool:
        limit = self._max_claims.get(stage)
        return limit is None or self._claims_by_stage[stage] < limit

    def _on_queue_transition(self, _event: Any) -> None:
        for wake_event in self._stage_wake_events.values():
            wake_event.set()
        self._progress_event.set()

    async def start(self) -> None:
        """Start all registered stage workers in the background."""
        if self._tasks or not self._handlers:
            return
        self._claims_by_stage = {stage: 0 for stage in self._handlers}
        self._in_flight = 0
        self._progress_event.clear()
        self._stage_wake_events = {stage: asyncio.Event() for stage in self._handlers}
        if hasattr(self._queue, "add_transition_listener"):
            self._transition_listener = self._on_queue_transition
            self._queue.add_transition_listener(self._transition_listener)

        def _on_task_done(_task: asyncio.Task[None]) -> None:
            self._progress_event.set()

        tasks: list[asyncio.Task[None]] = []
        for stage, handler in self._handlers.items():
            task = asyncio.create_task(self._run_stage_worker(stage, handler))
            task.add_done_callback(_on_task_done)
            tasks.append(task)
        self._tasks = tasks

    async def stop(self) -> None:
        """Cancel all running stage workers and wait for clean shutdown."""
        if self._transition_listener is not None and hasattr(
            self._queue, "remove_transition_listener"
        ):
            self._queue.remove_transition_listener(self._transition_listener)
        self._transition_listener = None
        if not self._tasks:
            return
        tasks = self._tasks
        self._tasks = []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_stage_worker(self, stage: Stage, handler: StageHandler) -> None:
        worker_id = f"{stage.value}-worker"
        wake_event = self._stage_wake_events.setdefault(stage, asyncio.Event())
        idle_delay = self._poll_interval
        max_idle_delay = max(self._poll_interval, 0.25)

        while self._stage_has_capacity(stage):
            wake_event.clear()
            application = await self._queue.claim_next(stage, worker_id=worker_id)
            if application is None:
                try:
                    await asyncio.wait_for(wake_event.wait(), timeout=idle_delay)
                    idle_delay = self._poll_interval
                except TimeoutError:
                    idle_delay = min(idle_delay * 2, max_idle_delay)
                continue

            idle_delay = self._poll_interval
            self._claims_by_stage[stage] += 1
            self._in_flight += 1
            try:
                try:
                    result = await handler(application)
                except asyncio.CancelledError:
                    logger.warning(
                        "Stage %s cancelled while processing application %s",
                        stage.value,
                        application.application_id,
                        extra={
                            "application_id": application.application_id,
                            "stage": stage.value,
                        },
                    )
                    raise
                except Exception as exc:
                    logger.exception(
                        "Stage %s failed for application %s: %s",
                        stage.value,
                        application.application_id,
                        exc,
                        extra={
                            "application_id": application.application_id,
                            "stage": stage.value,
                        },
                    )
                    await self._queue.fail_stage(
                        application.application_id,
                        stage=stage,
                        error=str(exc) or type(exc).__name__,
                    )
                else:
                    try:
                        await self._queue.complete_stage(
                            application.application_id,
                            stage=stage,
                            next_status=result.next_status,
                            payload=result.payload,
                            detail=result.audit_detail,
                        )
                    except asyncio.CancelledError:
                        logger.warning(
                            "Stage %s cancelled during complete_stage for application %s",
                            stage.value,
                            application.application_id,
                            extra={
                                "application_id": application.application_id,
                                "stage": stage.value,
                            },
                        )
                        raise
                    except Exception as complete_exc:
                        logger.exception(
                            "complete_stage failed for stage %s application %s: %s",
                            stage.value,
                            application.application_id,
                            complete_exc,
                            extra={
                                "application_id": application.application_id,
                                "stage": stage.value,
                            },
                        )
                        try:
                            await self._queue.fail_stage(
                                application.application_id,
                                stage=stage,
                                error=str(complete_exc) or type(complete_exc).__name__,
                            )
                        except Exception:
                            logger.exception(
                                "Fallback fail_stage also failed for stage %s application %s",
                                stage.value,
                                application.application_id,
                                extra={
                                    "application_id": application.application_id,
                                    "stage": stage.value,
                                },
                            )
                        raise
            finally:
                self._in_flight -= 1
                self._progress_event.set()

    async def run_until_idle(self) -> None:
        """Run all registered stage workers concurrently until no stage work remains."""
        if not self._handlers:
            return

        await self.start()
        try:
            idle_check_interval = max(self._poll_interval, 0.05)
            while True:
                self._progress_event.clear()
                for task in self._tasks:
                    if task.done() and not task.cancelled():
                        exc = task.exception()
                        if exc is not None:
                            raise exc
                active_stages = [
                    stage for stage in self._handlers if self._stage_has_capacity(stage)
                ]
                if self._in_flight == 0 and not await self._queue.has_work_for(active_stages):
                    break
                try:
                    await asyncio.wait_for(
                        self._progress_event.wait(), timeout=idle_check_interval
                    )
                except TimeoutError:
                    pass
        finally:
            await self.stop()
