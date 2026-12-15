"""Local loopback FastAPI HTTP/SSE backend (`jobbot ui`) and in-process RunManager."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ipaddress
import json
import logging
from pathlib import Path
from typing import Annotated, Any, Literal
import uuid

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, ConfigDict, Field

from jobbot.browser import ChromiumNotInstalledError
from jobbot.config import (
    AshbySourceConfig,
    GreenhouseSourceConfig,
    JobBotConfig,
    JobSpySourceConfig,
    LeverSourceConfig,
    RssSourceConfig,
    SourceConfig,
)
from jobbot.discovery import (
    DiscoveryReport,
    DiscoveryRunner,
    JobSpyNotInstalledError,
    SourceDiscoverySummary,
    build_sources,
)
from jobbot.doctor import CheckStatus, DoctorReport, run_doctor
from jobbot.embeddings import EmbeddingStore
from jobbot.evaluation import (
    EvaluationReport,
    default_eval_report_path,
    default_eval_sandbox_dir,
    evaluate_from_config,
)
from jobbot.logs import (
    configure_logging,
    flush_logging,
    install_asyncio_exception_handler,
    record_crash,
    record_issue,
    resolve_logs_dir,
)
from jobbot.models import (
    Application,
    ApplicationStatus,
    ApprovalDecision,
    QueueTransitionEvent,
    Stage,
    SubmissionMode,
)
from jobbot.pipeline import PipelineRunSummary, run_pipeline
from jobbot.profile import ProfileValidationError, load_master_profile
from jobbot.providers import ProviderError, build_embedding_provider, build_llm_client
from jobbot.queue import (
    REQUEUE_SOURCE_STATUSES,
    REQUEUE_TARGET_STATUSES,
    DurableJobQueue,
)
from jobbot.submission import (
    ATSSubmitterRegistry,
    BrowserContextProvider,
    HandoffDecision,
    SubmissionRunSummary,
    build_default_submitter_registry,
    submit_applications,
)

logger = logging.getLogger(__name__)

ALLOWED_ARTIFACT_NAMES: frozenset[str] = frozenset(
    {
        "resume.pdf",
        "cover_letter.pdf",
        "cover_letter.txt",
        "package.json",
        "pre_submit.png",
        "confirmation.png",
    }
)

_ARTIFACT_MEDIA_TYPES: dict[str, str] = {
    "resume.pdf": "application/pdf",
    "cover_letter.pdf": "application/pdf",
    "cover_letter.txt": "text/plain; charset=utf-8",
    "package.json": "application/json",
    "pre_submit.png": "image/png",
    "confirmation.png": "image/png",
}

_INLINE_ARTIFACTS: frozenset[str] = frozenset(
    {"resume.pdf", "cover_letter.pdf", "pre_submit.png", "confirmation.png"}
)

RunKind = Literal["discover", "pipeline", "submit", "eval"]
UI_STATIC_DIR = Path(__file__).resolve().parent / "ui_static"


def is_loopback_host(host: str) -> bool:
    """Return True if host resolves strictly to loopback (`127.0.0.1`, `localhost`, `::1`)."""
    cleaned = host.strip().lower()
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


class ApiError(Exception):
    """Structured HTTP error serialized into `{error: {code, message, details}}`."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = dict(details) if details is not None else {}


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Mapping[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": dict(details) if details is not None else {},
            }
        },
    )


class DoctorRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_providers: bool = False
    check_sources: bool = False


class ApprovalRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ApprovalDecision


class RetryRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_status: ApplicationStatus
    detail: str | None = None
    confirm_submission_requeue: bool = False


class DiscoverRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    per_source_limit: int | None = Field(default=None, gt=0)


class PipelineRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skip_discover: bool = False
    limit: int | None = Field(default=None, gt=0)


class SubmitRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: SubmissionMode = SubmissionMode.STOP_BEFORE_SUBMIT
    limit: int | None = Field(default=None, gt=0)
    headless: bool = False


class EvalRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int | None = Field(default=None, gt=0)
    skip_discover: bool = False
    dry_run_submit: bool = False
    headless: bool = False


class HandoffResolveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: str = Field(min_length=1)
    decision: HandoffDecision


@dataclass
class _PendingHandoff:
    run_id: str
    application_id: str
    title: str
    company: str
    current_url: str | None
    reason: str
    missing_fields: tuple[str, ...]
    mode: SubmissionMode
    future: asyncio.Future[HandoffDecision]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "application_id": self.application_id,
            "title": self.title,
            "company": self.company,
            "current_url": self.current_url,
            "reason": self.reason,
            "missing_fields": list(self.missing_fields),
            "mode": self.mode.value,
        }


