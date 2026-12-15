"""Tests for Stage.TAILORING, Provenance Checker, and 1-page PDF Tailored Package."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
import pytest

from jobbot import (
    Application,
    ApplicationStatus,
    AuditEvent,
    AutoApproveConfig,
    DurableJobQueue,
    JobListing,
    LLMTailoredBullet,
    LLMTailoringResponse,
    MatchAssessment,
    PageSize,
    PipelineRuntime,
    ProvenanceReport,
    ProviderError,
    SinglePageFitError,
    Stage,
    TailoredPackage,
    build_tailoring_handler,
    check_provenance,
    load_master_profile,
    tailor_application,
)

TModel = TypeVar("TModel", bound=BaseModel)


def _fake_pdf_bytes(page_count: int) -> bytes:
    pages = "\n".join(f"% page {i + 1}\n<< /Type /Page >>" for i in range(page_count))
    return f"%PDF-1.4\n<< /Type /Pages /Count {page_count} >>\n{pages}\n%%EOF\n".encode("ascii")


def _extract_body_font_size_pt(html: str) -> float:
    match = re.search(r"body\s*\{[^}]*font-size:\s*([0-9.]+)pt", html, re.DOTALL)
    return float(match.group(1)) if match else 10.5


class _FakePdfPageSession:
    def __init__(self, *, base_height_px: float = 420.0, px_per_bullet: float = 35.0) -> None:
        self.base_height_px = base_height_px
        self.px_per_bullet = px_per_bullet
        self.rendered_htmls: list[str] = []
        self.last_html: str = ""

    async def set_content(self, html: str) -> None:
        self.last_html = html
        self.rendered_htmls.append(html)

    async def measure_content_height(self) -> float:
        font_pt = _extract_body_font_size_pt(self.last_html)
        bullets = len(re.findall(r"<li\b", self.last_html))
        paragraphs = len(re.findall(r"<p\b", self.last_html))
        scale = font_pt / 10.5
        return (self.base_height_px + bullets * self.px_per_bullet + paragraphs * 28.0) * scale

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
        page_height_px = (11.0 if page_size == PageSize.LETTER else 11.69) * 96.0
        printable_height = page_height_px - (2.0 * margin_inches * 96.0)
        measured = await self.measure_content_height()
        return _fake_pdf_bytes(1 if measured <= printable_height else 2)


class _FakeBrowserSession:
    def __init__(
        self,
        *,
        resume_session: _FakePdfPageSession | None = None,
        cover_letter_session: _FakePdfPageSession | None = None,
    ) -> None:
        self.resume_session = resume_session or _FakePdfPageSession()
        self.cover_letter_session = cover_letter_session or _FakePdfPageSession()
        self.sessions_opened = 0

    @asynccontextmanager
    async def pdf_page_session(self) -> AsyncIterator[_FakePdfPageSession]:
        self.sessions_opened += 1
        session = self.resume_session if self.sessions_opened % 2 == 1 else self.cover_letter_session
        yield session


class _SpyLLMClient:
    def __init__(
        self,
        responses: list[BaseModel] | None = None,
        responder: Callable[[str, int], BaseModel] | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._responder = responder
        self.calls: list[tuple[str, type[BaseModel], str | None]] = []

    @property
    def model_id(self) -> str:
        return "test:tailor-llm"

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        idx = len(self.calls)
        self.calls.append((prompt, response_model, system_prompt))
        if self._responder is not None:
            payload = self._responder(prompt, idx)
        else:
            payload = self._responses[idx]
        return response_model.model_validate(payload.model_dump())


def _sample_listing() -> JobListing:
    return JobListing(
        job_id="gh-101",
        title="Senior Backend Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/101",
        description="Build reliable Python 3.11 asyncio pipelines and SQLite services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="remote",
        location="Remote",
        salary_min=180000,
        salary_max=220000,
    )


def test_check_provenance_accepts_grounded_adaptation_and_rejects_violations() -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()

    grounded_draft = LLMTailoringResponse(
        summary=(
            "Backend engineer specializing in Python asyncio services and deterministic SQLite queues."
        ),
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text=(
                    "Cut p99 ingestion latency by 38% across 10M daily events "
                    "through redesigned asyncio batching."
                ),
            ),
            LLMTailoredBullet(
                bullet_id="exp-eds-2",
                text="Implemented schema migration and crash-recovery checks for local SQLite queues.",
            ),
        ],
        cover_letter_paragraphs=[
            (
                "I am excited to apply for the Senior Backend Engineer role at Acme Corp, "
                "where Python asyncio services align directly with my work."
            ),
            (
                "At Example Data Systems, I reduced p99 ingestion latency by 38% across 10M "
                "daily records while eliminating duplicate queue execution."
            ),
        ],
    )

    passing_report = check_provenance(grounded_draft, profile, listing)
    assert passing_report == ProvenanceReport(
        passed=True,
        violations=(),
        fallback_bullet_ids=(),
        retries=0,
        used_fallback=False,
    )

    ungrounded_draft = LLMTailoringResponse(
        summary="Backend engineer with 15 years leading distributed teams.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="hallucinated-9",
                text="Scaled APIs to 5M requests/sec.",
            ),
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% via asyncio batching.",
            ),
            LLMTailoredBullet(
                bullet_id="exp-eds-2",
                text="Built deterministic schema migration cutting errors by 75%.",
            ),
        ],
        cover_letter_paragraphs=[
            "I boosted company revenue by 999% in my previous role.",
        ],
    )

    failing_report = check_provenance(ungrounded_draft, profile, listing)
    assert failing_report.passed is False
    joined = "\n".join(failing_report.violations)
    assert "hallucinated-9" in joined
    assert "exp-eds-1" in joined
    assert "10M" in joined
    assert "exp-eds-2" in joined
    assert "75%" in joined
    assert "summary" in joined
    assert "15" in joined
    assert "cover_letter" in joined
    assert "999%" in joined


async def test_tailor_application_retries_once_with_violation_feedback_when_provenance_fails(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()
    app = Application(
        application_id="app-retry-1",
        listing=listing,
        status=ApplicationStatus.TAILORING,
    )
    bad_first_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services and SQLite.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% via asyncio batching.",
            ),
        ],
        cover_letter_paragraphs=[
            "I am excited to apply for the Senior Backend Engineer role at Acme Corp.",
        ],
    )
    fixed_second_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services and SQLite.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records via asyncio batching.",
            ),
        ],
        cover_letter_paragraphs=[
            "I am excited to apply for the Senior Backend Engineer role at Acme Corp.",
        ],
    )
    llm_client = _SpyLLMClient(responses=[bad_first_draft, fixed_second_draft])
    browser_session = _FakeBrowserSession()
    artifacts_dir = tmp_path / "artifacts"

    result = await tailor_application(
        app,
        profile=profile,
        artifacts_dir=artifacts_dir,
        llm_client=llm_client,
        browser_session=browser_session,
    )

    assert len(llm_client.calls) == 2
    retry_prompt = llm_client.calls[1][0]
    assert "exp-eds-1" in retry_prompt
    assert "10M" in retry_prompt

    assert result.next_status == ApplicationStatus.AWAITING_APPROVAL
    assert isinstance(result.payload, TailoredPackage)
    pkg = result.payload
    assert pkg.provenance_report == ProvenanceReport(
        passed=True,
        violations=(),
        fallback_bullet_ids=(),
        retries=1,
        used_fallback=False,
    )
    assert pkg.kept_bullet_ids == ("exp-eds-1",)
    assert pkg.trimmed_bullet_ids == ()
    assert pkg.resume_pdf_path.is_file()
    assert pkg.cover_letter_pdf_path.is_file()
    assert pkg.cover_letter_txt_path.is_file()
    assert pkg.package_json_path.is_file()


async def test_tailor_application_falls_back_to_canonical_verified_bullets_after_second_failure(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()
    app = Application(
        application_id="app-fallback-1",
        listing=listing,
        status=ApplicationStatus.TAILORING,
    )
    ungrounded_draft = LLMTailoringResponse(
        summary="Principal engineer with 15 years of experience.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="hallucinated-9",
                text="Scaled APIs to 5M requests/sec.",
            ),
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% via asyncio batching.",
            ),
            LLMTailoredBullet(
                bullet_id="exp-eds-2",
                text="Built SQLite queue checks reducing errors by 75%.",
            ),
        ],
        cover_letter_paragraphs=[
            "I boosted company revenue by 999% at my previous job.",
        ],
    )
    llm_client = _SpyLLMClient(responses=[ungrounded_draft, ungrounded_draft])
    browser_session = _FakeBrowserSession()
    artifacts_dir = tmp_path / "artifacts"

    result = await tailor_application(
        app,
        profile=profile,
        artifacts_dir=artifacts_dir,
        llm_client=llm_client,
        browser_session=browser_session,
    )

    assert len(llm_client.calls) == 2
    assert result.next_status == ApplicationStatus.AWAITING_APPROVAL
    assert isinstance(result.payload, TailoredPackage)
    pkg = result.payload
    assert pkg.provenance_report.passed is False
    assert pkg.provenance_report.used_fallback is True
    assert pkg.provenance_report.retries == 1
    assert pkg.provenance_report.fallback_bullet_ids == ("exp-eds-1", "exp-eds-2")
    assert pkg.kept_bullet_ids == ("exp-eds-1", "exp-eds-2")

    cover_letter_text = pkg.cover_letter_txt_path.read_text(encoding="utf-8")
    assert "999%" not in cover_letter_text
    assert "Acme Corp" in cover_letter_text

    package_data = json.loads(pkg.package_json_path.read_text(encoding="utf-8"))
    assert package_data["provenance_report"]["used_fallback"] is True
    assert package_data["kept_bullet_ids"] == ["exp-eds-1", "exp-eds-2"]
    assert "10M" in json.dumps(package_data)
    assert "15 years" not in json.dumps(package_data)


async def test_tailor_application_uses_match_assessment_preserves_priorities_and_trims_overflow_once(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()
    app = Application(
        application_id="app-trim-1",
        listing=listing,
        status=ApplicationStatus.TAILORING,
        match_assessment=MatchAssessment(
            embedding_similarity=0.88,
            top_bullet_ids=("exp-eds-1", "proj-lq-1"),
            fit_score=0.91,
            missing_must_haves=("Go",),
            matching_highlights=("asyncio", "SQLite"),
        ).to_dict(),
    )
    draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services and SQLite.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
            LLMTailoredBullet(
                bullet_id="proj-lq-1",
                text="Implemented atomic claim-next queries sustaining 1,200 jobs/sec locally.",
            ),
            LLMTailoredBullet(
                bullet_id="edu-su-1",
                text="Completed senior capstone on deterministic static analysis for build pipelines.",
            ),
        ],
        cover_letter_paragraphs=[
            "I am excited to apply for the Senior Backend Engineer role at Acme Corp.",
            "My experience with Python asyncio services and SQLite aligns closely.",
            "I look forward to discussing how I can contribute to Acme Corp.",
        ],
    )
    llm_client = _SpyLLMClient(responses=[draft])
    resume_session = _FakePdfPageSession(base_height_px=920.0, px_per_bullet=85.0)
    cover_session = _FakePdfPageSession(base_height_px=1050.0, px_per_bullet=35.0)
    browser_session = _FakeBrowserSession(
        resume_session=resume_session,
        cover_letter_session=cover_session,
    )

    result = await tailor_application(
        app,
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=llm_client,
        browser_session=browser_session,
    )

    prompt = llm_client.calls[0][0]
    assert "0.91" in prompt
    assert "exp-eds-1" in prompt
    assert "proj-lq-1" in prompt
    assert "asyncio" in prompt
    assert "Go" in prompt

    assert isinstance(result.payload, TailoredPackage)
    pkg = result.payload
    assert pkg.kept_bullet_ids == ("exp-eds-1", "proj-lq-1")
    assert pkg.trimmed_bullet_ids == ("edu-su-1",)
    assert pkg.resume_pdf_path.is_file()
    assert pkg.cover_letter_pdf_path.is_file()
    assert "edu-su-1" not in resume_session.last_html
    assert "Summary" not in resume_session.last_html
    assert "I look forward to discussing" not in pkg.cover_letter_txt_path.read_text(encoding="utf-8")


async def test_tailor_application_propagates_single_page_fit_error_after_single_trim_fails(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()
    app = Application(
        application_id="app-overflow-fail",
        listing=listing,
        status=ApplicationStatus.TAILORING,
    )
    draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
            LLMTailoredBullet(
                bullet_id="edu-su-1",
                text="Completed senior capstone on deterministic static analysis for build pipelines.",
            ),
        ],
        cover_letter_paragraphs=["I am excited to apply for Senior Backend Engineer at Acme Corp."],
    )
    llm_client = _SpyLLMClient(responses=[draft])
    browser_session = _FakeBrowserSession(
        resume_session=_FakePdfPageSession(base_height_px=2000.0),
    )

    with pytest.raises(SinglePageFitError):
        await tailor_application(
            app,
            profile=profile,
            artifacts_dir=tmp_path / "artifacts",
            llm_client=llm_client,
            browser_session=browser_session,
        )

    assert not (tmp_path / "artifacts" / "app-overflow-fail" / "package.json").exists()


async def test_tailor_application_auto_approval_gates_on_allowlist_fit_score_and_zero_fallbacks(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    grounded_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
        ],
        cover_letter_paragraphs=["I am excited to apply for Senior Backend Engineer at Acme Corp."],
    )
    fallback_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% via asyncio.",
            ),
        ],
        cover_letter_paragraphs=["I am excited to apply for Senior Backend Engineer at Acme Corp."],
    )
    trusted_cfg = AutoApproveConfig(
        enabled=True,
        allowed_ats=("greenhouse",),
        allowed_companies=("Acme Corp",),
        min_fit_score=0.85,
    )

    def _app(
        app_id: str,
        *,
        source: str = "greenhouse",
        company: str = "Acme Corp",
        apply_url: str = "https://boards.greenhouse.io/acme/jobs/101",
        fit_score: float | None = 0.90,
    ) -> Application:
        listing = JobListing(
            job_id=app_id,
            title="Senior Backend Engineer",
            company=company,
            apply_url=apply_url,
            description="Build reliable Python asyncio pipelines.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source=source,
        )
        assessment = (
            MatchAssessment(fit_score=fit_score, top_bullet_ids=("exp-eds-1",)).to_dict()
            if fit_score is not None
            else None
        )
        return Application(
            application_id=app_id,
            listing=listing,
            status=ApplicationStatus.TAILORING,
            match_assessment=assessment,
        )

    blocked_cases = [
        (_app("disabled"), AutoApproveConfig(enabled=False), [grounded_draft]),
        (
            _app(
                "wrong-ats",
                source="lever",
                apply_url="https://jobs.lever.co/acme/101",
            ),
            trusted_cfg,
            [grounded_draft],
        ),
        (_app("wrong-company", company="Other Corp"), trusted_cfg, [grounded_draft]),
        (_app("low-score", fit_score=0.84), trusted_cfg, [grounded_draft]),
        (_app("no-match", fit_score=None), trusted_cfg, [grounded_draft]),
        (_app("with-fallback", fit_score=0.95), trusted_cfg, [fallback_draft, fallback_draft]),
    ]
    for app, cfg, responses in blocked_cases:
        res = await tailor_application(
            app,
            profile=profile,
            artifacts_dir=tmp_path / "artifacts",
            llm_client=_SpyLLMClient(responses=responses),
            auto_approve=cfg,
            browser_session=_FakeBrowserSession(),
        )
        assert res.next_status == ApplicationStatus.AWAITING_APPROVAL, app.application_id
        assert isinstance(res.payload, TailoredPackage)
        assert res.payload.auto_approved is False
        assert res.payload.auto_approved_reason is None
        assert res.audit_detail is None

    async with DurableJobQueue(tmp_path / "queue.sqlite3") as queue:
        enqueued = await queue.enqueue_listing(_sample_listing())
        claimed = await queue.claim_next(Stage.MATCHING, "match-1")
        assert claimed is not None
        await queue.complete_stage(
            claimed.application_id,
            Stage.MATCHING,
            ApplicationStatus.PENDING_TAILORING,
            payload=MatchAssessment(fit_score=0.92, top_bullet_ids=("exp-eds-1",)),
        )
        tailoring_app = await queue.claim_next(Stage.TAILORING, "tailor-1")
        assert tailoring_app is not None

        approved_result = await tailor_application(
            tailoring_app,
            profile=profile,
            artifacts_dir=tmp_path / "artifacts",
            llm_client=_SpyLLMClient(responses=[grounded_draft]),
            auto_approve=trusted_cfg,
            browser_session=_FakeBrowserSession(),
        )
        assert approved_result.next_status == ApplicationStatus.PENDING_SUBMISSION
        assert approved_result.audit_detail == "auto_approved"
        assert isinstance(approved_result.payload, TailoredPackage)
        assert approved_result.payload.auto_approved is True
        assert approved_result.payload.auto_approved_reason is not None

        persisted = await queue.complete_stage(
            tailoring_app.application_id,
            Stage.TAILORING,
            approved_result.next_status,
            payload=approved_result.payload,
            detail=approved_result.audit_detail,
        )

    assert persisted.status == ApplicationStatus.PENDING_SUBMISSION
    assert (
        AuditEvent(
            stage=Stage.TAILORING,
            status=ApplicationStatus.PENDING_SUBMISSION,
            detail="auto_approved",
        )
        in persisted.audit_history
    )


async def test_build_tailoring_handler_runs_mixed_batch_via_pipeline_runtime(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    artifacts_dir = tmp_path / "artifacts"
    auto_approve = AutoApproveConfig(
        enabled=True,
        allowed_ats=("greenhouse",),
        allowed_companies=("Acme Corp",),
        min_fit_score=0.85,
    )

    grounded_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
        ],
        cover_letter_paragraphs=["I am excited to apply for Senior Backend Engineer."],
    )

    def _responder(prompt: str, call_idx: int) -> LLMTailoringResponse:
        if "ProviderFail Corp" in prompt:
            raise ProviderError("Tailoring LLM timeout")
        return grounded_draft

    class _ConditionalBrowserSession:
        def __init__(self) -> None:
            self.sessions_opened = 0

        @asynccontextmanager
        async def pdf_page_session(self) -> AsyncIterator[_FakePdfPageSession]:
            self.sessions_opened += 1
            # Every 5th/6th session (3rd app's resume) simulates unrecoverable overflow
            if self.sessions_opened == 5:
                yield _FakePdfPageSession(base_height_px=2000.0)
            else:
                yield _FakePdfPageSession()

    browser_session = _ConditionalBrowserSession()
    llm_client = _SpyLLMClient(responder=_responder)

    async with DurableJobQueue(tmp_path / "runtime.sqlite3") as queue:
        listings = [
            (
                JobListing(
                    job_id="beta-1",
                    title="Backend Engineer",
                    company="Beta Labs",
                    apply_url="https://jobs.lever.co/beta/1",
                    description="Python services.",
                    posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                    source="lever",
                ),
                0.80,
            ),
            (
                JobListing(
                    job_id="acme-2",
                    title="Staff Backend Engineer",
                    company="Acme Corp",
                    apply_url="https://boards.greenhouse.io/acme/jobs/2",
                    description="Python asyncio services.",
                    posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                    source="greenhouse",
                ),
                0.92,
            ),
            (
                JobListing(
                    job_id="overflow-3",
                    title="Platform Engineer",
                    company="Overflow Inc",
                    apply_url="https://jobs.ashbyhq.com/overflow/3",
                    description="Distributed platforms.",
                    posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                    source="ashby",
                ),
                0.88,
            ),
            (
                JobListing(
                    job_id="fail-4",
                    title="Systems Engineer",
                    company="ProviderFail Corp",
                    apply_url="https://jobs.ashbyhq.com/providerfail/4",
                    description="Systems work.",
                    posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                    source="ashby",
                ),
                0.90,
            ),
        ]
        app_ids: list[str] = []
        for listing, score in listings:
            enqueued = await queue.enqueue_listing(listing)
            app_id = enqueued.application.application_id
            app_ids.append(app_id)
            claimed = await queue.claim_next(Stage.MATCHING, "match-1")
            assert claimed is not None
            await queue.complete_stage(
                claimed.application_id,
                Stage.MATCHING,
                ApplicationStatus.PENDING_TAILORING,
                payload=MatchAssessment(fit_score=score, top_bullet_ids=("exp-eds-1",)),
            )

        handler = build_tailoring_handler(
            profile=profile,
            artifacts_dir=artifacts_dir,
            llm_client=llm_client,
            auto_approve=auto_approve,
            browser_session=browser_session,
        )
        runtime = PipelineRuntime(queue=queue, handlers={Stage.TAILORING: handler})
        await runtime.run_until_idle()

        app_standard = await queue.get_application(app_ids[0])
        app_auto = await queue.get_application(app_ids[1])
        app_overflow = await queue.get_application(app_ids[2])
        app_provider_err = await queue.get_application(app_ids[3])

    assert app_standard.status == ApplicationStatus.AWAITING_APPROVAL
    std_pkg = app_standard.get_tailored_package()
    assert std_pkg is not None
    assert std_pkg.auto_approved is False
    assert std_pkg.resume_pdf_path.is_file()

    assert app_auto.status == ApplicationStatus.PENDING_SUBMISSION
    auto_pkg = app_auto.get_tailored_package()
    assert auto_pkg is not None
    assert auto_pkg.auto_approved is True
    assert (
        AuditEvent(
            stage=Stage.TAILORING,
            status=ApplicationStatus.PENDING_SUBMISSION,
            detail="auto_approved",
        )
        in app_auto.audit_history
    )

    assert app_overflow.status == ApplicationStatus.FAILED
    assert app_overflow.error is not None
    assert "single page" in app_overflow.error.lower()

    assert app_provider_err.status == ApplicationStatus.FAILED
    assert app_provider_err.error == "Tailoring LLM timeout"


async def test_tailor_application_includes_json_schema_keys_in_llm_prompt(tmp_path: Path) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-tailor-schema",
        title="Backend Engineer",
        company="GoodCo",
        apply_url="https://boards.greenhouse.io/goodco/jobs/2",
        description="Build distributed services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    app = Application(
        application_id="app-tailor-schema",
        listing=listing,
        status=ApplicationStatus.TAILORING,
    )
    first_bullet = profile.experience[0].bullets[0]
    llm_client = _SpyLLMClient(
        responses=[
            LLMTailoringResponse(
                summary="Experienced backend engineer.",
                selected_bullets=[LLMTailoredBullet(bullet_id=first_bullet.bullet_id, text=first_bullet.text)],
                cover_letter_paragraphs=["Dear GoodCo team, I look forward to contributing."],
            )
        ]
    )
    browser_session = _FakeBrowserSession()
    await tailor_application(
        app,
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=llm_client,
        browser_session=browser_session,
    )
    assert len(llm_client.calls) == 1
    prompt, _, _ = llm_client.calls[0]
    for key in ("summary", "selected_bullets", "bullet_id", "cover_letter_paragraphs"):
        assert key in prompt


def test_check_provenance_enforces_candidate_only_cover_numbers_and_exact_metric_tokens() -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()  # contains 3.11 and salary_min=180000

    # Listing-only numbers (3.11) must NOT be accepted in the cover letter.
    listing_num_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
        ],
        cover_letter_paragraphs=[
            "I am excited to build Python 3.11 pipelines at Acme Corp.",
        ],
    )
    listing_num_report = check_provenance(listing_num_draft, profile, listing)
    assert listing_num_report.passed is False
    assert any("3.11" in v for v in listing_num_report.violations)

    # Substring metric spoofs (138% containing '38%', 10MB containing '10M') must fail exact metric check.
    spoofed_metric_draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 138% across 10MB daily records.",
            ),
        ],
        cover_letter_paragraphs=["Excited to apply for Senior Backend Engineer at Acme Corp."],
    )
    spoof_report = check_provenance(spoofed_metric_draft, profile, listing)
    assert spoof_report.passed is False
    assert any("38%" in v for v in spoof_report.violations)
    assert any("10M" in v for v in spoof_report.violations)


async def test_tailor_application_uses_strict_ats_host_and_gh_jid_for_auto_approve(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    trusted_cfg = AutoApproveConfig(
        enabled=True,
        allowed_ats=("greenhouse",),
        allowed_companies=(),
        min_fit_score=0.85,
    )
    draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
        ],
        cover_letter_paragraphs=["I am excited to apply for Senior Backend Engineer."],
    )

    def _make_app(app_id: str, apply_url: str) -> Application:
        return Application(
            application_id=app_id,
            listing=JobListing(
                job_id=app_id,
                title="Senior Backend Engineer",
                company="CustomCo",
                apply_url=apply_url,
                description="Python asyncio backend.",
                posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                source="rss",
            ),
            status=ApplicationStatus.TAILORING,
            match_assessment=MatchAssessment(fit_score=0.92, top_bullet_ids=("exp-eds-1",)).to_dict(),
        )

    spoofed = await tailor_application(
        _make_app("spoof-host", "https://evil-greenhouse.io/jobs/1"),
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=_SpyLLMClient(responses=[draft]),
        auto_approve=trusted_cfg,
        browser_session=_FakeBrowserSession(),
    )
    assert spoofed.next_status == ApplicationStatus.AWAITING_APPROVAL
    assert isinstance(spoofed.payload, TailoredPackage)
    assert spoofed.payload.auto_approved is False

    embedded_gh = await tailor_application(
        _make_app("embedded-gh", "https://careers.customco.com/roles?gh_jid=4242"),
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=_SpyLLMClient(responses=[draft]),
        auto_approve=trusted_cfg,
        browser_session=_FakeBrowserSession(),
    )
    assert embedded_gh.next_status == ApplicationStatus.PENDING_SUBMISSION
    assert isinstance(embedded_gh.payload, TailoredPackage)
    assert embedded_gh.payload.auto_approved is True


async def test_tailor_application_iteratively_trims_multi_pass_resume_and_cover_letter_overflow(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = _sample_listing()
    app = Application(
        application_id="app-multi-trim",
        listing=listing,
        status=ApplicationStatus.TAILORING,
    )
    draft = LLMTailoringResponse(
        summary="Backend engineer focused on Python asyncio services and SQLite.",
        selected_bullets=[
            LLMTailoredBullet(
                bullet_id="exp-eds-1",
                text="Reduced p99 event ingestion latency by 38% across 10M daily records.",
            ),
            LLMTailoredBullet(
                bullet_id="proj-lq-1",
                text="Implemented atomic claim-next queries sustaining 1,200 jobs/sec locally.",
            ),
            LLMTailoredBullet(
                bullet_id="edu-su-1",
                text="Completed senior capstone on deterministic static analysis for build pipelines.",
            ),
        ],
        cover_letter_paragraphs=[
            "Paragraph one introduces interest in Senior Backend Engineer at Acme Corp.",
            "Paragraph two highlights Python asyncio and SQLite delivery experience.",
            "Paragraph three expresses enthusiasm to join the engineering team.",
        ],
    )
    # 3 bullets + summary (<p>) + skills (<p>) -> needs TWO resume trim passes:
    # pass 1 drops summary + edu-su-1 (2 bullets remain: 840 + 160 + 28 = 1028 -> *8.75/10.5 = 856.7 <= 1008?
    # Let's size base_height_px so 3 bullets overflow, 2 bullets overflow, 1 bullet fits!)
    # At TIGHT 0.25in margin, printable_height = 1008px.
    # 2 bullets + 1 <p> (skills): (1090 + 2*85 + 28) * (8.75/10.5) = 1073.3px > 1008px (still overflows!)
    # 1 bullet + 1 <p> (skills): (1090 + 1*85 + 28) * (8.75/10.5) = 1002.5px <= 1008px (fits on pass 2!)
    resume_session = _FakePdfPageSession(base_height_px=1090.0, px_per_bullet=85.0)
    # Cover letter: salutation + closing + signature = 3 <p>, plus 3 body <p> = 6 <p>.
    # Pass 0 (3 body p, 6 <p>): (1040 + 6*28) * (8.75/10.5) = 1006.67... let's use 1055:
    # Pass 0 (6 <p>): (1055 + 168) * 8.75/10.5 = 1019.17px > 1008px (overflows)
    # Pass 1 (5 <p>, 2 body paragraphs kept): (1055 + 140) * 8.75/10.5 = 995.83px <= 1008px (fits with 2 paragraphs!)
    cover_session = _FakePdfPageSession(base_height_px=1055.0, px_per_bullet=0.0)
    browser_session = _FakeBrowserSession(
        resume_session=resume_session,
        cover_letter_session=cover_session,
    )

    result = await tailor_application(
        app,
        profile=profile,
        artifacts_dir=tmp_path / "artifacts",
        llm_client=_SpyLLMClient(responses=[draft]),
        browser_session=browser_session,
    )

    assert isinstance(result.payload, TailoredPackage)
    assert result.payload.kept_bullet_ids == ("exp-eds-1",)
    assert result.payload.trimmed_bullet_ids == ("edu-su-1", "proj-lq-1")
    cover_text = result.payload.cover_letter_txt_path.read_text(encoding="utf-8")
    assert "Paragraph one" in cover_text
    assert "Paragraph two" in cover_text
    assert "Paragraph three" not in cover_text
