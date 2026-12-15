"""Real Playwright Chromium integration tests for PDF rendering and browser sessions."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
import pytest

from jobbot import (
    Application,
    ApplicationStatus,
    CoverLetterDocument,
    CoverLetterPdfRenderer,
    DensityPreset,
    JobListing,
    LLMTailoredBullet,
    LLMTailoringResponse,
    MatchAssessment,
    ResumeBullet,
    ResumeDocument,
    ResumeEntry,
    ResumePdfRenderer,
    SinglePageFitError,
    TailoredPackage,
    check_chromium_available,
    load_master_profile,
    open_headless_chromium,
    open_persistent_browser_context,
    tailor_application,
)


pytestmark = pytest.mark.integration

_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page\b(?!s)")


def _make_standard_resume() -> ResumeDocument:
    return ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com", "San Francisco, CA", "github.com/ada"),
        summary="Principal backend engineer building reliable local automation pipelines.",
        experience=(
            ResumeEntry(
                title="Staff Software Engineer",
                organization="Analytical Engines Inc.",
                location="San Francisco, CA",
                period="2022 - Present",
                bullets=(
                    ResumeBullet(
                        "b-1",
                        "Architected an asyncio + SQLite durable job queue processing 50k tasks/day.",
                        priority=10,
                    ),
                    ResumeBullet(
                        "b-2",
                        "Cut PDF rendering latency by 42% using pooled Chromium page contexts.",
                        priority=8,
                    ),
                ),
            ),
        ),
        education=(
            ResumeEntry(
                title="B.S. Computer Science",
                organization="University of London",
                period="2018",
            ),
        ),
        skills=("Python", "asyncio", "SQLite", "Playwright"),
    )


def _make_standard_cover_letter() -> CoverLetterDocument:
    return CoverLetterDocument(
        sender_name="Ada Lovelace",
        sender_contact=("ada@example.com", "San Francisco, CA"),
        date="December 14, 2026",
        recipient_name="Hiring Team",
        company="Analytical Engines Inc.",
        role_title="Staff Software Engineer",
        salutation="Dear Hiring Team,",
        paragraphs=(
            "I am excited to apply for the Staff Software Engineer role at Analytical Engines Inc.",
            "Over the past six years, I have designed deterministic Python and SQLite systems "
            "that remain resilient across process restarts and external integration boundaries.",
            "Thank you for your time and consideration.",
        ),
        closing="Sincerely,",
    )


async def test_real_chromium_renders_single_page_resume_and_cover_letter(tmp_path):
    chromium_path = await check_chromium_available()
    assert chromium_path.is_file()

    resume_path = tmp_path / "resume.pdf"
    cover_letter_path = tmp_path / "cover_letter.pdf"

    async with open_headless_chromium() as browser:
        async with browser.pdf_page_session() as resume_session:
            resume_result = await ResumePdfRenderer(resume_session).render(
                _make_standard_resume(),
                resume_path,
            )

        async with browser.pdf_page_session() as letter_session:
            letter_result = await CoverLetterPdfRenderer(letter_session).render(
                _make_standard_cover_letter(),
                cover_letter_path,
            )

    resume_bytes = resume_path.read_bytes()
    letter_bytes = cover_letter_path.read_bytes()

    assert resume_result.page_count == 1
    assert resume_result.density == DensityPreset.COMFORTABLE
    assert 0 < resume_result.content_height_px <= resume_result.printable_height_px
    assert resume_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(resume_bytes)) == 1

    assert letter_result.page_count == 1
    assert letter_result.density == DensityPreset.COMFORTABLE
    assert 0 < letter_result.content_height_px <= letter_result.printable_height_px
    assert letter_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(letter_bytes)) == 1


async def test_real_chromium_persistent_context_creates_profile_and_navigates(tmp_path):
    profile_dir = tmp_path / "persistent-profile"
    async with open_persistent_browser_context(profile_dir, headless=True) as context:
        assert profile_dir.is_dir()
        page = await context.new_page()
        await page.set_content("<html><body><h1>JobBot Submission Check</h1></body></html>")
        heading = await page.evaluate("() => document.querySelector('h1').textContent")
        assert heading == "JobBot Submission Check"


def _make_dense_step_down_resume() -> ResumeDocument:
    # Sized so COMFORTABLE (10.5pt, 0.5in margin) overflows 1 page in real Chromium,
    # while COMPACT/TIGHT (or narrower margins) fits on 1 page without trimming bullets.
    entries = tuple(
        ResumeEntry(
            title=f"Software Engineer {i}",
            organization=f"Company {i} Systems",
            location="Remote",
            period=f"20{14 + i} - 20{15 + i}",
            bullets=(
                ResumeBullet(
                    f"dense-{i}-a",
                    "Designed and shipped deterministic async Python data pipelines "
                    "with strict SQLite auditability and zero silent failures across restarts.",
                    priority=10,
                ),
                ResumeBullet(
                    f"dense-{i}-b",
                    "Improved throughput by 35% and reduced tail latency across HTTP/JSON "
                    "ingestion adapters through bounded concurrency controls and backoff.",
                    priority=8,
                ),
            ),
        )
        for i in range(10)
    )
    return ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com", "San Francisco, CA", "github.com/ada"),
        summary=(
            "Staff backend and distributed systems engineer focused on deterministic local "
            "pipelines, typed state contracts, and reliable browser automation."
        ),
        experience=entries,
        skills=("Python", "asyncio", "SQLite", "Playwright", "Pydantic", "pytest"),
    )


def _make_dense_cover_letter() -> CoverLetterDocument:
    long_paragraph = (
        "Throughout my engineering career, I have specialized in building reliable local-first "
        "automation pipelines combining asyncio workers, SQLite durable queues, strict schema "
        "validation, and reproducible browser-backed artifact generation. At each stage of "
        "development, I prioritize clean module seams, deterministic recovery, and verifiable "
        "provenance over fragile heuristics, ensuring every output artifact is reproducible."
    )
    return CoverLetterDocument(
        sender_name="Ada Lovelace",
        sender_contact=("ada@example.com", "San Francisco, CA"),
        date="December 14, 2026",
        recipient_name="Hiring Committee",
        recipient_title="Engineering Leadership",
        company="Analytical Engines Inc.",
        role_title="Principal Systems Engineer",
        salutation="Dear Hiring Committee,",
        paragraphs=(long_paragraph,) * 12,
        closing="Sincerely,",
    )


def _make_trimmable_overflow_resume() -> ResumeDocument:
    # Enough entries and multi-line bullets to overflow even TIGHT + 0.25in in real Chromium,
    # forcing lowest-priority bullet trimming while keeping at least one bullet per entry.
    entries = tuple(
        ResumeEntry(
            title=f"Senior Systems Engineer {i}",
            organization=f"Org {i} Labs",
            location="San Francisco, CA",
            period=f"20{10 + i} - 20{11 + i}",
            bullets=(
                ResumeBullet(
                    f"keep-{i}",
                    f"Core high-priority architecture achievement {i} cutting queue latency by 40% "
                    "while maintaining full SQLite crash-recovery guarantees.",
                    priority=10,
                ),
                ResumeBullet(
                    f"mid-{i}",
                    f"Secondary platform reliability improvement {i} automating schema migrations "
                    "and adding deterministic regression checks across staging runs.",
                    priority=5,
                ),
                ResumeBullet(
                    f"drop-{i}-a",
                    f"Low-priority maintenance bullet {i}A covering routine documentation updates "
                    "and minor dependency hygiene across internal developer tooling.",
                    priority=2,
                ),
                ResumeBullet(
                    f"drop-{i}-b",
                    f"Lowest-priority maintenance bullet {i}B covering weekly triage notes "
                    "and ad-hoc environment cleanup scripts for local sandboxes.",
                    priority=1,
                ),
            ),
        )
        for i in range(12)
    )
    return ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com", "San Francisco, CA", "github.com/ada"),
        summary=(
            "Principal systems engineer experienced in local Python orchestration, SQLite "
            "durability, and Playwright PDF rendering."
        ),
        experience=entries,
        skills=("Python", "asyncio", "SQLite", "Playwright", "TypeScript"),
    )


async def test_real_chromium_triggers_density_step_down_and_bullet_trimming(tmp_path):
    dense_resume_path = tmp_path / "dense_resume.pdf"
    dense_letter_path = tmp_path / "dense_cover_letter.pdf"
    trimmed_resume_path = tmp_path / "trimmed_resume.pdf"
    impossible_resume_path = tmp_path / "impossible_resume.pdf"

    impossible_resume = ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com",),
        experience=tuple(
            ResumeEntry(
                title=f"Role {i}",
                organization=f"Company {i}",
                period="2020 - 2021",
                bullets=(
                    ResumeBullet(
                        f"only-{i}",
                        "Single mandatory bullet per entry with enough text to wrap onto "
                        "multiple lines when rendered by Chromium across standard Letter width.",
                        priority=10,
                    ),
                ),
            )
            for i in range(35)
        ),
    )

    async with open_headless_chromium() as browser:
        async with browser.pdf_page_session() as session:
            dense_resume_result = await ResumePdfRenderer(session).render(
                _make_dense_step_down_resume(),
                dense_resume_path,
            )

        async with browser.pdf_page_session() as session:
            dense_letter_result = await CoverLetterPdfRenderer(session).render(
                _make_dense_cover_letter(),
                dense_letter_path,
            )

        async with browser.pdf_page_session() as session:
            trimmed_result = await ResumePdfRenderer(session).render(
                _make_trimmable_overflow_resume(),
                trimmed_resume_path,
            )

        async with browser.pdf_page_session() as session:
            with pytest.raises(SinglePageFitError):
                await ResumePdfRenderer(session).render(
                    impossible_resume,
                    impossible_resume_path,
                )

    assert dense_resume_result.page_count == 1
    assert (
        dense_resume_result.density != DensityPreset.COMFORTABLE
        or dense_resume_result.margin_inches < 0.5
    )
    assert dense_resume_result.trimmed_bullet_ids == ()
    dense_resume_bytes = dense_resume_path.read_bytes()
    assert dense_resume_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(dense_resume_bytes)) == 1

    assert dense_letter_result.page_count == 1
    assert (
        dense_letter_result.density != DensityPreset.COMFORTABLE
        or dense_letter_result.margin_inches < 0.5
    )
    dense_letter_bytes = dense_letter_path.read_bytes()
    assert dense_letter_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(dense_letter_bytes)) == 1

    assert trimmed_result.page_count == 1
    assert trimmed_result.density == DensityPreset.TIGHT
    assert trimmed_result.margin_inches == 0.25
    assert len(trimmed_result.trimmed_bullet_ids) > 0
    assert all(bid.startswith("drop-") or bid.startswith("mid-") for bid in trimmed_result.trimmed_bullet_ids)
    for i in range(12):
        assert f"keep-{i}" in trimmed_result.kept_bullet_ids
    trimmed_bytes = trimmed_resume_path.read_bytes()
    assert trimmed_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(trimmed_bytes)) == 1

    assert not impossible_resume_path.exists()


async def test_real_chromium_tailor_application_generates_single_page_tailored_package(
    tmp_path: Path,
) -> None:
    TModel = TypeVar("TModel", bound=BaseModel)

    class _FakeTailorLLM:
        @property
        def model_id(self) -> str:
            return "test:real-pdf-tailor"

        async def generate_json(
            self,
            prompt: str,
            response_model: type[TModel],
            *,
            system_prompt: str | None = None,
        ) -> TModel:
            draft = LLMTailoringResponse(
                summary=(
                    "Backend systems engineer specializing in Python asyncio services, "
                    "SQLite persistence, and Playwright PDF pipelines."
                ),
                selected_bullets=[
                    LLMTailoredBullet(
                        bullet_id="exp-eds-1",
                        text=(
                            "Reduced p99 event ingestion latency by 38% across 10M daily "
                            "records by redesigning asyncio worker batching."
                        ),
                    ),
                    LLMTailoredBullet(
                        bullet_id="exp-nc-1",
                        text=(
                            "Delivered Playwright-backed PDF reporting pipelines serving "
                            "4,500 monthly enterprise exports with 99.95% reliability."
                        ),
                    ),
                ],
                cover_letter_paragraphs=[
                    (
                        "I am excited to apply for the Senior Backend Engineer role at Acme Corp, "
                        "building on my experience with Python asyncio and Playwright PDF pipelines."
                    ),
                    (
                        "At Example Data Systems, I reduced p99 event ingestion latency by 38% "
                        "across 10M daily records."
                    ),
                ],
            )
            return response_model.model_validate(draft.model_dump())

    profile = load_master_profile(Path("master_profile.example.json"))
    app = Application(
        application_id="real-pdf-app-1",
        listing=JobListing(
            job_id="gh-real-1",
            title="Senior Backend Engineer",
            company="Acme Corp",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
            description="Python asyncio and SQLite backend systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
        ),
        status=ApplicationStatus.TAILORING,
        match_assessment=MatchAssessment(
            fit_score=0.91,
            top_bullet_ids=("exp-eds-1", "exp-nc-1"),
            matching_highlights=("asyncio", "Playwright"),
        ).to_dict(),
    )

    result = await tailor_application(
        app,
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=_FakeTailorLLM(),
        browser_session=None,
    )

    assert result.next_status == ApplicationStatus.AWAITING_APPROVAL
    assert isinstance(result.payload, TailoredPackage)
    pkg = result.payload
    assert pkg.provenance_report.passed is True
    assert pkg.kept_bullet_ids == ("exp-eds-1", "exp-nc-1")

    resume_bytes = pkg.resume_pdf_path.read_bytes()
    cover_bytes = pkg.cover_letter_pdf_path.read_bytes()
    assert resume_bytes.startswith(b"%PDF-")
    assert cover_bytes.startswith(b"%PDF-")
    assert len(_PDF_PAGE_RE.findall(resume_bytes)) == 1
    assert len(_PDF_PAGE_RE.findall(cover_bytes)) == 1
    assert "Acme Corp" in pkg.cover_letter_txt_path.read_text(encoding="utf-8")
    package_json = json.loads(pkg.package_json_path.read_text(encoding="utf-8"))
    assert package_json["provenance_report"]["passed"] is True