@dataclass
class ActiveRunState:
    run_id: str
    kind: RunKind
    started_at: datetime
    params: dict[str, Any]
    pending_handoff: _PendingHandoff | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "kind": self.kind,
            "started_at": self.started_at.isoformat(),
            "pending_handoff": (
                self.pending_handoff.to_dict() if self.pending_handoff is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class CompletedRunState:
    run_id: str
    kind: RunKind
    started_at: datetime
    finished_at: datetime
    status: Literal["completed", "failed"]
    summary: dict[str, Any] | None
    error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "kind": self.kind,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "status": self.status,
            "summary": self.summary,
            "error": self.error,
        }


class SSEHub:
    """In-memory pub/sub fan-out for structured SSE events."""

    def __init__(self, *, heartbeat_seconds: float = 15.0) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._heartbeat_seconds = heartbeat_seconds

    def publish(self, event_name: str, payload: dict[str, Any]) -> None:
        for subscriber in tuple(self._subscribers):
            subscriber.put_nowait((event_name, payload))

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[tuple[str, dict[str, Any]]]]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    async def stream_events(self, request: Request) -> AsyncIterator[str]:
        async with self.subscribe() as sub_queue:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event_name, payload = await asyncio.wait_for(
                        sub_queue.get(),
                        timeout=self._heartbeat_seconds,
                    )
                except TimeoutError:
                    event_name = "heartbeat"
                    payload = {"ts": datetime.now(timezone.utc).isoformat()}
                data_json = json.dumps(payload, default=str)
                yield f"event: {event_name}\ndata: {data_json}\n\n"


def _summarize_discovery_report(report: DiscoveryReport) -> dict[str, Any]:
    return {
        "total_discovered": report.total_discovered,
        "total_enqueued": report.total_enqueued,
        "total_deduplicated": report.total_deduplicated,
        "total_filtered_stale": report.total_filtered_stale,
        "total_errors": report.total_errors,
        "sources": [
            {
                "source_name": item.source_name,
                "source_type": item.source_type,
                "discovered": item.discovered,
                "enqueued": item.enqueued,
                "deduplicated": item.deduplicated,
                "filtered_stale": item.filtered_stale,
                "error": item.error,
            }
            for item in report.sources
        ],
    }


def _summarize_pipeline_report(summary: PipelineRunSummary) -> dict[str, Any]:
    return {
        "recovered_claims": summary.recovered_claims,
        "discovery": (
            _summarize_discovery_report(summary.discovery)
            if summary.discovery is not None
            else None
        ),
        "profile_sync": {
            "model_id": summary.profile_sync.model_id,
            "embedded_count": summary.profile_sync.embedded_count,
            "skipped_count": summary.profile_sync.skipped_count,
            "deleted_count": summary.profile_sync.deleted_count,
        },
        "matched": summary.matched,
        "passed_matching": summary.passed_matching,
        "skipped_matching": summary.skipped_matching,
        "tailored": summary.tailored,
        "auto_approved": summary.auto_approved,
        "failed": summary.failed,
        "awaiting_approval": summary.awaiting_approval,
    }


def _summarize_submission_report(summary: SubmissionRunSummary) -> dict[str, Any]:
    return {
        "claimed": summary.claimed,
        "submitted": summary.submitted,
        "pre_submit_paused": summary.pre_submit_paused,
        "skipped": summary.skipped,
        "failed": summary.failed,
        "unsupported_ats": summary.unsupported_ats,
    }


