"""Stage.TAILORING worker with deterministic Provenance Checker and 1-page PDF rendering."""

from __future__ import annotations

import json
import re
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, Field

from jobbot.browser import open_headless_chromium
from jobbot.config import AutoApproveConfig
from jobbot.models import (
    Application,
    ApplicationStatus,
    JobListing,
    MatchAssessment,
    ProvenanceReport,
    TailoredPackage,
)
from jobbot.pdf import (
    CoverLetterDocument,
    CoverLetterPdfRenderer,
    PageSize,
    PdfPageSession,
    ResumeBullet,
    ResumeDocument,
    ResumeEntry,
    ResumePdfRenderer,
    SinglePageFitError,
)
from jobbot.profile import MasterProfile, VerifiedBullet
from jobbot.providers import LLMClient
from jobbot.runtime import StageHandler, StageResult

_NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*(?:%|[kKmMbBxX]+|\+)?")

_TAILORING_SYSTEM_PROMPT = (
    "You tailor a candidate's verified Master Profile into a concise 1-page resume and cover letter "
    "for a specific job listing. Select bullet_id values strictly from Master Profile, preserve every "
    "explicit metric verbatim, and never invent unverified numbers, dates, or claims."
)


class PdfSessionProvider(Protocol):
    """Protocol for an async Chromium browser session providing PDF page sessions."""

    def pdf_page_session(self) -> AbstractAsyncContextManager[PdfPageSession]: ...


class LLMTailoredBullet(BaseModel):
    """Single tailored bullet emitted by the tailoring LLM."""

    bullet_id: str
    text: str


class LLMTailoringResponse(BaseModel):
    """Structured JSON response produced by LLMClient during Stage.TAILORING."""

    summary: str = ""
    selected_bullets: list[LLMTailoredBullet] = Field(default_factory=list)
    cover_letter_salutation: str = "Dear Hiring Team,"
    cover_letter_paragraphs: list[str] = Field(default_factory=list)
    cover_letter_closing: str = "Sincerely,"


def _index_profile_bullets(profile: MasterProfile) -> dict[str, VerifiedBullet]:
    bullets: dict[str, VerifiedBullet] = {}
    for section in (profile.experience, profile.projects, profile.education):
        for entry in section:
            for bullet in entry.bullets:
                bullets[bullet.bullet_id] = bullet
    return bullets


def _extract_number_tokens(text: str) -> list[str]:
    return _NUMBER_TOKEN_RE.findall(text)


def _collect_profile_numbers(profile: MasterProfile) -> set[str]:
    texts: list[str] = []
    if profile.summary:
        texts.append(profile.summary)
    texts.extend(profile.skills)
    for exp in profile.experience:
        texts.extend(
            part for part in (exp.title, exp.company, exp.start_date, exp.end_date, exp.location) if part
        )
        for bullet in exp.bullets:
            texts.append(bullet.text)
            texts.extend(bullet.metrics)
    for proj in profile.projects:
        texts.extend(part for part in (proj.name, proj.description, proj.period) if part)
        for bullet in proj.bullets:
            texts.append(bullet.text)
            texts.extend(bullet.metrics)
    for edu in profile.education:
        texts.extend(
            part
            for part in (edu.institution, edu.degree, edu.field_of_study, edu.graduation_date, edu.location)
            if part
        )
        for bullet in edu.bullets:
            texts.append(bullet.text)
            texts.extend(bullet.metrics)
    return {token.lower() for text in texts for token in _extract_number_tokens(text)}


def _collect_listing_numbers(listing: JobListing | None) -> set[str]:
    if listing is None:
        return set()
    texts = [listing.title, listing.company, listing.description]
    if listing.location:
        texts.append(listing.location)
    if listing.salary_min is not None:
        texts.append(str(listing.salary_min))
    if listing.salary_max is not None:
        texts.append(str(listing.salary_max))
    return {token.lower() for text in texts for token in _extract_number_tokens(text)}


