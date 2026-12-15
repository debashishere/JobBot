"""Interactive Approval Gate review workflow for `jobbot review`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys

from jobbot.config import JobBotConfig
from jobbot.models import Application, ApplicationStatus, ApprovalDecision
from jobbot.queue import DurableJobQueue


PdfOpener = Callable[[Sequence[Path]], None]
_REVIEW_PROMPT = "Action ([a]pprove / [s]kip / [o]pen PDFs / [q]uit): "


def open_pdfs_in_preview(paths: Sequence[Path]) -> None:
    """Open rendered PDF files using the platform's default PDF viewer."""
    if not paths:
        return
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "Preview", *(str(path) for path in paths)], check=True)
        return
    if sys.platform.startswith("win"):
        startfile = getattr(os, "startfile", None)
        for path in paths:
            if callable(startfile):
                startfile(str(path))
            else:
                subprocess.run(["cmd", "/c", "start", "", str(path)], check=True)
        return
    for path in paths:
        subprocess.run(["xdg-open", str(path)], check=True)


@dataclass(frozen=True, slots=True)
class ReviewSummary:
    """Counts and exit state for an interactive Approval Gate review session."""

    reviewed: int
    approved: int
    skipped: int
    remaining: int
    quit_early: bool


def _read_cover_letter_text(path: Path) -> str:
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return f"[Unavailable: {exc}]"
    return content or "[Empty cover letter]"


def format_review_item(
    application: Application,
    *,
    index: int | None = None,
    total: int | None = None,
) -> str:
    """Format an Application's review dossier for Approval Gate terminal display."""
    listing = application.listing
    header_prefix = f"[{index}/{total}] " if index is not None and total is not None else ""
    lines = [
        f"{header_prefix}{listing.title} — {listing.company} (id: {application.application_id})",
        f"Apply URL: {listing.apply_url}",
    ]

    try:
        assessment = application.get_match_assessment()
    except (ValueError, TypeError, KeyError) as exc:
        lines.append(f"Match Assessment: invalid payload ({exc})")
    else:
        if assessment is None:
            lines.append("Match Assessment: unavailable")
        else:
            fit = f"{assessment.fit_score:.2f}" if assessment.fit_score is not None else "n/a"
            lines.append(f"Match Assessment: fit_score={fit}")
            highlights = ", ".join(assessment.matching_highlights) or "none"
            missing = ", ".join(assessment.missing_must_haves) or "none"
            lines.append(f"  Highlights: {highlights}")
            lines.append(f"  Missing must-haves: {missing}")

    try:
        package = application.get_tailored_package()
    except (ValueError, TypeError, KeyError) as exc:
        lines.append(f"Tailored Package: invalid payload ({exc})")
    else:
        if package is None:
            lines.append("Tailored Package: unavailable")
        else:
            report = package.provenance_report
            fallbacks = ", ".join(report.fallback_bullet_ids) or "none"
            trimmed = ", ".join(package.trimmed_bullet_ids) or "none"
            lines.append(
                f"Provenance: passed={report.passed}, retries={report.retries}, "
                f"used_fallback={report.used_fallback}, fallback_bullets={fallbacks}"
            )
            if report.violations:
                lines.append(f"  Provenance violations: {'; '.join(report.violations)}")
            lines.append(f"Trimmed bullets: {trimmed}")
            lines.append(f"Resume PDF: {package.resume_pdf_path}")
            lines.append(f"Cover Letter PDF: {package.cover_letter_pdf_path}")
            lines.append("Cover Letter:")
            lines.append(_read_cover_letter_text(package.cover_letter_txt_path))

    return "\n".join(lines)


async def review_applications(
    queue: DurableJobQueue,
    *,
    prompt: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
    pdf_opener: PdfOpener | None = None,
) -> ReviewSummary:
    """Interactively review AWAITING_APPROVAL applications in the Durable Job Queue."""
    pending = await queue.list_applications(ApplicationStatus.AWAITING_APPROVAL)
    if not pending:
        output("No applications awaiting approval.")
        return ReviewSummary(
            reviewed=0,
            approved=0,
            skipped=0,
            remaining=0,
            quit_early=False,
        )

    opener = open_pdfs_in_preview if pdf_opener is None else pdf_opener
    total = len(pending)
    approved = 0
    skipped = 0
    quit_early = False

    for idx, application in enumerate(pending, start=1):
        output(format_review_item(application, index=idx, total=total))
        try:
            package = application.get_tailored_package()
        except (ValueError, TypeError, KeyError):
            package = None
        while True:
            try:
                choice = prompt(_REVIEW_PROMPT).strip().lower()
            except EOFError:
                quit_early = True
                break

            if choice == "a":
                await queue.record_approval(
                    application.application_id,
                    ApprovalDecision.APPROVE,
                )
                approved += 1
                output(f"Approved: {application.listing.title} -> PENDING_SUBMISSION")
                break

            if choice == "s":
                await queue.record_approval(
                    application.application_id,
                    ApprovalDecision.SKIP,
                )
                skipped += 1
                output(f"Skipped: {application.listing.title} -> SKIPPED")
                break

            if choice == "o":
                if package is None:
                    output("No tailored PDFs available for this application.")
                    continue
                pdf_paths = [package.resume_pdf_path, package.cover_letter_pdf_path]
                missing = [path for path in pdf_paths if not path.is_file()]
                if missing:
                    missing_str = ", ".join(str(path) for path in missing)
                    output(f"Missing PDF artifact(s): {missing_str}")
                    continue
                try:
                    opener(pdf_paths)
                except (OSError, subprocess.SubprocessError) as exc:
                    output(f"Failed to open PDFs: {exc}")
                else:
                    output(f"Opened PDFs for {application.listing.title}.")
                continue

            if choice == "q":
                quit_early = True
                break

            output("Invalid choice. Enter a, s, o, or q.")

        if quit_early:
            break

    reviewed = approved + skipped
    remaining = total - reviewed
    output(
        f"Review complete: reviewed={reviewed}, approved={approved}, "
        f"skipped={skipped}, remaining={remaining}"
    )
    return ReviewSummary(
        reviewed=reviewed,
        approved=approved,
        skipped=skipped,
        remaining=remaining,
        quit_early=quit_early,
    )


async def review_from_config(
    config: JobBotConfig,
    *,
    prompt: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
    pdf_opener: PdfOpener | None = None,
) -> ReviewSummary:
    """Open DurableJobQueue from config and run the interactive Approval Gate review."""
    queue = DurableJobQueue(config.db_path)
    await queue.open(recover_stale=False)
    try:
        return await review_applications(
            queue,
            prompt=prompt,
            output=output,
            pdf_opener=pdf_opener,
        )
    finally:
        await queue.close()