class RunManager:
    """Single-process asyncio run coordinator guarded by one active-run lock (ADR 0007)."""

    def __init__(
        self,
        config: JobBotConfig,
        queue: DurableJobQueue,
        hub: SSEHub,
        *,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        submit_registry: ATSSubmitterRegistry | None = None,
        browser_context_provider: BrowserContextProvider | None = None,
        eval_config_override: JobBotConfig | None = None,
    ) -> None:
        self._config = config
        self._queue = queue
        self._hub = hub
        self._lock = asyncio.Lock()
        self._active: ActiveRunState | None = None
        self._last_completed: CompletedRunState | None = None
        self._http_client_factory = http_client_factory or (
            lambda: httpx.AsyncClient(follow_redirects=True)
        )
        self._submit_registry = submit_registry
        self._browser_context_provider = browser_context_provider
        self._eval_config_override = eval_config_override

    @property
    def active_run(self) -> ActiveRunState | None:
        return self._active

    @property
    def last_completed(self) -> CompletedRunState | None:
        return self._last_completed

    def on_queue_transition(self, event: QueueTransitionEvent) -> None:
        self._hub.publish(
            "application_updated",
            {
                "application_id": event.application_id,
                "stage": event.stage.value if event.stage is not None else None,
                "status": event.status.value,
                "detail": event.detail,
            },
        )

    async def start_run(
        self,
        kind: RunKind,
        params: dict[str, Any],
        runner_coro: Callable[[str, Callable[[SourceDiscoverySummary], None]], Any],
    ) -> ActiveRunState:
        if self._lock.locked() or self._active is not None:
            active_kind = self._active.kind if self._active is not None else "unknown"
            raise ApiError(
                409,
                "run_in_progress",
                f"Another pipeline run ({active_kind}) is already active.",
                details={"active_run": self._active.to_dict() if self._active else None},
            )

        await self._lock.acquire()
        run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        started_at = datetime.now(timezone.utc)
        state = ActiveRunState(
            run_id=run_id,
            kind=kind,
            started_at=started_at,
            params=dict(params),
        )
        self._active = state
        self._hub.publish(
            "run_started",
            {"run_id": run_id, "kind": kind, "params": dict(params)},
        )

        def _emit_source_complete(summary: SourceDiscoverySummary) -> None:
            self._hub.publish(
                "discovery_source_completed",
                {
                    "run_id": run_id,
                    "source": summary.source_name,
                    "discovered": summary.discovered,
                    "enqueued": summary.enqueued,
                    "deduplicated": summary.deduplicated,
                    "filtered_stale": summary.filtered_stale,
                    "error": summary.error,
                },
            )

        async def _execute() -> None:
            status: Literal["completed", "failed"] = "completed"
            summary_dict: dict[str, Any] | None = None
            error_msg: str | None = None
            try:
                summary_dict = await runner_coro(run_id, _emit_source_complete)
            except asyncio.CancelledError:
                status = "failed"
                error_msg = "Run cancelled"
                raise
            except Exception as exc:
                status = "failed"
                error_msg = f"{type(exc).__name__}: {exc}"
                record_crash(
                    f"Run {run_id} ({kind}) failed: {exc}",
                    logger_name="jobbot.ui_server",
                    command="ui",
                    stage=kind,
                    exc=exc,
                )
            finally:
                if state.pending_handoff is not None and not state.pending_handoff.future.done():
                    state.pending_handoff.future.cancel()
                state.pending_handoff = None
                finished_at = datetime.now(timezone.utc)
                self._last_completed = CompletedRunState(
                    run_id=run_id,
                    kind=kind,
                    started_at=started_at,
                    finished_at=finished_at,
                    status=status,
                    summary=summary_dict,
                    error=error_msg,
                )
                self._active = None
                if self._lock.locked():
                    self._lock.release()
                self._hub.publish(
                    "run_finished",
                    {
                        "run_id": run_id,
                        "kind": kind,
                        "status": status,
                        "summary": summary_dict,
                        "error": error_msg,
                    },
                )
                flush_logging()

        state.task = asyncio.create_task(_execute())
        return state

    async def start_discover(self, body: DiscoverRunBody) -> ActiveRunState:
        async def _run(_run_id: str, emit_source: Callable[[SourceDiscoverySummary], None]) -> dict[str, Any]:
            async with self._http_client_factory() as client:
                sources = build_sources(self._config.sources, client)
                runner = DiscoveryRunner(
                    self._queue,
                    sources,
                    max_age_days=self._config.max_age_days,
                    per_source_limit=body.per_source_limit,
                    on_source_complete=emit_source,
                )
                report = await runner.run()
                return _summarize_discovery_report(report)

        return await self.start_run("discover", body.model_dump(), _run)

    async def start_pipeline(self, body: PipelineRunBody) -> ActiveRunState:
        async def _run(_run_id: str, emit_source: Callable[[SourceDiscoverySummary], None]) -> dict[str, Any]:
            profile = load_master_profile(self._config.profile_path)
            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(self._http_client_factory())
                embedding_store = await stack.enter_async_context(
                    EmbeddingStore(self._config.db_path)
                )
                embedder = build_embedding_provider(self._config.providers.embedding, client)
                matching_llm = build_llm_client(self._config.providers.matching, client)
                tailoring_llm = build_llm_client(self._config.providers.tailoring, client)
                sources = () if body.skip_discover else build_sources(self._config.sources, client)
                summary = await run_pipeline(
                    self._queue,
                    profile=profile,
                    config=self._config,
                    embedding_store=embedding_store,
                    embedding_provider=embedder,
                    matching_llm_client=matching_llm,
                    tailoring_llm_client=tailoring_llm,
                    sources=sources,
                    skip_discover=body.skip_discover,
                    limit=body.limit,
                    on_source_complete=emit_source,
                )
                return _summarize_pipeline_report(summary)

        return await self.start_run("pipeline", body.model_dump(), _run)

    async def start_submit(self, body: SubmitRunBody) -> ActiveRunState:
        async def _run(run_id: str, _emit_source: Callable[[SourceDiscoverySummary], None]) -> dict[str, Any]:
            profile = load_master_profile(self._config.profile_path)

            async def _handoff_handler(
                application: Application,
                *,
                reason: str,
                missing_fields: Sequence[str] = (),
                current_url: str | None = None,
                mode: SubmissionMode = SubmissionMode.LIVE,
            ) -> HandoffDecision:
                active = self._active
                if active is None or active.run_id != run_id:
                    return HandoffDecision.FAIL
                loop = asyncio.get_running_loop()
                future: asyncio.Future[HandoffDecision] = loop.create_future()
                pending = _PendingHandoff(
                    run_id=run_id,
                    application_id=application.application_id,
                    title=application.listing.title,
                    company=application.listing.company,
                    current_url=current_url,
                    reason=reason,
                    missing_fields=tuple(missing_fields),
                    mode=mode,
                    future=future,
                )
                active.pending_handoff = pending
                self._hub.publish("handoff_required", pending.to_dict())
                try:
                    return await future
                finally:
                    if active.pending_handoff is pending:
                        active.pending_handoff = None

            summary = await submit_applications(
                self._queue,
                profile=profile,
                artifacts_dir=self._config.artifacts_dir,
                browser_profile_dir=self._config.browser_profile_dir,
                registry=self._submit_registry or build_default_submitter_registry(),
                mode=body.mode,
                headless=body.headless,
                limit=body.limit,
                handoff_handler=_handoff_handler,
                browser_context_provider=self._browser_context_provider,
            )
            return _summarize_submission_report(summary)

        return await self.start_run(
            "submit",
            {"mode": body.mode.value, "limit": body.limit, "headless": body.headless},
            _run,
        )

    async def start_eval(self, body: EvalRunBody) -> ActiveRunState:
        async def _run(_run_id: str, emit_source: Callable[[SourceDiscoverySummary], None]) -> dict[str, Any]:
            if self._eval_config_override is not None:
                eval_cfg = self._eval_config_override
            else:
                eval_cfg = self._config.with_overrides(
                    sandbox_dir=default_eval_sandbox_dir(self._config.workspace_dir)
                )
            report_path = default_eval_report_path(eval_cfg)
            async with self._http_client_factory() as client:
                report: EvaluationReport = await evaluate_from_config(
                    eval_cfg,
                    per_source_limit=None if body.skip_discover else body.limit,
                    skip_discover=body.skip_discover,
                    limit=body.limit if body.skip_discover else None,
                    dry_run_submit=body.dry_run_submit,
                    headless_submit=body.headless,
                    report_json_path=report_path,
                    http_client=client,
                    submit_registry=self._submit_registry,
                    browser_context_provider=self._browser_context_provider,
                    on_source_complete=emit_source,
                )
                return report.to_dict()

        return await self.start_run("eval", body.model_dump(), _run)

    def resolve_handoff(self, body: HandoffResolveBody) -> dict[str, Any]:
        active = self._active
        if (
            active is None
            or active.pending_handoff is None
            or active.pending_handoff.application_id != body.application_id
            or active.pending_handoff.future.done()
        ):
            raise ApiError(
                409,
                "no_pending_handoff",
                f"No pending handoff for application {body.application_id}.",
            )
        pending = active.pending_handoff
        pending.future.set_result(body.decision)
        payload = {
            "run_id": active.run_id,
            "application_id": body.application_id,
            "decision": body.decision.value,
        }
        self._hub.publish("handoff_resolved", payload)
        return payload

    async def shutdown(self) -> None:
        active = self._active
        if active is not None and active.task is not None and not active.task.done():
            active.task.cancel()
            await asyncio.gather(active.task, return_exceptions=True)