def _metric_present_in_text(metric: str, text: str) -> bool:
    parts = metric.split()
    if not parts:
        return True
    pattern = r"\s+".join(re.escape(part) for part in parts)
    return bool(
        re.search(
            rf"(?<![A-Za-z0-9_])(?<!\d[.,]){pattern}(?![A-Za-z0-9_%+])(?![.,]\d)",
            text,
        )
    )


def _check_single_bullet_provenance(
    item: LLMTailoredBullet,
    canonical: VerifiedBullet,
) -> list[str]:
    violations: list[str] = []
    for metric in canonical.metrics:
        if not _metric_present_in_text(metric, item.text):
            violations.append(
                f"bullet '{item.bullet_id}' missing explicit metric '{metric}'"
            )

    allowed_bullet_numbers = {
        token.lower()
        for source_text in (canonical.text, *canonical.metrics)
        for token in _extract_number_tokens(source_text)
    }
    for token in _extract_number_tokens(item.text):
        if token.lower() not in allowed_bullet_numbers:
            violations.append(
                f"bullet '{item.bullet_id}' introduced unverified number '{token}'"
            )
    return violations


def check_provenance(
    draft: LLMTailoringResponse,
    profile: MasterProfile,
    listing: JobListing | None = None,
) -> ProvenanceReport:
    """Deterministically verify bullet IDs, explicit metrics, and grounded numbers (ADR 0004)."""
    bullets_by_id = _index_profile_bullets(profile)
    violations: list[str] = []
    seen_bullet_ids: set[str] = set()

    if not draft.selected_bullets:
        violations.append("selected_bullets must contain at least one verified bullet_id")

    for item in draft.selected_bullets:
        if item.bullet_id in seen_bullet_ids:
            violations.append(f"duplicate bullet_id '{item.bullet_id}'")
            continue
        seen_bullet_ids.add(item.bullet_id)

        canonical = bullets_by_id.get(item.bullet_id)
        if canonical is None:
            violations.append(f"unknown bullet_id '{item.bullet_id}'")
            continue

        violations.extend(_check_single_bullet_provenance(item, canonical))

    profile_numbers = _collect_profile_numbers(profile)
    for token in _extract_number_tokens(draft.summary):
        if token.lower() not in profile_numbers:
            violations.append(f"summary introduced unverified number '{token}'")

    cover_letter_allowed_numbers = profile_numbers
    for paragraph in draft.cover_letter_paragraphs:
        for token in _extract_number_tokens(paragraph):
            if token.lower() not in cover_letter_allowed_numbers:
                violations.append(
                    f"cover_letter introduced unverified number '{token}'"
                )

    return ProvenanceReport(
        passed=not violations,
        violations=tuple(violations),
        fallback_bullet_ids=(),
        retries=0,
        used_fallback=False,
    )


