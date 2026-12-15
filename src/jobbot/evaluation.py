"""Isolated sandbox evaluation harness and golden metrics reporting (`jobbot eval`)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from jobbot.config import JobBotConfig
from jobbot.discovery import JobSource, SourceCompleteCallback, build_sources
from jobbot.embeddings import EmbeddingStore
from jobbot.models import ApplicationStatus, SubmissionMode
from jobbot.pdf import verify_single_page_pdf
from jobbot.pipeline import PipelineRunSummary, execute_pipeline_run
from jobbot.profile import MasterProfile, load_master_profile
from jobbot.providers import (
    EmbeddingProvider,
    LLMClient,
    build_embedding_provider,
    build_llm_client,
)
from jobbot.queue import DurableJobQueue
from jobbot.submission import (
    ATSSubmitterRegistry,
    BrowserContextProvider,
    HumanHandoffController,
    SubmissionRunSummary,
    build_default_submitter_registry,
    submit_applications,
)
from jobbot.tailoring import PdfSessionProvider


TModel = TypeVar("TModel", bound=BaseModel)


class _CountingEmbeddingProvider:
    """Boundary wrapper counting EmbeddingProvider calls without altering behavior."""

    def __init__(self, inner: EmbeddingProvider) -> None:
        self._inner = inner
        self.calls = 0

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    async def embed_text(self, text: str) -> tuple[float, ...]:
        self.calls += 1
        return await self._inner.embed_text(text)

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        self.calls += len(texts)
        return await self._inner.embed_batch(texts)


class _CountingLLMClient:
    """Boundary wrapper counting LLMClient.generate_json calls without altering behavior."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner
        self.calls = 0

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        self.calls += 1
        return await self._inner.generate_json(
            prompt,
            response_model,
            system_prompt=system_prompt,
        )


