"""Operational queue inspection and manual recovery helpers (`status`, `show`, `retry`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from jobbot.config import JobBotConfig
from jobbot.models import Application, ApplicationStatus
from jobbot.queue import (
    REQUEUE_SOURCE_STATUSES,
    REQUEUE_TARGET_STATUSES,
    DurableJobQueue,
)


@dataclass(frozen=True, slots=True)
class QueueStatusReport:
    """Per-status counts and optional filtered applications from DurableJobQueue."""

    counts: dict[ApplicationStatus, int]
    total: int
    filtered_status: ApplicationStatus | None
    applications: tuple[Application, ...]


async def inspect_queue_status(
    queue: DurableJobQueue,
    *,
    status: ApplicationStatus | None = None,
    limit: int | None = None,
) -> QueueStatusReport:
    """Count applications per ApplicationStatus and optionally list filtered records."""
    counts = await queue.count_by_status()

    filtered_apps: tuple[Application, ...] = ()
    if status is not None:
        filtered_apps = tuple(await queue.list_applications(status, limit=limit))

    return QueueStatusReport(
        counts=counts,
        total=sum(counts.values()),
        filtered_status=status,
        applications=filtered_apps,
    )


def format_queue_status(report: QueueStatusReport) -> str:
    """Format a QueueStatusReport for terminal output."""
    lines = [f"Queue status (total: {report.total})"]
    for status in ApplicationStatus:
        lines.append(f"  {status.value}: {report.counts.get(status, 0)}")

    if report.filtered_status is not None:
        lines.append("")
        lines.append(
            f"Applications with status {report.filtered_status.value} "
            f"({len(report.applications)}):"
        )
        if not report.applications:
            lines.append("  (none)")
        else:
            for app in report.applications:
                details = [
                    f"{app.application_id}",
                    f"{app.listing.title} — {app.listing.company}",
                    f"source={app.listing.source}",
                ]
                if app.claimed_by:
                    details.append(f"claimed_by={app.claimed_by}")
                if app.error:
                    details.append(f"error={app.error}")
                lines.append("  - " + " | ".join(details))
    return "\n".join(lines)


async def status_from_config(
    config: JobBotConfig,
    *,
    status: ApplicationStatus | None = None,
    limit: int | None = None,
) -> QueueStatusReport:
    """Open DurableJobQueue without mutating stale claims and inspect queue status."""
    queue = DurableJobQueue(config.db_path)
    await queue.open(recover_stale=False)
    try:
        return await inspect_queue_status(queue, status=status, limit=limit)
    finally:
        await queue.close()


def _format_salary(
    salary_min: int | None,
    salary_max: int | None,
    currency: str | None,
) -> str:
    if salary_min is None and salary_max is None:
        return "n/a"
    curr = f" {currency}" if currency else ""
    if salary_min is not None and salary_max is not None:
        return f"{salary_min}-{salary_max}{curr}"
    val = salary_min if salary_min is not None else salary_max
    return f"{val}{curr}"


def format_application_details(application: Application) -> str:
    """Render full Job Listing, stage payloads, error, and AuditEvent timeline for an Application."""
    listing = application.listing
    lines = [
        f"Application: {application.application_id}",
        f"Status: {application.status.value}",
        f"Claimed by: {application.claimed_by or 'none'}",
        f"Approval decision: {application.approval_decision.value if application.approval_decision else 'none'}",
        f"Error: {application.error or 'none'}",
        "",
        "Job Listing:",
        f"  Title: {listing.title}",
        f"  Company: {listing.company}",
        f"  Source: {listing.source} (job_id={listing.job_id})",
        f"  Apply URL: {listing.apply_url}",
        f"  Posted at: {listing.posted_at.isoformat()}",
        f"  Location: {listing.location or 'n/a'}",
        f"  Work mode: {listing.work_mode or 'n/a'}",
        f"  Salary: {_format_salary(listing.salary_min, listing.salary_max, listing.currency)}",
        f"  Canonical key: {listing.canonical_key or 'n/a'}",
        "",
        "Match Assessment:",
    ]

    if application.match_assessment is None:
        lines.append("  none")
    else:
        try:
            assessment = application.get_match_assessment()
        except ValueError:
            lines.append(f"  raw: {application.match_assessment}")
        else:
            assert assessment is not None
            fit = f"{assessment.fit_score:.2f}" if assessment.fit_score is not None else "n/a"
            sim = (
                f"{assessment.embedding_similarity:.2f}"
                if assessment.embedding_similarity is not None
                else "n/a"
            )
            lines.extend(
                [
                    f"  fit_score: {fit} | embedding_similarity: {sim}",
                    f"  top_bullet_ids: {', '.join(assessment.top_bullet_ids) or 'none'}",
                    f"  highlights: {', '.join(assessment.matching_highlights) or 'none'}",
                    f"  missing_must_haves: {', '.join(assessment.missing_must_haves) or 'none'}",
                    f"  hard_constraint_rejections: {', '.join(assessment.hard_constraint_rejections) or 'none'}",
                    f"  skipped_reason: {assessment.skipped_reason or 'none'}",
                ]
            )

    lines.extend(["", "Tailored Package:"])
    if application.tailored_package is None:
        lines.append("  none")
    else:
        try:
            package = application.get_tailored_package()
        except ValueError:
            lines.append(f"  raw: {application.tailored_package}")
        else:
            assert package is not None
            prov = package.provenance_report
            lines.extend(
                [
                    f"  resume_pdf_path: {package.resume_pdf_path}",
                    f"  cover_letter_pdf_path: {package.cover_letter_pdf_path}",
                    f"  cover_letter_txt_path: {package.cover_letter_txt_path}",
                    f"  package_json_path: {package.package_json_path}",
                    f"  provenance: passed={prov.passed}, retries={prov.retries}, used_fallback={prov.used_fallback}",
                    f"  kept_bullet_ids: {', '.join(package.kept_bullet_ids) or 'none'}",
                    f"  trimmed_bullet_ids: {', '.join(package.trimmed_bullet_ids) or 'none'}",
                    f"  auto_approved: {package.auto_approved} ({package.auto_approved_reason or 'n/a'})",
                ]
            )

    lines.extend(["", "Submission Outcome:"])
    if application.submission_outcome is None:
        lines.append("  none")
    else:
        try:
            outcome = application.get_submission_outcome()
        except ValueError:
            lines.append(f"  raw: {application.submission_outcome}")
        else:
            assert outcome is not None
            lines.extend(
                [
                    f"  ats_adapter: {outcome.ats_adapter} | mode: {outcome.mode.value}",
                    f"  final_url: {outcome.final_url}",
                    f"  submitted_at: {outcome.submitted_at.isoformat() if outcome.submitted_at else 'n/a'}",
                    f"  confirmation_text: {outcome.confirmation_text or 'none'}",
                    f"  confirmation_screenshot_path: {outcome.confirmation_screenshot_path or 'none'}",
                    f"  pre_submit_screenshot_path: {outcome.pre_submit_screenshot_path or 'none'}",
                ]
            )

    lines.extend(["", f"Audit Timeline ({len(application.audit_history)}):"])
    if not application.audit_history:
        lines.append("  (none)")
    else:
        for idx, event in enumerate(application.audit_history, start=1):
            stage_label = event.stage.value if event.stage is not None else "manual/queue"
            detail_label = f" | detail={event.detail}" if event.detail else ""
            lines.append(f"  {idx}. [{stage_label}] -> {event.status.value}{detail_label}")

    return "\n".join(lines)


async def show_from_config(config: JobBotConfig, application_id: str) -> Application:
    """Open DurableJobQueue without mutating stale claims and load one Application."""
    queue = DurableJobQueue(config.db_path)
    await queue.open(recover_stale=False)
    try:
        return await queue.get_application(application_id)
    finally:
        await queue.close()


@dataclass(frozen=True, slots=True)
class RetryResult:
    """Outcome of an explicit operator-triggered retry/requeue operation."""

    application: Application | None
    previous_status: ApplicationStatus
    requeued: bool
    cancelled: bool


async def retry_application(
    queue: DurableJobQueue,
    application_id: str,
    target_status: ApplicationStatus,
    *,
    detail: str | None = None,
    yes: bool = False,
    prompt: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
) -> RetryResult:
    """Explicitly requeue a FAILED or stale SUBMISSION Application with safety confirmation."""
    target = ApplicationStatus(target_status)
    if target not in REQUEUE_TARGET_STATUSES:
        allowed = ", ".join(s.value for s in sorted(REQUEUE_TARGET_STATUSES, key=lambda x: x.value))
        raise ValueError(f"Invalid target_status {target.value!r}; expected one of: {allowed}")

    existing = await queue.get_application(application_id)
    previous_status = existing.status
    if previous_status not in REQUEUE_SOURCE_STATUSES:
        raise ValueError(
            f"Cannot requeue application {application_id} from status "
            f"{previous_status.value}; Only FAILED or SUBMISSION records can be requeued"
        )

    if previous_status == ApplicationStatus.SUBMISSION and not yes:
        output(
            f"WARNING: Application {application_id} ({existing.listing.title} — "
            f"{existing.listing.company}) is currently in SUBMISSION "
            f"(claimed_by={existing.claimed_by or 'none'})."
        )
        output(
            "Verify the ATS portal and any screenshots via `jobbot show` to avoid "
            "accidental double-submission (ADR 0005)."
        )
        try:
            answer = prompt(
                f"Confirm requeue to {target.value} ([y]es / [N]o): "
            ).strip().lower()
        except EOFError:
            answer = ""
        if answer not in {"y", "yes"}:
            output(
                f"Retry cancelled for {application_id}; status remains {previous_status.value}."
            )
            return RetryResult(
                application=existing,
                previous_status=previous_status,
                requeued=False,
                cancelled=True,
            )

    updated = await queue.requeue_application(
        application_id,
        target,
        detail=detail or "Manual retry via CLI",
    )
    output(
        f"Requeued {application_id}: {previous_status.value} -> {updated.status.value}"
    )
    return RetryResult(
        application=updated,
        previous_status=previous_status,
        requeued=True,
        cancelled=False,
    )


async def retry_from_config(
    config: JobBotConfig,
    application_id: str,
    target_status: ApplicationStatus,
    *,
    detail: str | None = None,
    yes: bool = False,
    prompt: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
) -> RetryResult:
    """Open DurableJobQueue without auto-recovery and manually retry one Application."""
    queue = DurableJobQueue(config.db_path)
    await queue.open(recover_stale=False)
    try:
        return await retry_application(
            queue,
            application_id,
            target_status,
            detail=detail,
            yes=yes,
            prompt=prompt,
            output=output,
        )
    finally:
        await queue.close()