def _format_tailoring_prompt(
    listing: JobListing,
    profile: MasterProfile,
    assessment: MatchAssessment | None,
    *,
    previous_violations: tuple[str, ...] = (),
) -> str:
    sections = [
        "## Job Listing",
        f"Title: {listing.title}",
        f"Company: {listing.company}",
    ]
    if listing.location:
        sections.append(f"Location: {listing.location}")
    if listing.work_mode:
        sections.append(f"Work Mode: {listing.work_mode}")
    if listing.description.strip():
        sections.append(f"Description:\n{listing.description.strip()}")

    if assessment is not None:
        sections.extend(["", "## Match Assessment"])
        if assessment.fit_score is not None:
            sections.append(f"Fit Score: {assessment.fit_score:.2f}")
        if assessment.top_bullet_ids:
            sections.append(f"Top Bullet IDs: {', '.join(assessment.top_bullet_ids)}")
        if assessment.matching_highlights:
            sections.append(f"Matching Highlights: {'; '.join(assessment.matching_highlights)}")
        if assessment.missing_must_haves:
            sections.append(f"Missing Must-Haves: {'; '.join(assessment.missing_must_haves)}")

    sections.extend(["", "## Master Profile"])
    sections.append(f"Candidate: {profile.identity.full_name} ({profile.identity.location})")
    if profile.summary:
        sections.append(f"Canonical Summary: {profile.summary}")
    if profile.skills:
        sections.append(f"Skills: {', '.join(profile.skills)}")

    sections.append("")
    sections.append("## Verified Bullets")
    for section_name, entries in (
        ("Experience", profile.experience),
        ("Projects", profile.projects),
        ("Education", profile.education),
    ):
        for entry in entries:
            label = getattr(entry, "title", None) or getattr(entry, "name", None) or entry.degree
            sections.append(f"### {section_name}: {label}")
            for bullet in entry.bullets:
                metrics_str = f" | metrics: {', '.join(bullet.metrics)}" if bullet.metrics else ""
                sections.append(
                    f"- [{bullet.bullet_id}] (priority={bullet.priority}{metrics_str}) {bullet.text}"
                )

    if previous_violations:
        sections.extend(["", "## Previous Provenance Violations (Fix All)"])
        sections.extend(f"- {violation}" for violation in previous_violations)

    sections.extend([
        "",
        "## Output JSON Schema",
        "Respond ONLY with a valid JSON object matching this JSON schema:",
        json.dumps(LLMTailoringResponse.model_json_schema(), sort_keys=True),
    ])

    return "\n".join(sections)


def _apply_canonical_fallback(
    draft: LLMTailoringResponse,
    profile: MasterProfile,
    listing: JobListing,
    assessment: MatchAssessment | None,
    initial_report: ProvenanceReport,
) -> tuple[LLMTailoringResponse, ProvenanceReport]:
    bullets_by_id = _index_profile_bullets(profile)
    fallback_bullet_ids: list[str] = []
    grounded_bullets: list[LLMTailoredBullet] = []
    seen_ids: set[str] = set()

    for item in draft.selected_bullets:
        if item.bullet_id in seen_ids:
            continue
        canonical = bullets_by_id.get(item.bullet_id)
        if canonical is None:
            continue
        seen_ids.add(item.bullet_id)
        if _check_single_bullet_provenance(item, canonical):
            fallback_bullet_ids.append(canonical.bullet_id)
            grounded_bullets.append(
                LLMTailoredBullet(bullet_id=canonical.bullet_id, text=canonical.text)
            )
        else:
            grounded_bullets.append(item)

    if not grounded_bullets:
        preferred_ids = list(assessment.top_bullet_ids) if assessment else []
        candidates: list[VerifiedBullet] = [
            bullets_by_id[bid] for bid in preferred_ids if bid in bullets_by_id
        ]
        if not candidates:
            candidates = sorted(
                bullets_by_id.values(),
                key=lambda b: b.priority,
                reverse=True,
            )[:4]
        for canonical in candidates:
            fallback_bullet_ids.append(canonical.bullet_id)
            grounded_bullets.append(
                LLMTailoredBullet(bullet_id=canonical.bullet_id, text=canonical.text)
            )

    profile_numbers = _collect_profile_numbers(profile)
    summary_unverified = any(
        token.lower() not in profile_numbers
        for token in _extract_number_tokens(draft.summary)
    )
    safe_summary = (profile.summary or "") if summary_unverified else draft.summary

    cover_allowed = profile_numbers
    cover_unverified = not draft.cover_letter_paragraphs or any(
        token.lower() not in cover_allowed
        for paragraph in draft.cover_letter_paragraphs
        for token in _extract_number_tokens(paragraph)
    )
    if cover_unverified:
        top_texts = [bullets_by_id[b.bullet_id].text for b in grounded_bullets[:2]]
        intro = (
            f"I am excited to apply for the {listing.title} position at {listing.company}."
        )
        body = (
            f"{profile.summary} " if profile.summary else ""
        ) + " ".join(top_texts)
        safe_paragraphs = [intro] + ([body.strip()] if body.strip() else [])
    else:
        safe_paragraphs = list(draft.cover_letter_paragraphs)

    safe_draft = LLMTailoringResponse(
        summary=safe_summary,
        selected_bullets=grounded_bullets,
        cover_letter_salutation=draft.cover_letter_salutation,
        cover_letter_paragraphs=safe_paragraphs,
        cover_letter_closing=draft.cover_letter_closing,
    )
    final_report = ProvenanceReport(
        passed=False,
        violations=initial_report.violations,
        fallback_bullet_ids=tuple(fallback_bullet_ids),
        retries=1,
        used_fallback=True,
    )
    return safe_draft, final_report


