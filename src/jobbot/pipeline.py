"""Unified pipeline orchestration (`jobbot run`) combining recovery, discovery, sync, matching, and tailoring."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import sys
import time

import httpx

from jobbot.browser import open_headless_chromium
from jobbot.config import JobBotConfig
from jobbot.discovery import (
    DiscoveryReport,
    DiscoveryRunner,
    JobSource,
    SourceCompleteCallback,
    build_sources,
    format_discovery_report,
)
from jobbot.embeddings import EmbeddingStore, ProfileSyncResult, sync_profile_embeddings
from jobbot.matching import build_matching_handler
from jobbot.models import Application, ApplicationStatus, Stage
from jobbot.pdf import PdfPageSession, SinglePageFitError
from jobbot.profile import MasterProfile, load_master_profile
from jobbot.providers import (
    EmbeddingProvider,
    LLMClient,
    build_embedding_provider,
    build_llm_client,
)
from jobbot.queue import DurableJobQueue
from jobbot.runtime import PipelineRuntime, StageResult
from jobbot.tailoring import PdfSessionProvider, build_tailoring_handler

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PipelineRunSummary:
    """Concise summary returned by a unified `jobbot run` execution."""

    recovered_claims: int
    discovery: DiscoveryReport | None
    profile_sync: ProfileSyncResult
    matched: int
    passed_matching: int
    skipped_matching: int
    tailored: int
    auto_approved: int
    failed: int
    awaiting_approval: int


class LazyPdfSessionProvider:
    """Open headless Chromium lazily on first PDF page request and reuse across the run."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._stack = AsyncExitStack()
        self._session: PdfSessionProvider | None = None

    async def _ensure_session(self) -> PdfSessionProvider:
        async with self._lock:
            if self._session is None:
                self._session = await self._stack.enter_async_context(open_headless_chromium())
            return self._session

    @asynccontextmanager
    async def pdf_page_session(self) -> AsyncIterator[PdfPageSession]:
        session = await self._ensure_session()
        async with session.pdf_page_session() as page_session:
            yield page_session

    async def aclose(self) -> None:
        async with self._lock:
            self._session = None
            await self._stack.aclose()


_LazyPdfSessionProvider = LazyPdfSessionProvider


@dataclass(frozen=True, slots=True)
class PipelineExecutionStats:
    """Internal timing and ID breakdown returned by execute_pipeline_run."""

    summary: PipelineRunSummary
    discovery_ms: float
    profile_sync_ms: float
    matching_total_ms: float
    tailoring_total_ms: float
    matched_ids: tuple[str, ...]
    tailored_ids: tuple[str, ...]
    pdf_failed_ids: frozenset[str]