def _classify_hard_constraint_reason(reason: str) -> str:
    lowered = reason.strip().lower()
    if lowered.startswith("excluded company:"):
        return "excluded_company"
    if lowered.startswith("excluded title keyword"):
        return "excluded_title_keyword"
    if "does not match target_titles" in lowered:
        return "target_titles"
    if "not in allowed work_modes" in lowered:
        return "work_mode"
    if "not in allowed locations" in lowered:
        return "location"
    if "below minimum" in lowered and "salary" in lowered:
        return "min_base_salary"
    if "visa sponsorship" in lowered:
        return "requires_sponsorship"
    return "other"


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    """Structured golden evaluation metrics across one isolated sandbox run."""

    sandbox_db_path: Path
    artifacts_dir: Path
    browser_profile_dir: Path
    pipeline: PipelineRunSummary
    stage_latencies_ms: dict[str, float]
    matching_avg_ms: float | None
    tailoring_avg_ms: float | None
    matching_llm_calls: int
    tailoring_llm_calls: int
    llm_calls_total: int
    embedding_calls: int
    hard_constraints_evaluated: int
    hard_constraints_rejected: int
    hard_constraint_rejection_breakdown: dict[str, int]
    embedding_prefilter_evaluated: int
    embedding_prefilter_passed: int
    embedding_prefilter_pass_rate: float | None
    provenance_evaluated: int
    provenance_fallback_count: int
    provenance_retry_count: int
    provenance_fallback_rate: float | None
    pdf_verification_checked: int
    pdf_verification_passed: int
    pdf_verification_pass_rate: float | None
    submission_dry_run: SubmissionRunSummary | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize this EvaluationReport into a JSON-compatible dictionary."""
        discovery_payload: dict[str, Any] | None = None
        if self.pipeline.discovery is not None:
            discovery_payload = {
                "total_discovered": self.pipeline.discovery.total_discovered,
                "total_enqueued": self.pipeline.discovery.total_enqueued,
                "total_deduplicated": self.pipeline.discovery.total_deduplicated,
                "total_filtered_stale": self.pipeline.discovery.total_filtered_stale,
                "total_errors": self.pipeline.discovery.total_errors,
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
                    for item in self.pipeline.discovery.sources
                ],
            }

        submission_payload: dict[str, Any] | None = None
        if self.submission_dry_run is not None:
            submission_payload = {
                "mode": SubmissionMode.STOP_BEFORE_SUBMIT.value,
                "claimed": self.submission_dry_run.claimed,
                "submitted": self.submission_dry_run.submitted,
                "pre_submit_paused": self.submission_dry_run.pre_submit_paused,
                "skipped": self.submission_dry_run.skipped,
                "failed": self.submission_dry_run.failed,
                "unsupported_ats": self.submission_dry_run.unsupported_ats,
            }

        return {
            "sandbox": {
                "db_path": str(self.sandbox_db_path),
                "artifacts_dir": str(self.artifacts_dir),
                "browser_profile_dir": str(self.browser_profile_dir),
            },
            "pipeline": {
                "recovered_claims": self.pipeline.recovered_claims,
                "discovery": discovery_payload,
                "profile_sync": {
                    "model_id": self.pipeline.profile_sync.model_id,
                    "embedded_count": self.pipeline.profile_sync.embedded_count,
                    "skipped_count": self.pipeline.profile_sync.skipped_count,
                    "deleted_count": self.pipeline.profile_sync.deleted_count,
                },
                "matched": self.pipeline.matched,
                "passed_matching": self.pipeline.passed_matching,
                "skipped_matching": self.pipeline.skipped_matching,
                "tailored": self.pipeline.tailored,
                "auto_approved": self.pipeline.auto_approved,
                "failed": self.pipeline.failed,
                "awaiting_approval": self.pipeline.awaiting_approval,
            },
            "stage_latencies_ms": {
                key: round(val, 3) for key, val in self.stage_latencies_ms.items()
            },
            "stage_avg_latencies_ms": {
                "matching": (
                    round(self.matching_avg_ms, 3) if self.matching_avg_ms is not None else None
                ),
                "tailoring": (
                    round(self.tailoring_avg_ms, 3) if self.tailoring_avg_ms is not None else None
                ),
            },
            "llm_calls": {
                "matching": self.matching_llm_calls,
                "tailoring": self.tailoring_llm_calls,
                "total": self.llm_calls_total,
                "embeddings": self.embedding_calls,
            },
            "hard_constraints": {
                "evaluated": self.hard_constraints_evaluated,
                "rejected": self.hard_constraints_rejected,
                "breakdown": dict(self.hard_constraint_rejection_breakdown),
            },
            "embedding_prefilter": {
                "evaluated": self.embedding_prefilter_evaluated,
                "passed": self.embedding_prefilter_passed,
                "pass_rate": self.embedding_prefilter_pass_rate,
            },
            "provenance": {
                "evaluated": self.provenance_evaluated,
                "fallback_count": self.provenance_fallback_count,
                "retry_count": self.provenance_retry_count,
                "fallback_rate": self.provenance_fallback_rate,
            },
            "pdf_verification": {
                "checked": self.pdf_verification_checked,
                "passed": self.pdf_verification_passed,
                "pass_rate": self.pdf_verification_pass_rate,
            },
            "submission_dry_run": submission_payload,
        }


def _format_rate(numerator: int, denominator: int, rate: float | None) -> str:
    if rate is None:
        return f"N/A ({numerator}/{denominator})"
    return f"{rate * 100:.1f}% ({numerator}/{denominator})"


def format_evaluation_report(report: EvaluationReport) -> str:
    """Format an EvaluationReport for terminal display."""
    lines = [
        "Sandbox Evaluation Report",
        f"  DB: {report.sandbox_db_path}",
        f"  Artifacts: {report.artifacts_dir}",
        f"  Browser Profile: {report.browser_profile_dir}",
        (
            "Pipeline: "
            f"matched={report.pipeline.matched}, "
            f"passed={report.pipeline.passed_matching}, "
            f"tailored={report.pipeline.tailored}, "
            f"awaiting_approval={report.pipeline.awaiting_approval}, "
            f"failed={report.pipeline.failed}"
        ),
        "Stage Latencies (ms):",
    ]
    for stage_name in ("discovery", "profile_sync", "matching", "tailoring", "submission_dry_run", "total"):
        if stage_name in report.stage_latencies_ms:
            lines.append(f"  {stage_name}: {report.stage_latencies_ms[stage_name]:.1f} ms")
    if report.matching_avg_ms is not None:
        lines.append(f"  matching_avg_per_app: {report.matching_avg_ms:.1f} ms")
    if report.tailoring_avg_ms is not None:
        lines.append(f"  tailoring_avg_per_app: {report.tailoring_avg_ms:.1f} ms")

    lines.append(
        "LLM Calls: "
        f"total={report.llm_calls_total} "
        f"(matching={report.matching_llm_calls}, tailoring={report.tailoring_llm_calls}), "
        f"embeddings={report.embedding_calls}"
    )
    lines.append(
        "Hard Constraints: "
        f"rejected={report.hard_constraints_rejected}/{report.hard_constraints_evaluated}"
    )
    if report.hard_constraint_rejection_breakdown:
        parts = [
            f"{rule}={count}"
            for rule, count in sorted(report.hard_constraint_rejection_breakdown.items())
        ]
        lines.append(f"  Breakdown: {', '.join(parts)}")
    else:
        lines.append("  Breakdown: (none)")

    lines.append(
        "Embedding Pre-filter: pass_rate="
        + _format_rate(
            report.embedding_prefilter_passed,
            report.embedding_prefilter_evaluated,
            report.embedding_prefilter_pass_rate,
        )
    )
    lines.append(
        "Provenance Checker: fallback_rate="
        + _format_rate(
            report.provenance_fallback_count,
            report.provenance_evaluated,
            report.provenance_fallback_rate,
        )
        + f", retries={report.provenance_retry_count}"
    )
    lines.append(
        "1-Page PDF Verification: pass_rate="
        + _format_rate(
            report.pdf_verification_passed,
            report.pdf_verification_checked,
            report.pdf_verification_pass_rate,
        )
    )
    if report.submission_dry_run is not None:
        dry = report.submission_dry_run
        lines.append(
            "Submission Dry-Run (--stop-before-submit): "
            f"claimed={dry.claimed}, "
            f"pre_submit_paused={dry.pre_submit_paused}, "
            f"skipped={dry.skipped}, "
            f"failed={dry.failed}, "
            f"unsupported_ats={dry.unsupported_ats}"
        )
    return "\n".join(lines)


async def run_evaluation(
    queue: DurableJobQueue,
    *,
    profile: MasterProfile,
    config: JobBotConfig,
    embedding_store: EmbeddingStore,
    embedding_provider: EmbeddingProvider,
    matching_llm_client: LLMClient,
    tailoring_llm_client: LLMClient,
    sources: Sequence[JobSource] = (),
    browser_session: PdfSessionProvider | None = None,
    per_source_limit: int | None = None,
    skip_discover: bool = False,
    limit: int | None = None,
    max_concurrency: int = 5,
    dry_run_submit: bool = False,
    submit_registry: ATSSubmitterRegistry | None = None,
    browser_context_provider: BrowserContextProvider | None = None,
    headless_submit: bool = False,
    handoff_controller: HumanHandoffController | None = None,
    clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> EvaluationReport:
    """Execute bounded discovery, sync, matching, and tailoring while collecting golden metrics."""
    if limit is not None and limit <= 0:
        raise ValueError(f"limit must be greater than 0, got {limit}")
    if per_source_limit is not None and per_source_limit <= 0:
        raise ValueError(f"per_source_limit must be greater than 0, got {per_source_limit}")

    timer = monotonic_clock or time.perf_counter
    total_start = timer()

    counting_embedder = _CountingEmbeddingProvider(embedding_provider)
    counting_matching_llm = _CountingLLMClient(matching_llm_client)
    counting_tailoring_llm = _CountingLLMClient(tailoring_llm_client)

    stats = await execute_pipeline_run(
        queue,
        profile=profile,
        config=config,
        embedding_store=embedding_store,
        embedding_provider=counting_embedder,
        matching_llm_client=counting_matching_llm,
        tailoring_llm_client=counting_tailoring_llm,
        sources=sources,
        browser_session=browser_session,
        per_source_limit=per_source_limit,
        skip_discover=skip_discover,
        limit=limit,
        max_concurrency=max_concurrency,
        clock=clock,
        monotonic_clock=timer,
        on_source_complete=on_source_complete,
    )
    pipeline_summary = stats.summary

    hard_evaluated = 0
    hard_rejected = 0
    breakdown: dict[str, int] = {}
    emb_evaluated = 0
    emb_passed = 0

    for app_id in stats.matched_ids:
        app = await queue.get_application(app_id)
        assessment = app.get_match_assessment()
        if assessment is None:
            continue
        hard_evaluated += 1
        if assessment.skipped_reason == "hard_constraints" or assessment.hard_constraint_rejections:
            hard_rejected += 1
            for reason in assessment.hard_constraint_rejections:
                category = _classify_hard_constraint_reason(reason)
                breakdown[category] = breakdown.get(category, 0) + 1
        else:
            emb_evaluated += 1
            if assessment.skipped_reason != "low_embedding_similarity":
                emb_passed += 1

    provenance_evaluated = 0
    provenance_fallback_count = 0
    provenance_retry_count = 0
    pdf_checked = 0
    pdf_passed = 0

    for app_id in stats.tailored_ids:
        app = await queue.get_application(app_id)
        pkg = app.get_tailored_package()
        if pkg is not None:
            provenance_evaluated += 1
            if pkg.provenance_report.used_fallback:
                provenance_fallback_count += 1
            provenance_retry_count += pkg.provenance_report.retries
            pdf_checked += 1
            if (
                app.status != ApplicationStatus.FAILED
                and verify_single_page_pdf(pkg.resume_pdf_path)
                and verify_single_page_pdf(pkg.cover_letter_pdf_path)
            ):
                pdf_passed += 1
        elif app_id in stats.pdf_failed_ids:
            pdf_checked += 1

    submission_dry_run: SubmissionRunSummary | None = None
    submission_dry_run_ms: float | None = None
    if dry_run_submit:
        submit_start = timer()
        submission_dry_run = await submit_applications(
            queue,
            profile=profile,
            artifacts_dir=config.artifacts_dir,
            browser_profile_dir=config.browser_profile_dir,
            registry=submit_registry or build_default_submitter_registry(),
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            headless=headless_submit,
            limit=limit,
            handoff_controller=handoff_controller,
            browser_context_provider=browser_context_provider,
        )
        submission_dry_run_ms = (timer() - submit_start) * 1000.0

    total_ms = (timer() - total_start) * 1000.0
    stage_latencies = {
        "discovery": stats.discovery_ms,
        "profile_sync": stats.profile_sync_ms,
        "matching": stats.matching_total_ms,
        "tailoring": stats.tailoring_total_ms,
        "total": total_ms,
    }
    if submission_dry_run_ms is not None:
        stage_latencies["submission_dry_run"] = submission_dry_run_ms

    return EvaluationReport(
        sandbox_db_path=config.db_path,
        artifacts_dir=config.artifacts_dir,
        browser_profile_dir=config.browser_profile_dir,
        pipeline=pipeline_summary,
        stage_latencies_ms=stage_latencies,
        matching_avg_ms=(
            (stats.matching_total_ms / pipeline_summary.matched)
            if pipeline_summary.matched > 0
            else None
        ),
        tailoring_avg_ms=(
            (stats.tailoring_total_ms / pipeline_summary.tailored)
            if pipeline_summary.tailored > 0
            else None
        ),
        matching_llm_calls=counting_matching_llm.calls,
        tailoring_llm_calls=counting_tailoring_llm.calls,
        llm_calls_total=counting_matching_llm.calls + counting_tailoring_llm.calls,
        embedding_calls=counting_embedder.calls,
        hard_constraints_evaluated=hard_evaluated,
        hard_constraints_rejected=hard_rejected,
        hard_constraint_rejection_breakdown=breakdown,
        embedding_prefilter_evaluated=emb_evaluated,
        embedding_prefilter_passed=emb_passed,
        embedding_prefilter_pass_rate=(
            (emb_passed / emb_evaluated) if emb_evaluated > 0 else None
        ),
        provenance_evaluated=provenance_evaluated,
        provenance_fallback_count=provenance_fallback_count,
        provenance_retry_count=provenance_retry_count,
        provenance_fallback_rate=(
            (provenance_fallback_count / provenance_evaluated)
            if provenance_evaluated > 0
            else None
        ),
        pdf_verification_checked=pdf_checked,
        pdf_verification_passed=pdf_passed,
        pdf_verification_pass_rate=(
            (pdf_passed / pdf_checked) if pdf_checked > 0 else None
        ),
        submission_dry_run=submission_dry_run,
    )


def default_eval_sandbox_dir(workspace_dir: Path) -> Path:
    """Return the default isolated sandbox directory inside a workspace."""
    return (workspace_dir / ".jobbot" / "sandbox").resolve()


def default_eval_report_path(config: JobBotConfig) -> Path:
    """Return the default eval_report.json path inside the active sandbox directory."""
    if config.db_path.name == "jobbot.sqlite3":
        return config.db_path.parent / "eval_report.json"
    return config.db_path.parent / f"{config.db_path.stem}-eval_report.json"


async def evaluate_from_config(
    config: JobBotConfig,
    *,
    per_source_limit: int | None = None,
    skip_discover: bool = False,
    limit: int | None = None,
    max_concurrency: int = 5,
    dry_run_submit: bool = False,
    headless_submit: bool = False,
    report_json_path: Path | None = None,
    http_client: httpx.AsyncClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    matching_llm_client: LLMClient | None = None,
    tailoring_llm_client: LLMClient | None = None,
    browser_session: PdfSessionProvider | None = None,
    submit_registry: ATSSubmitterRegistry | None = None,
    browser_context_provider: BrowserContextProvider | None = None,
    handoff_controller: HumanHandoffController | None = None,
    clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> EvaluationReport:
    """Load Master Profile, providers, and isolated queue/store from config and evaluate."""
    profile = load_master_profile(config.profile_path)

    async with AsyncExitStack() as stack:
        active_client = (
            http_client
            if http_client is not None
            else await stack.enter_async_context(httpx.AsyncClient(follow_redirects=True))
        )
        queue = DurableJobQueue(config.db_path)
        await queue.open(recover_stale=False)
        stack.push_async_callback(queue.close)

        embedding_store = await stack.enter_async_context(EmbeddingStore(config.db_path))

        active_embedder = (
            embedding_provider
            if embedding_provider is not None
            else build_embedding_provider(config.providers.embedding, active_client)
        )
        active_matching_llm = (
            matching_llm_client
            if matching_llm_client is not None
            else build_llm_client(config.providers.matching, active_client)
        )
        active_tailoring_llm = (
            tailoring_llm_client
            if tailoring_llm_client is not None
            else build_llm_client(config.providers.tailoring, active_client)
        )
        sources: Sequence[JobSource] = (
            () if skip_discover else build_sources(config.sources, active_client)
        )

        report = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=embedding_store,
            embedding_provider=active_embedder,
            matching_llm_client=active_matching_llm,
            tailoring_llm_client=active_tailoring_llm,
            sources=sources,
            browser_session=browser_session,
            per_source_limit=per_source_limit,
            skip_discover=skip_discover,
            limit=limit,
            max_concurrency=max_concurrency,
            dry_run_submit=dry_run_submit,
            submit_registry=submit_registry,
            browser_context_provider=browser_context_provider,
            headless_submit=headless_submit,
            handoff_controller=handoff_controller,
            clock=clock,
            monotonic_clock=monotonic_clock,
            on_source_complete=on_source_complete,
        )

    if report_json_path is not None:
        report_json_path.parent.mkdir(parents=True, exist_ok=True)
        report_json_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")

    return report