def _contact_tuple(profile: MasterProfile) -> tuple[str, ...]:
    items = [profile.identity.email, profile.identity.phone, profile.identity.location]
    for optional_link in (
        profile.identity.linkedin_url,
        profile.identity.github_url,
        profile.identity.portfolio_url,
        *profile.identity.other_links,
    ):
        if optional_link:
            items.append(optional_link)
    return tuple(items)


def _build_resume_document(
    draft: LLMTailoringResponse,
    profile: MasterProfile,
) -> ResumeDocument:
    bullets_by_id = _index_profile_bullets(profile)
    selected_text_by_id = {item.bullet_id: item.text for item in draft.selected_bullets}

    def _map_bullets(source_bullets: tuple[VerifiedBullet, ...]) -> tuple[ResumeBullet, ...]:
        mapped: list[ResumeBullet] = []
        for canonical in source_bullets:
            if canonical.bullet_id in selected_text_by_id:
                mapped.append(
                    ResumeBullet(
                        bullet_id=canonical.bullet_id,
                        text=selected_text_by_id[canonical.bullet_id],
                        priority=canonical.priority,
                    )
                )
        return tuple(mapped)

    experience_entries: list[ResumeEntry] = []
    for exp in profile.experience:
        bullets = _map_bullets(exp.bullets)
        if bullets:
            period = f"{exp.start_date} - {exp.end_date or 'present'}"
            experience_entries.append(
                ResumeEntry(
                    title=exp.title,
                    organization=exp.company,
                    period=period,
                    bullets=bullets,
                    location=exp.location,
                )
            )

    project_entries: list[ResumeEntry] = []
    for proj in profile.projects:
        bullets = _map_bullets(proj.bullets)
        if bullets:
            project_entries.append(
                ResumeEntry(
                    title=proj.name,
                    organization=proj.url or "Project",
                    period=proj.period or "",
                    bullets=bullets,
                )
            )

    education_entries: list[ResumeEntry] = []
    for edu in profile.education:
        bullets = _map_bullets(edu.bullets)
        title = f"{edu.degree} {edu.field_of_study}".strip() if edu.field_of_study else edu.degree
        education_entries.append(
            ResumeEntry(
                title=title,
                organization=edu.institution,
                period=edu.graduation_date or "",
                bullets=bullets,
                location=edu.location,
            )
        )

    # Preserve selection order only for non-empty summary check
    _ = bullets_by_id
    return ResumeDocument(
        name=profile.identity.full_name,
        contact=_contact_tuple(profile),
        summary=draft.summary.strip() or profile.summary,
        experience=tuple(experience_entries),
        projects=tuple(project_entries),
        education=tuple(education_entries),
        skills=profile.skills,
    )


def _build_cover_letter_document(
    draft: LLMTailoringResponse,
    profile: MasterProfile,
    listing: JobListing,
    cover_letter_date: str | None,
) -> CoverLetterDocument:
    paragraphs = tuple(p.strip() for p in draft.cover_letter_paragraphs if p.strip())
    return CoverLetterDocument(
        sender_name=profile.identity.full_name,
        sender_contact=_contact_tuple(profile),
        date=cover_letter_date,
        company=listing.company,
        role_title=listing.title,
        salutation=draft.cover_letter_salutation.strip() or "Dear Hiring Team,",
        paragraphs=paragraphs,
        closing=draft.cover_letter_closing.strip() or "Sincerely,",
        signature=profile.identity.full_name,
    )