async def execute_pipeline_run(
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
    clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> PipelineExecutionStats:
    """Shared pipeline execution helper powering both `run_pipeline` and `run_evaluation`."""
    if limit is not None and limit <= 0:
        raise ValueError(f"limit must be greater than 0, got {limit}")
    if per_source_limit is not None and per_source_limit <= 0:
        raise ValueError(f"per_source_limit must be greater than 0, got {per_source_limit}")

    timer = monotonic_clock or time.perf_counter
    recovered = await queue.recover_stale_claims()

    discovery_report: DiscoveryReport | None = None
    discovery_ms = 0.0
    if not skip_discover:
        t0 = timer()
        runner = DiscoveryRunner(
            queue,
            sources,
            max_age_days=config.max_age_days,
            max_concurrency=max_concurrency,
            per_source_limit=per_source_limit,
            clock=clock,
            on_source_complete=on_source_complete,
        )
        discovery_report = await runner.run()
        discovery_ms = (timer() - t0) * 1000.0

    sync_start = timer()
    profile_sync = await sync_profile_embeddings(profile, embedding_provider, embedding_store)
    profile_sync_ms = (timer() - sync_start) * 1000.0

    matched_ids: list[str] = []
    tailored_ids: list[str] = []
    pdf_failed_ids: set[str] = set()
    matched = 0
    passed_matching = 0
    skipped_matching = 0
    tailored = 0
    auto_approved = 0
    failed = 0
    matching_total_ms = 0.0
    tailoring_total_ms = 0.0

    lazy_browser: _LazyPdfSessionProvider | None = None
    active_browser_session: PdfSessionProvider
    if browser_session is not None:
        active_browser_session = browser_session
    else:
        lazy_browser = _LazyPdfSessionProvider()
        active_browser_session = lazy_browser

    raw_matching = build_matching_handler(
        profile=profile,
        config=config.matching,
        embedding_provider=embedding_provider,
        embedding_store=embedding_store,
        llm_client=matching_llm_client,
    )
    raw_tailoring = build_tailoring_handler(
        profile=profile,
        artifacts_dir=config.artifacts_dir,
        llm_client=tailoring_llm_client,
        auto_approve=config.auto_approve,
        browser_session=active_browser_session,
    )

    async def _tracked_matching(application: Application) -> StageResult:
        nonlocal matched, passed_matching, skipped_matching, failed, matching_total_ms
        matched += 1
        matched_ids.append(application.application_id)
        t0 = timer()
        try:
            result = await raw_matching(application)
        except Exception:
            failed += 1
            raise
        finally:
            matching_total_ms += (timer() - t0) * 1000.0

        if result.next_status == ApplicationStatus.PENDING_TAILORING:
            passed_matching += 1
        elif result.next_status == ApplicationStatus.SKIPPED:
            skipped_matching += 1
        return result

    async def _tracked_tailoring(application: Application) -> StageResult:
        nonlocal tailored, auto_approved, failed, tailoring_total_ms
        tailored += 1
        tailored_ids.append(application.application_id)
        t0 = timer()
        try:
            result = await raw_tailoring(application)
        except SinglePageFitError:
            failed += 1
            pdf_failed_ids.add(application.application_id)
            raise
        except Exception:
            failed += 1
            raise
        finally:
            tailoring_total_ms += (timer() - t0) * 1000.0

        if result.next_status == ApplicationStatus.PENDING_SUBMISSION:
            auto_approved += 1
        return result

    max_claims = (
        {Stage.MATCHING: limit, Stage.TAILORING: limit}
        if limit is not None
        else None
    )

    try:
        runtime = PipelineRuntime(
            queue=queue,
            handlers={
                Stage.MATCHING: _tracked_matching,
                Stage.TAILORING: _tracked_tailoring,
            },
            max_claims=max_claims,
        )
        await runtime.run_until_idle()
    finally:
        active_exc = sys.exc_info()[1]
        if lazy_browser is not None:
            try:
                await lazy_browser.aclose()
            except Exception:
                logger.warning("Failed to close lazy Chromium PDF session", exc_info=True)
                if active_exc is None:
                    raise

    status_counts = await queue.count_by_status()
    awaiting_approval = status_counts[ApplicationStatus.AWAITING_APPROVAL]
    summary = PipelineRunSummary(
        recovered_claims=len(recovered),
        discovery=discovery_report,
        profile_sync=profile_sync,
        matched=matched,
        passed_matching=passed_matching,
        skipped_matching=skipped_matching,
        tailored=tailored,
        auto_approved=auto_approved,
        failed=failed,
        awaiting_approval=awaiting_approval,
    )
    return PipelineExecutionStats(
        summary=summary,
        discovery_ms=discovery_ms,
        profile_sync_ms=profile_sync_ms,
        matching_total_ms=matching_total_ms,
        tailoring_total_ms=tailoring_total_ms,
        matched_ids=tuple(matched_ids),
        tailored_ids=tuple(tailored_ids),
        pdf_failed_ids=frozenset(pdf_failed_ids),
    )


async def run_pipeline(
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
    skip_discover: bool = False,
    limit: int | None = None,
    max_concurrency: int = 5,
    clock: Callable[[], datetime] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> PipelineRunSummary:
    """Execute startup recovery, discovery, profile sync, Stage.MATCHING, and Stage.TAILORING."""
    stats = await execute_pipeline_run(
        queue,
        profile=profile,
        config=config,
        embedding_store=embedding_store,
        embedding_provider=embedding_provider,
        matching_llm_client=matching_llm_client,
        tailoring_llm_client=tailoring_llm_client,
        sources=sources,
        browser_session=browser_session,
        skip_discover=skip_discover,
        limit=limit,
        max_concurrency=max_concurrency,
        clock=clock,
        on_source_complete=on_source_complete,
    )
    return stats.summary


def format_pipeline_summary(summary: PipelineRunSummary) -> str:
    """Format a concise human-readable summary of a `jobbot run` execution."""
    lines = [f"Recovery: recovered_claims={summary.recovered_claims}"]
    if summary.discovery is None:
        lines.append("Discovery: skipped (--skip-discover)")
    else:
        lines.append("Discovery:")
        lines.append(format_discovery_report(summary.discovery))

    lines.append(
        "Profile Embeddings: "
        f"model={summary.profile_sync.model_id}, "
        f"embedded={summary.profile_sync.embedded_count}, "
        f"reused={summary.profile_sync.skipped_count}, "
        f"deleted={summary.profile_sync.deleted_count}"
    )
    lines.append(
        "Pipeline: "
        f"matched={summary.matched}, "
        f"passed={summary.passed_matching}, "
        f"skipped={summary.skipped_matching}, "
        f"tailored={summary.tailored}, "
        f"auto_approved={summary.auto_approved}, "
        f"failed={summary.failed}"
    )
    lines.append(f"Awaiting jobbot review: {summary.awaiting_approval}")
    return "\n".join(lines)


async def run_pipeline_from_config(
    config: JobBotConfig,
    *,
    skip_discover: bool = False,
    limit: int | None = None,
    max_concurrency: int = 5,
    http_client: httpx.AsyncClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    matching_llm_client: LLMClient | None = None,
    tailoring_llm_client: LLMClient | None = None,
    browser_session: PdfSessionProvider | None = None,
    clock: Callable[[], datetime] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> PipelineRunSummary:
    """Load Master Profile, providers, and queue from config and run the unified pipeline."""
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

        return await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=embedding_store,
            embedding_provider=active_embedder,
            matching_llm_client=active_matching_llm,
            tailoring_llm_client=active_tailoring_llm,
            sources=sources,
            browser_session=browser_session,
            skip_discover=skip_discover,
            limit=limit,
            max_concurrency=max_concurrency,
            clock=clock,
            on_source_complete=on_source_complete,
        )
