"""Stage.SUBMISSION runtime, ATSSubmitter protocol, human handoff, and safety modes."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import logging
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from jobbot.browser import ChromiumNotInstalledError, open_persistent_browser_context
from jobbot.config import JobBotConfig
from jobbot.models import (
    Application,
    ApplicationStatus,
    ApprovalDecision,
    Stage,
    SubmissionMode,
    SubmissionOutcome,
    TailoredPackage,
)
from jobbot.profile import MasterProfile, load_master_profile
from jobbot.queue import DurableJobQueue


BrowserContextProvider = Callable[..., AbstractAsyncContextManager[Any]]
_HANDOFF_PROMPT = "Complete manually in browser, then choose ([s]ubmitted / s[k]ip / [f]ail): "
logger = logging.getLogger(__name__)


def _default_input(message: str) -> str:
    return input(message)


class ATSSubmissionStatus(StrEnum):
    """Execution status returned by an ATSSubmitter adapter."""

    SUBMITTED = "submitted"
    PRE_SUBMIT_PAUSED = "pre_submit_paused"
    HANDOFF_REQUIRED = "handoff_required"
    SKIPPED = "skipped"
    FAILED = "failed"


class HandoffDecision(StrEnum):
    """Operator decision after manual browser intervention during human handoff."""

    SUBMITTED = "submitted"
    SKIP = "skip"
    FAIL = "fail"


class HandoffCallback(Protocol):
    """Async callback passed on SubmissionRequest for mid-flow human handoff."""

    async def __call__(
        self,
        *,
        reason: str,
        missing_fields: Sequence[str] = (),
        current_url: str | None = None,
    ) -> HandoffDecision: ...


class HandoffHandler(Protocol):
    """Async handoff bridge passed to submit_applications for UI/non-CLI intervention."""

    async def __call__(
        self,
        application: Application,
        *,
        reason: str,
        missing_fields: Sequence[str] = (),
        current_url: str | None = None,
        mode: SubmissionMode = SubmissionMode.LIVE,
    ) -> HandoffDecision: ...


class HumanHandoffController:
    """Shared terminal prompt controller for pausing on CAPTCHAs or unmapped fields."""

    def __init__(
        self,
        *,
        prompt: Callable[[str], str] = _default_input,
        output: Callable[[str], None] = print,
    ) -> None:
        self._prompt = prompt
        self._output = output

    def request_intervention(
        self,
        application: Application,
        *,
        reason: str,
        missing_fields: Sequence[str] = (),
        current_url: str | None = None,
        mode: SubmissionMode = SubmissionMode.LIVE,
    ) -> HandoffDecision:
        """Pause and ask the operator whether manual completion was submitted, skipped, or failed."""
        listing = application.listing
        url_display = current_url or listing.apply_url
        self._output(
            f"Human handoff required for {listing.title} — {listing.company} "
            f"(id: {application.application_id})"
        )
        self._output(f"  URL: {url_display}")
        self._output(f"  Reason: {reason}")
        if missing_fields:
            self._output(f"  Missing/unmapped required fields: {', '.join(missing_fields)}")
        if mode == SubmissionMode.STOP_BEFORE_SUBMIT:
            self._output(
                "  Safety mode: --stop-before-submit is active; "
                "application will NOT be marked SUBMITTED."
            )

        while True:
            try:
                choice = self._prompt(_HANDOFF_PROMPT).strip().lower()
            except EOFError:
                self._output("Handoff input ended (EOF); marking application FAILED.")
                return HandoffDecision.FAIL

            if choice in {"s", "submitted"}:
                return HandoffDecision.SUBMITTED
            if choice in {"k", "skip", "kip"}:
                return HandoffDecision.SKIP
            if choice in {"f", "fail"}:
                return HandoffDecision.FAIL

            self._output("Invalid choice. Enter s, k, or f.")


@dataclass(frozen=True, slots=True)
class ATSSubmissionResult:
    """Structured result returned by an ATSSubmitter adapter."""

    status: ATSSubmissionStatus
    final_url: str
    confirmation_text: str | None = None
    submitted_at: datetime | None = None
    confirmation_screenshot_path: Path | None = None
    pre_submit_screenshot_path: Path | None = None
    handoff_reason: str | None = None
    missing_fields: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SubmissionRequest:
    """Inputs passed to an ATSSubmitter adapter for a single Application."""

    application: Application
    profile: MasterProfile
    tailored_package: TailoredPackage
    mode: SubmissionMode
    page: Any
    artifacts_dir: Path
    pre_submit_screenshot_path: Path
    confirmation_screenshot_path: Path
    handoff: HandoffCallback | None = None


@runtime_checkable
class ATSSubmitter(Protocol):
    """Protocol implemented by portal-specific ATS submission adapters."""

    adapter_name: str

    def matches_url(self, apply_url: str) -> bool:
        """Return True if this adapter handles the given application URL."""
        ...

    async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
        """Execute form filling and submission (or pre-submit pause) on the ATS portal."""
        ...


class ATSSubmitterRegistry:
    """Ordered URL-based registry mapping apply URLs to ATSSubmitter adapters."""

    def __init__(self, submitters: tuple[ATSSubmitter, ...] = ()) -> None:
        self._submitters: list[ATSSubmitter] = []
        for submitter in submitters:
            self.register(submitter)

    @property
    def adapters(self) -> tuple[ATSSubmitter, ...]:
        """Return all registered ATSSubmitter adapters in registration order."""
        return tuple(self._submitters)

    def register(self, submitter: ATSSubmitter) -> None:
        """Register an ATSSubmitter adapter, replacing any prior entry with the same name."""
        if not isinstance(submitter, ATSSubmitter):
            raise TypeError(f"Expected ATSSubmitter instance, got {type(submitter).__name__}")
        self._submitters = [
            existing
            for existing in self._submitters
            if existing.adapter_name != submitter.adapter_name
        ]
        self._submitters.append(submitter)

    def resolve(self, apply_url: str) -> ATSSubmitter | None:
        """Return the first registered adapter matching apply_url, or None if unsupported."""
        for submitter in self._submitters:
            if submitter.matches_url(apply_url):
                return submitter
        return None


@dataclass(frozen=True, slots=True)
class SubmissionRunSummary:
    """Summary counts produced by a Stage.SUBMISSION run."""

    claimed: int = 0
    submitted: int = 0
    pre_submit_paused: int = 0
    skipped: int = 0
    failed: int = 0
    unsupported_ats: int = 0


def build_default_submitter_registry() -> ATSSubmitterRegistry:
    """Create the default ATSSubmitterRegistry for configured ATS adapters."""
    from jobbot.ashby_submitter import AshbySubmitter
    from jobbot.greenhouse_submitter import GreenhouseSubmitter
    from jobbot.lever_submitter import LeverSubmitter

    return ATSSubmitterRegistry((GreenhouseSubmitter(), LeverSubmitter(), AshbySubmitter()))


def _validate_tailored_package(application: Application) -> TailoredPackage:
    package = application.get_tailored_package()
    if package is None:
        raise ValueError(
            f"Application {application.application_id} has no tailored_package payload"
        )
    missing = [
        str(path)
        for path in (package.resume_pdf_path, package.cover_letter_pdf_path)
        if not path.is_file()
    ]
    if missing:
        raise FileNotFoundError(
            f"Missing tailored PDF artifact(s) for {application.application_id}: "
            f"{', '.join(missing)}"
        )
    return package


async def _ensure_screenshot(page: Any, target_path: Path) -> Path:
    if target_path.is_file():
        return target_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=target_path, full_page=True)
    return target_path


async def _complete_stop_before_submit(
    queue: DurableJobQueue,
    application: Application,
    adapter: ATSSubmitter,
    page: Any,
    result: ATSSubmissionResult,
    default_pre_submit_path: Path,
    output: Callable[[str], None],
) -> None:
    captured_pre_submit = await _ensure_screenshot(
        page,
        result.pre_submit_screenshot_path or default_pre_submit_path,
    )
    final_url = result.final_url or getattr(page, "url", application.listing.apply_url)
    outcome = SubmissionOutcome(
        ats_adapter=adapter.adapter_name,
        mode=SubmissionMode.STOP_BEFORE_SUBMIT,
        final_url=final_url,
        confirmation_text=None,
        submitted_at=None,
        confirmation_screenshot_path=None,
        pre_submit_screenshot_path=captured_pre_submit,
    )
    await queue.complete_stage(
        application.application_id,
        stage=Stage.SUBMISSION,
        next_status=ApplicationStatus.PENDING_SUBMISSION,
        payload=outcome,
        detail="stop_before_submit",
    )
    output(
        f"Pre-submit pause ({adapter.adapter_name}) for {application.listing.title}: "
        f"url={final_url}, screenshot={captured_pre_submit}"
    )


async def _complete_live_submission(
    queue: DurableJobQueue,
    application: Application,
    adapter: ATSSubmitter,
    page: Any,
    result: ATSSubmissionResult,
    default_confirmation_path: Path,
    *,
    final_url: str | None = None,
    confirmation_text: str | None = None,
    detail: str = "submitted",
) -> None:
    captured_confirmation = await _ensure_screenshot(
        page,
        result.confirmation_screenshot_path or default_confirmation_path,
    )
    resolved_url = (
        final_url
        or result.final_url
        or getattr(page, "url", application.listing.apply_url)
    )
    prior_outcome = application.get_submission_outcome()
    pre_submit_screenshot_path = result.pre_submit_screenshot_path or (
        prior_outcome.pre_submit_screenshot_path if prior_outcome is not None else None
    )
    outcome = SubmissionOutcome(
        ats_adapter=adapter.adapter_name,
        mode=SubmissionMode.LIVE,
        final_url=resolved_url,
        confirmation_text=(
            confirmation_text if confirmation_text is not None else result.confirmation_text
        ),
        submitted_at=result.submitted_at or datetime.now(timezone.utc),
        confirmation_screenshot_path=captured_confirmation,
        pre_submit_screenshot_path=pre_submit_screenshot_path,
    )
    await queue.complete_stage(
        application.application_id,
        stage=Stage.SUBMISSION,
        next_status=ApplicationStatus.SUBMITTED,
        payload=outcome,
        detail=detail,
    )


async def submit_applications(
    queue: DurableJobQueue,
    *,
    profile: MasterProfile,
    artifacts_dir: Path | str,
    browser_profile_dir: Path | str,
    registry: ATSSubmitterRegistry | None = None,
    mode: SubmissionMode = SubmissionMode.LIVE,
    headless: bool = False,
    limit: int | None = None,
    worker_id: str = "submission-worker",
    handoff_controller: HumanHandoffController | None = None,
    handoff_handler: HandoffHandler | None = None,
    prompt: Callable[[str], str] = _default_input,
    output: Callable[[str], None] = print,
    browser_context_provider: BrowserContextProvider | None = None,
) -> SubmissionRunSummary:
    """Claim PENDING_SUBMISSION applications and run Stage.SUBMISSION."""
    active_registry = build_default_submitter_registry() if registry is None else registry
    provider = (
        open_persistent_browser_context
        if browser_context_provider is None
        else browser_context_provider
    )
    controller = (
        HumanHandoffController(prompt=prompt, output=output)
        if handoff_controller is None
        else handoff_controller
    )
    resolved_artifacts_dir = Path(artifacts_dir)

    async def _invoke_handoff(
        app: Application,
        *,
        reason: str,
        missing_fields: Sequence[str] = (),
        current_url: str | None = None,
    ) -> HandoffDecision:
        if handoff_handler is not None:
            return await handoff_handler(
                app,
                reason=reason,
                missing_fields=missing_fields,
                current_url=current_url,
                mode=mode,
            )
        if getattr(controller, "_prompt", None) in {_default_input, input}:
            return await asyncio.to_thread(
                controller.request_intervention,
                app,
                reason=reason,
                missing_fields=missing_fields,
                current_url=current_url,
                mode=mode,
            )
        return controller.request_intervention(
            app,
            reason=reason,
            missing_fields=missing_fields,
            current_url=current_url,
            mode=mode,
        )

    claimed_count = 0
    submitted_count = 0
    pre_submit_paused_count = 0
    skipped_count = 0
    failed_count = 0
    unsupported_count = 0
    processed_ids: set[str] = set()

    browser_context: Any | None = None
    async with AsyncExitStack() as exit_stack:
        while limit is None or claimed_count < limit:
            application = await queue.claim_next(
                Stage.SUBMISSION,
                worker_id=worker_id,
                exclude_application_ids=processed_ids,
            )
            if application is None:
                break
            claimed_count += 1
            processed_ids.add(application.application_id)

            apply_url = application.listing.apply_url
            adapter = active_registry.resolve(apply_url)
            if adapter is None:
                err_msg = f"unsupported_ats: no registered ATS adapter for {apply_url}"
                logger.error(
                    "Submission failed for application %s: %s",
                    application.application_id,
                    err_msg,
                    extra={
                        "application_id": application.application_id,
                        "stage": Stage.SUBMISSION.value,
                    },
                )
                await queue.fail_stage(
                    application.application_id,
                    stage=Stage.SUBMISSION,
                    error=err_msg,
                )
                failed_count += 1
                unsupported_count += 1
                continue

            try:
                package = _validate_tailored_package(application)
                if (
                    application.approval_decision != ApprovalDecision.APPROVE
                    and not package.auto_approved
                ):
                    raise ValueError(
                        f"Application {application.application_id} is not approved for submission"
                    )
            except Exception as exc:
                logger.exception(
                    "Submission pre-check failed for application %s: %s",
                    application.application_id,
                    exc,
                    extra={
                        "application_id": application.application_id,
                        "stage": Stage.SUBMISSION.value,
                    },
                )
                await queue.fail_stage(
                    application.application_id,
                    stage=Stage.SUBMISSION,
                    error=str(exc) or type(exc).__name__,
                )
                failed_count += 1
                continue

            if browser_context is None:
                try:
                    browser_context = await exit_stack.enter_async_context(
                        provider(browser_profile_dir, headless=headless)
                    )
                except ChromiumNotInstalledError as exc:
                    logger.error(
                        "Chromium missing during submission of application %s: %s",
                        application.application_id,
                        exc,
                        extra={
                            "application_id": application.application_id,
                            "stage": Stage.SUBMISSION.value,
                        },
                    )
                    await queue.fail_stage(
                        application.application_id,
                        stage=Stage.SUBMISSION,
                        error=str(exc),
                    )
                    raise
                except Exception as exc:
                    logger.exception(
                        "Failed to open browser context for application %s: %s",
                        application.application_id,
                        exc,
                        extra={
                            "application_id": application.application_id,
                            "stage": Stage.SUBMISSION.value,
                        },
                    )
                    await queue.fail_stage(
                        application.application_id,
                        stage=Stage.SUBMISSION,
                        error=str(exc) or type(exc).__name__,
                    )
                    failed_count += 1
                    break

            app_artifacts_dir = resolved_artifacts_dir / application.application_id
            pre_submit_path = app_artifacts_dir / "pre_submit.png"
            confirmation_path = app_artifacts_dir / "confirmation.png"

            page: Any | None = None
            try:
                page = await browser_context.new_page()
                async def _request_handoff(
                    *,
                    reason: str,
                    missing_fields: Sequence[str] = (),
                    current_url: str | None = None,
                    _app: Application = application,
                    _page: Any = page,
                ) -> HandoffDecision:
                    return await _invoke_handoff(
                        _app,
                        reason=reason,
                        missing_fields=missing_fields,
                        current_url=current_url or getattr(_page, "url", None),
                    )

                request = SubmissionRequest(
                    application=application,
                    profile=profile,
                    tailored_package=package,
                    mode=mode,
                    page=page,
                    artifacts_dir=app_artifacts_dir,
                    pre_submit_screenshot_path=pre_submit_path,
                    confirmation_screenshot_path=confirmation_path,
                    handoff=_request_handoff,
                )
                result = await adapter.submit(request)

                if result.status == ATSSubmissionStatus.HANDOFF_REQUIRED:
                    reason = result.handoff_reason or "manual_intervention_required"
                    decision = await _invoke_handoff(
                        application,
                        reason=reason,
                        missing_fields=result.missing_fields,
                        current_url=getattr(page, "url", None) or result.final_url,
                    )
                    if decision == HandoffDecision.SUBMITTED:
                        if mode == SubmissionMode.STOP_BEFORE_SUBMIT:
                            await _complete_stop_before_submit(
                                queue,
                                application,
                                adapter,
                                page,
                                result,
                                pre_submit_path,
                                output,
                            )
                            pre_submit_paused_count += 1
                        else:
                            await _complete_live_submission(
                                queue,
                                application,
                                adapter,
                                page,
                                result,
                                confirmation_path,
                                final_url=getattr(page, "url", None) or result.final_url,
                                confirmation_text=(
                                    result.confirmation_text or "Completed via human handoff"
                                ),
                                detail=f"handoff_submitted: {reason}",
                            )
                            submitted_count += 1
                    elif decision == HandoffDecision.SKIP:
                        await queue.complete_stage(
                            application.application_id,
                            stage=Stage.SUBMISSION,
                            next_status=ApplicationStatus.SKIPPED,
                            detail=f"handoff_skipped: {reason}",
                        )
                        skipped_count += 1
                    else:
                        logger.error(
                            "Submission handoff failed for application %s: %s",
                            application.application_id,
                            reason,
                            extra={
                                "application_id": application.application_id,
                                "stage": Stage.SUBMISSION.value,
                            },
                        )
                        await queue.fail_stage(
                            application.application_id,
                            stage=Stage.SUBMISSION,
                            error=f"handoff_failed: {reason}",
                        )
                        failed_count += 1
                elif mode == SubmissionMode.STOP_BEFORE_SUBMIT and result.status in (
                    ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
                    ATSSubmissionStatus.SUBMITTED,
                ):
                    await _complete_stop_before_submit(
                        queue,
                        application,
                        adapter,
                        page,
                        result,
                        pre_submit_path,
                        output,
                    )
                    pre_submit_paused_count += 1
                elif result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED:
                    await _complete_stop_before_submit(
                        queue,
                        application,
                        adapter,
                        page,
                        result,
                        pre_submit_path,
                        output,
                    )
                    pre_submit_paused_count += 1
                elif result.status == ATSSubmissionStatus.SUBMITTED:
                    await _complete_live_submission(
                        queue,
                        application,
                        adapter,
                        page,
                        result,
                        confirmation_path,
                    )
                    submitted_count += 1
                elif result.status == ATSSubmissionStatus.SKIPPED:
                    detail = result.handoff_reason or result.error or "skipped_by_submitter"
                    await queue.complete_stage(
                        application.application_id,
                        stage=Stage.SUBMISSION,
                        next_status=ApplicationStatus.SKIPPED,
                        detail=detail,
                    )
                    skipped_count += 1
                else:
                    err_msg = (
                        result.error
                        or result.handoff_reason
                        or f"Unexpected submission status: {result.status}"
                    )
                    logger.error(
                        "Submission %s failed for application %s: %s",
                        adapter.adapter_name,
                        application.application_id,
                        err_msg,
                        extra={
                            "application_id": application.application_id,
                            "stage": Stage.SUBMISSION.value,
                        },
                    )
                    await queue.fail_stage(
                        application.application_id,
                        stage=Stage.SUBMISSION,
                        error=err_msg,
                    )
                    failed_count += 1
            except Exception as exc:
                logger.exception(
                    "Submission raised %s for application %s: %s",
                    type(exc).__name__,
                    application.application_id,
                    exc,
                    extra={
                        "application_id": application.application_id,
                        "stage": Stage.SUBMISSION.value,
                    },
                )
                await queue.fail_stage(
                    application.application_id,
                    stage=Stage.SUBMISSION,
                    error=str(exc) or type(exc).__name__,
                )
                failed_count += 1
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        logger.warning(
                            "Failed to close submission page for application %s",
                            application.application_id,
                            exc_info=True,
                            extra={
                                "application_id": application.application_id,
                                "stage": Stage.SUBMISSION.value,
                            },
                        )

    return SubmissionRunSummary(
        claimed=claimed_count,
        submitted=submitted_count,
        pre_submit_paused=pre_submit_paused_count,
        skipped=skipped_count,
        failed=failed_count,
        unsupported_ats=unsupported_count,
    )


def format_submission_summary(summary: SubmissionRunSummary) -> str:
    """Format a concise Stage.SUBMISSION summary for terminal output."""
    if summary.claimed == 0:
        return "No PENDING_SUBMISSION applications found."
    return (
        f"Submission complete: claimed={summary.claimed}, "
        f"submitted={summary.submitted}, "
        f"pre_submit_paused={summary.pre_submit_paused}, "
        f"skipped={summary.skipped}, "
        f"failed={summary.failed}, "
        f"unsupported_ats={summary.unsupported_ats}"
    )


async def submit_from_config(
    config: JobBotConfig,
    *,
    mode: SubmissionMode = SubmissionMode.LIVE,
    headless: bool = False,
    limit: int | None = None,
    registry: ATSSubmitterRegistry | None = None,
    handoff_controller: HumanHandoffController | None = None,
    handoff_handler: HandoffHandler | None = None,
    prompt: Callable[[str], str] = _default_input,
    output: Callable[[str], None] = print,
    browser_context_provider: BrowserContextProvider | None = None,
) -> SubmissionRunSummary:
    """Load Master Profile and DurableJobQueue from config and run Stage.SUBMISSION."""
    profile = load_master_profile(config.profile_path)
    async with DurableJobQueue(config.db_path) as queue:
        return await submit_applications(
            queue,
            profile=profile,
            artifacts_dir=config.artifacts_dir,
            browser_profile_dir=config.browser_profile_dir,
            registry=registry,
            mode=mode,
            headless=headless,
            limit=limit,
            handoff_controller=handoff_controller,
            handoff_handler=handoff_handler,
            prompt=prompt,
            output=output,
            browser_context_provider=browser_context_provider,
        )