def _format_cover_letter_text(letter: CoverLetterDocument) -> str:
    parts: list[str] = [letter.sender_name, " | ".join(letter.sender_contact), ""]
    if letter.date:
        parts.append(letter.date)
    if letter.company:
        parts.append(letter.company)
    if letter.role_title:
        parts.append(f"Re: {letter.role_title}")
    parts.extend(["", letter.salutation, ""])
    for paragraph in letter.paragraphs:
        parts.extend([paragraph, ""])
    parts.extend([letter.closing, letter.signature or letter.sender_name])
    return "\n".join(parts).strip() + "\n"


def _trim_resume_once(
    resume: ResumeDocument,
) -> tuple[ResumeDocument, tuple[str, ...]] | None:
    sections: tuple[tuple[str, tuple[ResumeEntry, ...]], ...] = (
        ("experience", resume.experience),
        ("projects", resume.projects),
        ("education", resume.education),
    )
    total_bullet_entries = sum(
        1 for _, entries in sections for entry in entries if entry.bullets
    )
    dropped_bullet_ids: tuple[str, ...] = ()
    updated_sections: dict[str, tuple[ResumeEntry, ...]] = {
        "experience": resume.experience,
        "projects": resume.projects,
        "education": resume.education,
    }

    if total_bullet_entries > 1:
        candidates: list[tuple[tuple[int, int, int], str, int, ResumeEntry]] = []
        for section_order, (section_name, entries) in enumerate(sections):
            for entry_idx, entry in enumerate(entries):
                if not entry.bullets:
                    continue
                max_priority = max(b.priority for b in entry.bullets)
                candidates.append(
                    ((max_priority, -section_order, -entry_idx), section_name, entry_idx, entry)
                )
        if candidates:
            _, section_name, entry_idx, dropped_entry = min(
                candidates, key=lambda item: item[0]
            )
            dropped_bullet_ids = tuple(b.bullet_id for b in dropped_entry.bullets)
            updated_sections[section_name] = tuple(
                entry
                for idx, entry in enumerate(updated_sections[section_name])
                if idx != entry_idx
            )

    if resume.summary is None and not dropped_bullet_ids:
        return None

    return (
        ResumeDocument(
            name=resume.name,
            contact=resume.contact,
            summary=None,
            experience=updated_sections["experience"],
            projects=updated_sections["projects"],
            education=updated_sections["education"],
            skills=resume.skills,
        ),
        dropped_bullet_ids,
    )


def _trim_cover_letter_once(letter: CoverLetterDocument) -> CoverLetterDocument | None:
    if len(letter.paragraphs) <= 1:
        return None
    return CoverLetterDocument(
        sender_name=letter.sender_name,
        sender_contact=letter.sender_contact,
        date=letter.date,
        recipient_name=letter.recipient_name,
        recipient_title=letter.recipient_title,
        company=letter.company,
        role_title=letter.role_title,
        salutation=letter.salutation,
        paragraphs=letter.paragraphs[:-1],
        closing=letter.closing,
        signature=letter.signature,
    )