def _sanitize_source(source: SourceConfig) -> dict[str, Any]:
    if isinstance(source, GreenhouseSourceConfig):
        default_name = f"greenhouse:{source.board_token}"
    elif isinstance(source, LeverSourceConfig):
        default_name = f"lever:{source.site}"
    elif isinstance(source, AshbySourceConfig):
        default_name = f"ashby:{source.board_name}"
    elif isinstance(source, RssSourceConfig):
        default_name = source.name
    elif isinstance(source, JobSpySourceConfig):
        default_name = f"jobspy:{','.join(source.sites)}"
    else:
        default_name = "unknown"
    return {
        "type": source.type,
        "name": source.name or default_name,
        "enabled": source.enabled,
    }


def _sanitize_config(config: JobBotConfig) -> dict[str, Any]:
    return {
        "workspace_dir": str(config.workspace_dir),
        "profile_path": str(config.profile_path),
        "db_path": str(config.db_path),
        "artifacts_dir": str(config.artifacts_dir),
        "browser_profile_dir": str(config.browser_profile_dir),
        "max_age_days": config.max_age_days,
        "matching": {
            "min_embedding_similarity": config.matching.min_embedding_similarity,
            "min_fit_score": config.matching.min_fit_score,
            "top_k_bullets": config.matching.top_k_bullets,
        },
        "providers": {
            "embedding": {
                "provider": config.providers.embedding.provider,
                "model": config.providers.embedding.model,
                "dimensions": config.providers.embedding.dimensions,
            },
            "matching": {
                "provider": config.providers.matching.provider,
                "model": config.providers.matching.model,
                "api_key_env": config.providers.matching.api_key_env,
            },
            "tailoring": {
                "provider": config.providers.tailoring.provider,
                "model": config.providers.tailoring.model,
                "api_key_env": config.providers.tailoring.api_key_env,
            },
        },
        "sources": [_sanitize_source(src) for src in config.sources],
        "auto_approve": {
            "enabled": config.auto_approve.enabled,
            "allowed_ats": list(config.auto_approve.allowed_ats),
            "allowed_companies": list(config.auto_approve.allowed_companies),
            "min_fit_score": config.auto_approve.min_fit_score,
        },
    }