def _detect_ats(listing: JobListing) -> str | None:
    source = listing.source.strip().lower()
    if source in {"greenhouse", "lever", "ashby"}:
        return source
    parsed = urlsplit(listing.apply_url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    hostname = (parsed.hostname or "").lower()
    if hostname == "greenhouse.io" or hostname.endswith(".greenhouse.io"):
        return "greenhouse"
    if hostname == "lever.co" or hostname.endswith(".lever.co"):
        return "lever"
    if hostname == "ashbyhq.com" or hostname.endswith(".ashbyhq.com"):
        return "ashby"
    gh_jid = parse_qs(parsed.query, keep_blank_values=False).get("gh_jid")
    if gh_jid and any(value.strip() for value in gh_jid):
        return "greenhouse"
    return None


def _evaluate_auto_approve(
    listing: JobListing,
    assessment: MatchAssessment | None,
    report: ProvenanceReport,
    auto_approve: AutoApproveConfig | None,
) -> tuple[bool, str | None]:
    if auto_approve is None or not auto_approve.enabled:
        return False, None
    if report.used_fallback or not report.passed:
        return False, None
    if assessment is None or assessment.fit_score is None:
        return False, None
    if assessment.fit_score < auto_approve.min_fit_score:
        return False, None

    detected_ats = _detect_ats(listing)
    if auto_approve.allowed_ats and detected_ats not in auto_approve.allowed_ats:
        return False, None

    if auto_approve.allowed_companies:
        normalized_company = listing.company.strip().lower()
        allowed = {c.strip().lower() for c in auto_approve.allowed_companies}
        if normalized_company not in allowed:
            return False, None

    ats_label = detected_ats or listing.source
    reason = (
        f"auto_approved: ats={ats_label}, company={listing.company}, "
        f"fit_score={assessment.fit_score:.2f}"
    )
    return True, reason


async def tailor_application(
    application: Application,
    *,
    profile: MasterProfile,
    artifacts_dir: Path | str,
    llm_client: LLMClient,
    auto_approve: AutoApproveConfig | None = None,
    browser_session: PdfSessionProvider | None = None,
    page_size: PageSize = PageSize.LETTER,
    cover_letter_date: str | None = None,
) -> StageResult:
    """Execute Stage.TAILORING for one Application with Provenance Checker and 1-page PDFs."""
    listing = application.listing
    assessment = application.get_match_assessment()

    initial_prompt = _format_tailoring_prompt(listing, profile, assessment)
    draft = await llm_client.generate_json(
        initial_prompt,
        LLMTailoringResponse,
        system_prompt=_TAILORING_SYSTEM_PROMPT,
    )
    report = check_provenance(draft, profile, listing)

    if not report.passed:
        retry_prompt = _format_tailoring_prompt(
            listing,
            profile,
            assessment,
            previous_violations=report.violations,
        )
        retry_draft = await llm_client.generate_json(
            retry_prompt,
            LLMTailoringResponse,
            system_prompt=_TAILORING_SYSTEM_PROMPT,
        )
        retry_report = check_provenance(retry_draft, profile, listing)
        if retry_report.passed:
            draft = retry_draft
            report = ProvenanceReport(
                passed=True,
                violations=(),
                fallback_bullet_ids=(),
                retries=1,
                used_fallback=False,
            )
        else:
            draft, report = _apply_canonical_fallback(
                retry_draft,
                profile,
                listing,
                assessment,
                retry_report,
            )

    resume_doc = _build_resume_document(draft, profile)
    cover_letter_doc = _build_cover_letter_document(draft, profile, listing, cover_letter_date)

    app_dir = Path(artifacts_dir) / application.application_id
    resume_pdf_path = app_dir / "resume.pdf"
    cover_letter_pdf_path = app_dir / "cover_letter.pdf"
    cover_letter_txt_path = app_dir / "cover_letter.txt"
    package_json_path = app_dir / "package.json"

    async def _render_both(
        session_provider: PdfSessionProvider,
    ) -> tuple[ResumeDocument, CoverLetterDocument, tuple[str, ...], tuple[str, ...]]:
        active_resume = resume_doc
        pre_trimmed_bullets: list[str] = []
        async with session_provider.pdf_page_session() as resume_page:
            resume_renderer = ResumePdfRenderer(resume_page)
            while True:
                try:
                    resume_result = await resume_renderer.render(
                        active_resume,
                        resume_pdf_path,
                        page_size=page_size,
                    )
                    break
                except SinglePageFitError:
                    trimmed = _trim_resume_once(active_resume)
                    if trimmed is None:
                        raise
                    active_resume, dropped_ids = trimmed
                    pre_trimmed_bullets.extend(dropped_ids)

        active_cover_letter = cover_letter_doc
        async with session_provider.pdf_page_session() as cover_page:
            cover_renderer = CoverLetterPdfRenderer(cover_page)
            while True:
                try:
                    await cover_renderer.render(
                        active_cover_letter,
                        cover_letter_pdf_path,
                        page_size=page_size,
                    )
                    break
                except SinglePageFitError:
                    trimmed_letter = _trim_cover_letter_once(active_cover_letter)
                    if trimmed_letter is None:
                        raise
                    active_cover_letter = trimmed_letter

        return (
            active_resume,
            active_cover_letter,
            resume_result.kept_bullet_ids,
            (*pre_trimmed_bullets, *resume_result.trimmed_bullet_ids),
        )

    if browser_session is not None:
        rendered_resume, rendered_cover_letter, kept_bullet_ids, trimmed_bullet_ids = (
            await _render_both(browser_session)
        )
    else:
        async with open_headless_chromium() as shared_session:
            rendered_resume, rendered_cover_letter, kept_bullet_ids, trimmed_bullet_ids = (
                await _render_both(shared_session)
            )

    app_dir.mkdir(parents=True, exist_ok=True)
    cover_letter_txt = _format_cover_letter_text(rendered_cover_letter)
    cover_letter_txt_path.write_text(cover_letter_txt, encoding="utf-8")

    is_auto_approved, auto_approved_reason = _evaluate_auto_approve(
        listing,
        assessment,
        report,
        auto_approve,
    )

    tailored_package = TailoredPackage(
        resume_pdf_path=resume_pdf_path,
        cover_letter_pdf_path=cover_letter_pdf_path,
        cover_letter_txt_path=cover_letter_txt_path,
        package_json_path=package_json_path,
        provenance_report=report,
        kept_bullet_ids=kept_bullet_ids,
        trimmed_bullet_ids=trimmed_bullet_ids,
        auto_approved=is_auto_approved,
        auto_approved_reason=auto_approved_reason,
    )

    package_payload = {
        "application_id": application.application_id,
        "job_id": listing.job_id,
        "title": listing.title,
        "company": listing.company,
        "apply_url": listing.apply_url,
        "summary": rendered_resume.summary,
        "selected_bullets": [
            {"bullet_id": b.bullet_id, "text": b.text, "priority": b.priority}
            for entry in (
                *rendered_resume.experience,
                *rendered_resume.projects,
                *rendered_resume.education,
            )
            for b in entry.bullets
            if b.bullet_id in kept_bullet_ids
        ],
        "cover_letter": {
            "salutation": rendered_cover_letter.salutation,
            "paragraphs": list(rendered_cover_letter.paragraphs),
            "closing": rendered_cover_letter.closing,
            "signature": rendered_cover_letter.signature,
        },
        **tailored_package.to_dict(),
    }
    package_json_path.write_text(json.dumps(package_payload, indent=2), encoding="utf-8")

    return StageResult(
        next_status=(
            ApplicationStatus.PENDING_SUBMISSION
            if is_auto_approved
            else ApplicationStatus.AWAITING_APPROVAL
        ),
        payload=tailored_package,
        audit_detail="auto_approved" if is_auto_approved else None,
    )


def build_tailoring_handler(
    *,
    profile: MasterProfile,
    artifacts_dir: Path | str,
    llm_client: LLMClient,
    auto_approve: AutoApproveConfig | None = None,
    browser_session: PdfSessionProvider | None = None,
    page_size: PageSize = PageSize.LETTER,
    cover_letter_date: str | None = None,
) -> StageHandler:
    """Create a Stage.TAILORING handler for PipelineRuntime."""

    async def _handle(application: Application) -> StageResult:
        return await tailor_application(
            application,
            profile=profile,
            artifacts_dir=artifacts_dir,
            llm_client=llm_client,
            auto_approve=auto_approve,
            browser_session=browser_session,
            page_size=page_size,
            cover_letter_date=cover_letter_date,
        )

    return _handle