def _serialize_doctor_report(report: DoctorReport) -> dict[str, Any]:
    return {
        "exit_code": report.exit_code,
        "summary": {
            "passed": report.passed_count,
            "warned": report.warn_count,
            "failed": report.fail_count,
        },
        "checks": [
            {
                "name": check.name,
                "status": check.status.value,
                "summary": check.summary,
                "remediation": check.remediation,
                "latency_ms": check.latency_ms,
            }
            for check in report.checks
        ],
    }


def _artifact_url(application_id: str, artifact_name: str) -> str:
    return f"/api/applications/{application_id}/artifacts/{artifact_name}"


def _list_available_artifacts(artifacts_dir: Path, application_id: str) -> list[str]:
    app_dir = (artifacts_dir / application_id).resolve()
    if not app_dir.is_dir():
        return []
    ordered = (
        "resume.pdf",
        "cover_letter.pdf",
        "cover_letter.txt",
        "package.json",
        "pre_submit.png",
        "confirmation.png",
    )
    return [name for name in ordered if (app_dir / name).is_file()]


def _serialize_application_summary(app: Application) -> dict[str, Any]:
    assessment = app.get_match_assessment()
    package = app.get_tailored_package()
    outcome = app.get_submission_outcome()
    return {
        "application_id": app.application_id,
        "status": app.status.value,
        "claimed_by": app.claimed_by,
        "approval_decision": app.approval_decision.value if app.approval_decision else None,
        "error": app.error,
        "listing": {
            "job_id": app.listing.job_id,
            "title": app.listing.title,
            "company": app.listing.company,
            "apply_url": app.listing.apply_url,
            "posted_at": app.listing.posted_at.isoformat(),
            "source": app.listing.source,
            "location": app.listing.location,
            "work_mode": app.listing.work_mode,
            "salary_min": app.listing.salary_min,
            "salary_max": app.listing.salary_max,
            "currency": app.listing.currency,
            "canonical_key": app.listing.canonical_key,
        },
        "fit_score": assessment.fit_score if assessment is not None else None,
        "embedding_similarity": (
            assessment.embedding_similarity if assessment is not None else None
        ),
        "provenance_passed": (
            package.provenance_report.passed if package is not None else None
        ),
        "used_fallback": (
            package.provenance_report.used_fallback if package is not None else None
        ),
        "ats_adapter": outcome.ats_adapter if outcome is not None else None,
    }


def _serialize_application_detail(app: Application, artifacts_dir: Path) -> dict[str, Any]:
    assessment = app.get_match_assessment()
    package = app.get_tailored_package()
    outcome = app.get_submission_outcome()
    app_id = app.application_id

    tailored_payload: dict[str, Any] | None = None
    if package is not None:
        tailored_payload = {
            "resume_pdf_url": _artifact_url(app_id, "resume.pdf"),
            "cover_letter_pdf_url": _artifact_url(app_id, "cover_letter.pdf"),
            "cover_letter_txt_url": _artifact_url(app_id, "cover_letter.txt"),
            "package_json_url": _artifact_url(app_id, "package.json"),
            "provenance_report": {
                "passed": package.provenance_report.passed,
                "violations": list(package.provenance_report.violations),
                "fallback_bullet_ids": list(package.provenance_report.fallback_bullet_ids),
                "retries": package.provenance_report.retries,
                "used_fallback": package.provenance_report.used_fallback,
            },
            "kept_bullet_ids": list(package.kept_bullet_ids),
            "trimmed_bullet_ids": list(package.trimmed_bullet_ids),
            "auto_approved": package.auto_approved,
            "auto_approved_reason": package.auto_approved_reason,
        }

    outcome_payload: dict[str, Any] | None = None
    if outcome is not None:
        outcome_payload = {
            "ats_adapter": outcome.ats_adapter,
            "mode": outcome.mode.value,
            "final_url": outcome.final_url,
            "confirmation_text": outcome.confirmation_text,
            "submitted_at": outcome.submitted_at.isoformat() if outcome.submitted_at else None,
            "confirmation_screenshot_url": (
                _artifact_url(app_id, "confirmation.png")
                if outcome.confirmation_screenshot_path is not None
                else None
            ),
            "pre_submit_screenshot_url": (
                _artifact_url(app_id, "pre_submit.png")
                if outcome.pre_submit_screenshot_path is not None
                else None
            ),
        }

    return {
        "application_id": app.application_id,
        "status": app.status.value,
        "claimed_by": app.claimed_by,
        "approval_decision": app.approval_decision.value if app.approval_decision else None,
        "error": app.error,
        "listing": {
            "job_id": app.listing.job_id,
            "title": app.listing.title,
            "company": app.listing.company,
            "apply_url": app.listing.apply_url,
            "description": app.listing.description,
            "posted_at": app.listing.posted_at.isoformat(),
            "source": app.listing.source,
            "location": app.listing.location,
            "work_mode": app.listing.work_mode,
            "salary_min": app.listing.salary_min,
            "salary_max": app.listing.salary_max,
            "currency": app.listing.currency,
            "canonical_key": app.listing.canonical_key,
        },
        "match_assessment": (
            {
                "hard_constraint_rejections": list(assessment.hard_constraint_rejections),
                "embedding_similarity": assessment.embedding_similarity,
                "top_bullet_ids": list(assessment.top_bullet_ids),
                "fit_score": assessment.fit_score,
                "missing_must_haves": list(assessment.missing_must_haves),
                "matching_highlights": list(assessment.matching_highlights),
                "skipped_reason": assessment.skipped_reason,
            }
            if assessment is not None
            else None
        ),
        "tailored_package": tailored_payload,
        "submission_outcome": outcome_payload,
        "audit_history": [
            {
                "stage": ev.stage.value if ev.stage is not None else None,
                "status": ev.status.value,
                "detail": ev.detail,
                "created_at": ev.created_at.isoformat() if ev.created_at is not None else None,
            }
            for ev in app.audit_history
        ],
        "available_artifacts": _list_available_artifacts(artifacts_dir, app.application_id),
    }


def _resolve_artifact_path(
    artifacts_dir: Path,
    application_id: str,
    artifact_name: str,
) -> Path:
    if artifact_name not in ALLOWED_ARTIFACT_NAMES:
        raise ApiError(
            404,
            "artifact_not_found",
            f"Unknown artifact {artifact_name!r}.",
        )
    if "/" in application_id or "\\" in application_id or application_id in {".", ".."}:
        raise ApiError(404, "artifact_not_found", "Invalid application_id.")
    base_dir = artifacts_dir.resolve()
    app_dir = (base_dir / application_id).resolve()
    if not app_dir.is_relative_to(base_dir) or app_dir == base_dir:
        raise ApiError(404, "artifact_not_found", "Invalid application_id.")
    target = (app_dir / artifact_name).resolve()
    if not target.is_relative_to(app_dir) or not target.is_file():
        raise ApiError(
            404,
            "artifact_not_found",
            f"Artifact {artifact_name!r} not found for application {application_id}.",
        )
    return target


def create_ui_app(
    config: JobBotConfig,
    *,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    submit_registry: ATSSubmitterRegistry | None = None,
    browser_context_provider: BrowserContextProvider | None = None,
    eval_config_override: JobBotConfig | None = None,
    heartbeat_seconds: float = 15.0,
    static_dir: Path | None = None,
) -> FastAPI:
    """Create the local FastAPI application for the JobBot Pipeline Cockpit (`jobbot ui`)."""
    configure_logging(resolve_logs_dir(config), command="ui")
    queue = DurableJobQueue(config.db_path)
    hub = SSEHub(heartbeat_seconds=heartbeat_seconds)
    run_manager = RunManager(
        config,
        queue,
        hub,
        http_client_factory=http_client_factory,
        submit_registry=submit_registry,
        browser_context_provider=browser_context_provider,
        eval_config_override=eval_config_override,
    )

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        install_asyncio_exception_handler(asyncio.get_running_loop())
        await queue.open(recover_stale=True)
        queue.add_transition_listener(run_manager.on_queue_transition)
        app.state.queue = queue
        app.state.run_manager = run_manager
        app.state.sse_hub = hub
        try:
            yield
        finally:
            await run_manager.shutdown()
            queue.remove_transition_listener(run_manager.on_queue_transition)
            await queue.close()
            flush_logging()

    app = FastAPI(title="JobBot Pipeline Cockpit API", lifespan=_lifespan)

    @app.exception_handler(ApiError)
    async def _handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        if exc.status_code >= 500:
            record_issue(exc.message, logger_name="jobbot.ui_server", command="ui", exc=exc)
        return _error_response(exc.status_code, exc.code, exc.message, details=exc.details)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            422,
            "validation_error",
            "Request validation failed.",
            details={"errors": exc.errors()},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        record_crash(
            f"Unhandled API error: {exc}",
            logger_name="jobbot.ui_server",
            command="ui",
            exc=exc,
        )
        flush_logging()
        return _error_response(500, "internal_error", str(exc))

    @app.get("/api/health")
    async def get_health() -> dict[str, Any]:
        active = run_manager.active_run
        return {
            "status": "ok",
            "active_run": active.to_dict() if active is not None else None,
            "pending_handoff": (
                active.pending_handoff.to_dict()
                if active is not None and active.pending_handoff is not None
                else None
            ),
        }

    @app.post("/api/doctor")
    async def post_doctor(body: DoctorRequestBody | None = None) -> dict[str, Any]:
        req = body or DoctorRequestBody()
        if http_client_factory is not None:
            async with http_client_factory() as client:
                report = await run_doctor(
                    config,
                    check_providers=req.check_providers,
                    check_sources=req.check_sources,
                    http_client=client,
                )
        else:
            report = await run_doctor(
                config,
                check_providers=req.check_providers,
                check_sources=req.check_sources,
            )
        return _serialize_doctor_report(report)

    @app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        return _sanitize_config(config)

    @app.get("/api/queue/status")
    async def get_queue_status() -> dict[str, Any]:
        counts = await queue.count_by_status()
        return {
            "total": sum(counts.values()),
            "counts": {status.value: counts.get(status, 0) for status in ApplicationStatus},
        }

    @app.get("/api/applications")
    async def list_applications(
        status: Annotated[list[ApplicationStatus] | None, Query()] = None,
        source: str | None = None,
        q: str | None = None,
        limit: Annotated[int, Query(ge=1)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        page = await queue.query_applications(
            status=status,
            source=source,
            q=q,
            limit=limit,
            offset=offset,
        )
        return {
            "total": page.total,
            "limit": page.limit,
            "offset": page.offset,
            "items": [_serialize_application_summary(item) for item in page.items],
        }

    @app.get("/api/applications/{application_id}")
    async def get_application(application_id: str) -> dict[str, Any]:
        try:
            application = await queue.get_application(application_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "application_not_found",
                f"Application not found: {application_id}",
            ) from exc
        return _serialize_application_detail(application, config.artifacts_dir)

    @app.get("/api/applications/{application_id}/artifacts/{artifact_name}")
    async def get_artifact(application_id: str, artifact_name: str) -> FileResponse:
        try:
            await queue.get_application(application_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "application_not_found",
                f"Application not found: {application_id}",
            ) from exc
        path = _resolve_artifact_path(config.artifacts_dir, application_id, artifact_name)
        headers: dict[str, str] = {}
        if artifact_name in _INLINE_ARTIFACTS:
            headers["Content-Disposition"] = f'inline; filename="{artifact_name}"'
        return FileResponse(
            path=path,
            media_type=_ARTIFACT_MEDIA_TYPES[artifact_name],
            headers=headers,
        )

    @app.post("/api/applications/{application_id}/approval")
    async def post_approval(application_id: str, body: ApprovalRequestBody) -> dict[str, Any]:
        try:
            await queue.get_application(application_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "application_not_found",
                f"Application not found: {application_id}",
            ) from exc
        try:
            updated = await queue.record_approval(application_id, body.decision)
        except ValueError as exc:
            raise ApiError(400, "invalid_transition", str(exc)) from exc
        return _serialize_application_summary(updated)

    @app.post("/api/applications/{application_id}/retry")
    async def post_retry(application_id: str, body: RetryRequestBody) -> dict[str, Any]:
        try:
            existing = await queue.get_application(application_id)
        except KeyError as exc:
            raise ApiError(
                404,
                "application_not_found",
                f"Application not found: {application_id}",
            ) from exc
        if body.target_status not in REQUEUE_TARGET_STATUSES:
            raise ApiError(
                400,
                "invalid_target_status",
                f"Invalid target_status: {body.target_status.value}",
            )
        if existing.status not in REQUEUE_SOURCE_STATUSES:
            raise ApiError(
                400,
                "invalid_transition",
                f"Cannot requeue application {application_id} from status {existing.status.value}.",
            )
        if existing.status == ApplicationStatus.SUBMISSION and not body.confirm_submission_requeue:
            raise ApiError(
                409,
                "submission_requeue_confirmation_required",
                "Requeuing a SUBMISSION record requires confirm_submission_requeue=true (ADR 0005).",
            )
        updated = await queue.requeue_application(
            application_id,
            body.target_status,
            detail=body.detail or "Manual retry via Pipeline Cockpit",
        )
        return _serialize_application_summary(updated)

    @app.get("/api/runs/current")
    async def get_current_run() -> dict[str, Any]:
        active = run_manager.active_run
        last = run_manager.last_completed
        return {
            "active": active.to_dict() if active is not None else None,
            "last_completed": last.to_dict() if last is not None else None,
        }

    @app.post("/api/runs/discover", status_code=202)
    async def post_run_discover(body: DiscoverRunBody | None = None) -> dict[str, Any]:
        state = await run_manager.start_discover(body or DiscoverRunBody())
        return {"run_id": state.run_id, "kind": state.kind}

    @app.post("/api/runs/pipeline", status_code=202)
    async def post_run_pipeline(body: PipelineRunBody | None = None) -> dict[str, Any]:
        state = await run_manager.start_pipeline(body or PipelineRunBody())
        return {"run_id": state.run_id, "kind": state.kind}

    @app.post("/api/runs/submit", status_code=202)
    async def post_run_submit(body: SubmitRunBody | None = None) -> dict[str, Any]:
        state = await run_manager.start_submit(body or SubmitRunBody())
        return {"run_id": state.run_id, "kind": state.kind}

    @app.post("/api/runs/eval", status_code=202)
    async def post_run_eval(body: EvalRunBody | None = None) -> dict[str, Any]:
        state = await run_manager.start_eval(body or EvalRunBody())
        return {"run_id": state.run_id, "kind": state.kind}

    @app.post("/api/runs/current/handoff")
    async def post_handoff(body: HandoffResolveBody) -> dict[str, Any]:
        return run_manager.resolve_handoff(body)

    @app.get("/api/events")
    async def get_events(request: Request) -> StreamingResponse:
        return StreamingResponse(
            hub.stream_events(request),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )

    resolved_static = static_dir if static_dir is not None else UI_STATIC_DIR
    if resolved_static.is_dir() and (resolved_static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(resolved_static), html=True), name="ui_static")
    else:

        @app.get("/")
        async def root_status() -> dict[str, Any]:
            return {
                "service": "JobBot Pipeline Cockpit API",
                "api_docs": "/docs",
                "ui_bundled": False,
            }

    return app
