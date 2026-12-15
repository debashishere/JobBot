"""Tests for sandbox evaluation harness, metrics aggregation, and `jobbot eval`."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import AsyncIterator, TypeVar

from pydantic import BaseModel
import pytest

from typer.testing import CliRunner

from jobbot import (
    ApplicationStatus,
    ApprovalDecision,
    ATSSubmissionResult,
    ATSSubmissionStatus,
    ATSSubmitterRegistry,
    DurableJobQueue,
    EmbeddingStore,
    JobBotConfig,
    JobListing,
    LLMMatchResponse,
    LLMTailoredBullet,
    LLMTailoringResponse,
    PageSize,
    SubmissionMode,
    SubmissionRequest,
    load_config,
    load_master_profile,
)
from jobbot.cli import app
from jobbot.evaluation import (
    EvaluationReport,
    evaluate_from_config,
    format_evaluation_report,
    run_evaluation,
)
from jobbot.pdf import verify_single_page_pdf


TModel = TypeVar("TModel", bound=BaseModel)
REPO_ROOT = Path(__file__).resolve().parent.parent


def _fake_pdf_bytes(page_count: int = 1) -> bytes:
    pages = "\n".join(f"% page {i + 1}\n<< /Type /Page >>" for i in range(page_count))
    return f"%PDF-1.4\n<< /Type /Pages /Count {page_count} >>\n{pages}\n%%EOF\n".encode("ascii")


class _StubPdfPageSession:
    def __init__(self, *, overflow_titles: set[str] | None = None) -> None:
        self._last_html = ""
        self._overflow_titles = overflow_titles or set()

    async def set_content(self, html: str) -> None:
        self._last_html = html

    async def measure_content_height(self) -> float:
        for marker in self._overflow_titles:
            if marker in self._last_html:
                return 9999.0
        bullets = len(re.findall(r"<li\b", self._last_html))
        return 300.0 + bullets * 25.0

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
        for marker in self._overflow_titles:
            if marker in self._last_html:
                return _fake_pdf_bytes(2)
        return _fake_pdf_bytes(1)


class _StubBrowserSession:
    def __init__(self, *, overflow_titles: set[str] | None = None) -> None:
        self._overflow_titles = overflow_titles or set()

    @asynccontextmanager
    async def pdf_page_session(self) -> AsyncIterator[_StubPdfPageSession]:
        yield _StubPdfPageSession(overflow_titles=self._overflow_titles)


class _StubJobSource:
    def __init__(self, listings: list[JobListing], *, name: str = "greenhouse:eval") -> None:
        self.source_name = name
        self.source_type = "greenhouse"
        self._listings = listings

    async def fetch_listings(self) -> list[JobListing]:
        return list(self._listings)


class _StubEmbeddingProvider:
    model_id = "stub-embed:v1"

    async def embed_text(self, text: str) -> tuple[float, ...]:
        lowered = text.lower()
        if any(tok in lowered for tok in ("python", "asyncio", "sqlite", "backend", "playwright")):
            return (1.0, 0.0, 0.0)
        return (0.0, 1.0, 0.0)

    async def embed_batch(self, texts: list[str]) -> list[tuple[float, ...]]:
        return [await self.embed_text(text) for text in texts]


class _StubMatchingLLM:
    model_id = "stub-llm:match"

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        if "LowFitCo" in prompt:
            payload = LLMMatchResponse(
                fit_score=0.35,
                missing_must_haves=["Go"],
                matching_highlights=[],
            )
        else:
            payload = LLMMatchResponse(
                fit_score=0.92,
                missing_must_haves=[],
                matching_highlights=["Python asyncio services", "SQLite reliability"],
            )
        return response_model.model_validate(payload.model_dump())


class _StubTailoringLLM:
    model_id = "stub-llm:tailor"

    def __init__(self, valid_bullet_ids: list[str]) -> None:
        self._valid_bullet_ids = valid_bullet_ids

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        # FallbackCo keeps introducing an unverified metric even on retry -> triggers canonical fallback.
        if "FallbackCo" in prompt:
            payload = LLMTailoringResponse(
                summary="Engineer with Python asyncio and SQLite experience.",
                selected_bullets=[
                    LLMTailoredBullet(
                        bullet_id=self._valid_bullet_ids[0],
                        text="Improved latency by 999% with unverified metric.",
                    )
                ],
                cover_letter_paragraphs=[
                    "Applying to FallbackCo for the Senior Backend Engineer role.",
                ],
            )
            return response_model.model_validate(payload.model_dump())

        payload = LLMTailoringResponse(
            summary="Backend engineer focused on Python asyncio and SQLite pipelines.",
            selected_bullets=[
                LLMTailoredBullet(
                    bullet_id=self._valid_bullet_ids[0],
                    text="Reduced p99 event ingestion latency by 38% across 10M daily records by redesigning asyncio worker batching.",
                ),
            ],
            cover_letter_paragraphs=[
                "I am excited to apply for this backend engineering role.",
            ],
        )
        return response_model.model_validate(payload.model_dump())


def test_verify_single_page_pdf_validates_headers_and_page_count(tmp_path: Path) -> None:
    one_page = tmp_path / "one.pdf"
    one_page.write_bytes(_fake_pdf_bytes(1))
    two_page = tmp_path / "two.pdf"
    two_page.write_bytes(_fake_pdf_bytes(2))
    not_pdf = tmp_path / "bad.pdf"
    not_pdf.write_text("not a pdf", encoding="utf-8")

    assert verify_single_page_pdf(one_page) is True
    assert verify_single_page_pdf(two_page) is False
    assert verify_single_page_pdf(not_pdf) is False
    assert verify_single_page_pdf(tmp_path / "missing.pdf") is False


async def test_run_evaluation_tracks_latencies_calls_filters_provenance_and_pdf_rates(
    tmp_path: Path,
) -> None:
    sandbox_dir = tmp_path / "sandbox"
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(
        (REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    config: JobBotConfig = load_config(config_file, sandbox_dir=sandbox_dir)
    profile = load_master_profile(REPO_ROOT / "master_profile.example.json")
    bullet_ids = [
        b.bullet_id
        for sec in (profile.experience, profile.projects, profile.education)
        for entry in sec
        for b in entry.bullets
    ]

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    listings = [
        # 1. Hard constraint rejection: excluded_company + excluded_title_keyword
        JobListing(
            job_id="hc-1",
            title="Senior Backend Engineering Manager",
            company="Example Excluded Corp",
            apply_url="https://boards.greenhouse.io/excluded/jobs/1",
            description="Python asyncio role",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        # 2. Hard constraint rejection: min_base_salary
        JobListing(
            job_id="hc-2",
            title="Backend Engineer",
            company="UnderpaidCo",
            apply_url="https://boards.greenhouse.io/underpaid/jobs/2",
            description="Python asyncio role",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
            salary_min=100000,
            salary_max=120000,
        ),
        # 3. Embedding pre-filter reject
        JobListing(
            job_id="emb-skip",
            title="Senior Software Engineer",
            company="CobolCo",
            apply_url="https://boards.greenhouse.io/cobol/jobs/3",
            description="COBOL mainframe batch payroll systems.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        # 4. LLM low fit score skip
        JobListing(
            job_id="fit-skip",
            title="Backend Engineer",
            company="LowFitCo",
            apply_url="https://boards.greenhouse.io/lowfit/jobs/4",
            description="Python services in Go stack.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        # 5. Passes matching, passes tailoring cleanly (1-page PDF)
        JobListing(
            job_id="pass-clean",
            title="Senior Software Engineer",
            company="CleanCo",
            apply_url="https://boards.greenhouse.io/clean/jobs/5",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        # 6. Passes matching, triggers Provenance retry + canonical fallback (2 tailoring LLM calls, valid 1-page PDF)
        JobListing(
            job_id="pass-fallback",
            title="Backend Engineer",
            company="FallbackCo",
            apply_url="https://boards.greenhouse.io/fallback/jobs/6",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        # 7. Passes matching, fails 1-page PDF rendering (SinglePageFitError -> FAILED)
        JobListing(
            job_id="pdf-fail",
            title="Platform Engineer",
            company="OverflowPDFCo",
            apply_url="https://boards.greenhouse.io/overflow/jobs/7",
            description="Python asyncio SQLite platform services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
    ]

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        report = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_StubEmbeddingProvider(),
            matching_llm_client=_StubMatchingLLM(),
            tailoring_llm_client=_StubTailoringLLM(bullet_ids),
            sources=[_StubJobSource(listings)],
            browser_session=_StubBrowserSession(overflow_titles={"OverflowPDFCo"}),
            per_source_limit=10,
            clock=lambda: now,
        )

    assert report.sandbox_db_path == config.db_path
    assert report.artifacts_dir == config.artifacts_dir
    assert report.browser_profile_dir == config.browser_profile_dir
    assert not (prod_dir / ".jobbot").exists()

    # Stage latencies tracked
    assert set(report.stage_latencies_ms.keys()) >= {
        "discovery",
        "profile_sync",
        "matching",
        "tailoring",
        "total",
    }
    assert all(val >= 0.0 for val in report.stage_latencies_ms.values())
    assert report.matching_avg_ms is not None and report.matching_avg_ms >= 0.0
    assert report.tailoring_avg_ms is not None and report.tailoring_avg_ms >= 0.0

    # LLM and embedding call counts:
    # Matching LLM called on 4 listings (fit-skip, pass-clean, pass-fallback, pdf-fail).
    # Tailoring LLM called: pass-clean (1) + pass-fallback (2: initial + retry) + pdf-fail (1) = 4.
    assert report.matching_llm_calls == 4
    assert report.tailoring_llm_calls == 4
    assert report.llm_calls_total == 8
    # Profile sync embeds profile items (summary + 5 bullets = 6) + 5 listings reaching embeddings = 11
    assert report.embedding_calls >= 5

    # Hard constraints breakdown
    assert report.hard_constraints_evaluated == 7
    assert report.hard_constraints_rejected == 2
    assert report.hard_constraint_rejection_breakdown == {
        "excluded_company": 1,
        "excluded_title_keyword": 1,
        "min_base_salary": 1,
    }

    # EmbeddingStore pre-filter pass rate (5 reached embeddings: emb-skip rejected, 4 passed)
    assert report.embedding_prefilter_evaluated == 5
    assert report.embedding_prefilter_passed == 4
    assert report.embedding_prefilter_pass_rate == pytest.approx(0.8)

    # Provenance Checker fallback rate (2 TailoredPackages produced: 1 clean, 1 fallback; pdf-fail failed before package)
    assert report.provenance_evaluated == 2
    assert report.provenance_fallback_count == 1
    assert report.provenance_retry_count == 1
    assert report.provenance_fallback_rate == pytest.approx(0.5)

    # 1-page PDF verification pass rate (3 entered tailoring: 2 valid 1-page PDFs, 1 SinglePageFitError failure)
    assert report.pdf_verification_checked == 3
    assert report.pdf_verification_passed == 2
    assert report.pdf_verification_pass_rate == pytest.approx(2 / 3)


async def test_evaluation_report_serializes_json_and_formats_terminal_summary(
    tmp_path: Path,
) -> None:
    import json

    sandbox_dir = tmp_path / "sandbox"
    config_file = tmp_path / "jobbot.config.json"
    config_file.write_text(
        (REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    config = load_config(config_file, sandbox_dir=sandbox_dir)
    profile = load_master_profile(REPO_ROOT / "master_profile.example.json")

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        empty_report = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_StubEmbeddingProvider(),
            matching_llm_client=_StubMatchingLLM(),
            tailoring_llm_client=_StubTailoringLLM(["exp-eds-1"]),
            sources=[],
            browser_session=_StubBrowserSession(),
        )

    assert isinstance(empty_report, EvaluationReport)
    payload = empty_report.to_dict()
    encoded = json.dumps(payload)
    decoded = json.loads(encoded)

    assert decoded["sandbox"]["db_path"] == str(config.db_path)
    assert decoded["sandbox"]["artifacts_dir"] == str(config.artifacts_dir)
    assert decoded["sandbox"]["browser_profile_dir"] == str(config.browser_profile_dir)
    assert set(decoded["stage_latencies_ms"].keys()) >= {
        "discovery",
        "profile_sync",
        "matching",
        "tailoring",
        "total",
    }
    assert decoded["llm_calls"]["total"] == 0
    assert decoded["hard_constraints"]["evaluated"] == 0
    assert decoded["hard_constraints"]["rejected"] == 0
    assert decoded["hard_constraints"]["breakdown"] == {}
    assert decoded["embedding_prefilter"]["pass_rate"] is None
    assert decoded["provenance"]["fallback_rate"] is None
    assert decoded["pdf_verification"]["pass_rate"] is None

    summary = format_evaluation_report(empty_report)
    assert "Sandbox Evaluation Report" in summary
    assert "Stage Latencies (ms):" in summary
    assert "LLM Calls:" in summary
    assert "Hard Constraints:" in summary
    assert "Embedding Pre-filter:" in summary
    assert "Provenance Checker:" in summary
    assert "1-Page PDF Verification:" in summary
    assert "N/A" in summary


async def test_evaluate_from_config_runs_dry_run_submit_without_marking_submitted(
    tmp_path: Path,
) -> None:
    import json

    sandbox_dir = tmp_path / "sandbox"
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    profile_path = prod_dir / "master_profile.json"
    profile_path.write_text(
        (REPO_ROOT / "master_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cfg_payload = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    cfg_payload["profile_path"] = "master_profile.json"
    cfg_payload["sources"] = []
    cfg_payload["auto_approve"] = {
        "enabled": True,
        "allowed_ats": ["greenhouse"],
        "allowed_companies": [],
        "min_fit_score": 0.85,
    }
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(json.dumps(cfg_payload), encoding="utf-8")

    config = load_config(config_file, sandbox_dir=sandbox_dir)
    profile = load_master_profile(profile_path)
    bullet_ids = [
        b.bullet_id
        for sec in (profile.experience, profile.projects, profile.education)
        for entry in sec
        for b in entry.bullets
    ]
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    listing = JobListing(
        job_id="gh-dry-1",
        title="Senior Backend Engineer",
        company="DryRunCo",
        apply_url="https://boards.greenhouse.io/dryrun/jobs/1",
        description="Python asyncio SQLite services.",
        posted_at=now,
        source="greenhouse",
        work_mode="remote",
        location="Remote",
    )
    async with DurableJobQueue(config.db_path) as queue:
        await queue.enqueue_listing(listing)

    class _StubGreenhouseSubmitter:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            assert request.mode == SubmissionMode.STOP_BEFORE_SUBMIT
            request.pre_submit_screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            request.pre_submit_screenshot_path.write_bytes(b"png-bytes")
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
                final_url=request.application.listing.apply_url,
                pre_submit_screenshot_path=request.pre_submit_screenshot_path,
            )

    class _StubPage:
        url = "https://boards.greenhouse.io/dryrun/jobs/1"

        async def close(self) -> None:
            return None

    class _StubContext:
        pages: list[_StubPage] = []

        async def new_page(self) -> _StubPage:
            return _StubPage()

    @asynccontextmanager
    async def _stub_browser_context(*args: object, **kwargs: object) -> AsyncIterator[_StubContext]:
        yield _StubContext()

    registry = ATSSubmitterRegistry()
    registry.register(_StubGreenhouseSubmitter())
    report_path = sandbox_dir / "eval_report.json"

    report = await evaluate_from_config(
        config,
        skip_discover=True,
        embedding_provider=_StubEmbeddingProvider(),
        matching_llm_client=_StubMatchingLLM(),
        tailoring_llm_client=_StubTailoringLLM(bullet_ids),
        browser_session=_StubBrowserSession(),
        dry_run_submit=True,
        submit_registry=registry,
        browser_context_provider=_stub_browser_context,
        headless_submit=True,
        report_json_path=report_path,
    )

    assert report.pipeline.auto_approved == 1
    assert report.submission_dry_run is not None
    assert report.submission_dry_run.claimed == 1
    assert report.submission_dry_run.pre_submit_paused == 1
    assert report.submission_dry_run.submitted == 0
    assert "submission_dry_run" in report.stage_latencies_ms
    assert report_path.is_file()
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["submission_dry_run"]["pre_submit_paused"] == 1

    async with DurableJobQueue(config.db_path) as queue:
        apps = await queue.list_applications()
    assert len(apps) == 1
    assert apps[0].status == ApplicationStatus.PENDING_SUBMISSION


def test_jobbot_eval_cli_defaults_to_isolated_sandbox_bounds_sources_and_writes_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import json
    import httpx

    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    profile_path = prod_dir / "master_profile.json"
    profile_path.write_text(
        (REPO_ROOT / "master_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cfg_payload = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    cfg_payload["profile_path"] = "master_profile.json"
    cfg_payload["providers"] = {
        "embedding": {
            "provider": "openai",
            "model": "text-embedding-3-small",
            "base_url": "https://mock-openai.local/v1",
        },
        "matching": {
            "provider": "openai",
            "model": "gpt-4o-mini",
            "base_url": "https://mock-openai.local/v1",
        },
        "tailoring": {
            "provider": "openai",
            "model": "gpt-4o-mini",
            "base_url": "https://mock-openai.local/v1",
        },
    }
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(json.dumps(cfg_payload), encoding="utf-8")

    now_iso = datetime.now(timezone.utc).isoformat()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    now_rfc = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": idx,
                            "title": f"Senior Backend Engineer {idx}",
                            "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{idx}",
                            "updated_at": now_iso,
                            "location": {"name": "Remote"},
                            "content": "Python asyncio SQLite backend services.",
                        }
                        for idx in (1, 2, 3)
                    ]
                },
            )
        if request.url.host == "api.lever.co":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": f"lev-{idx}",
                        "text": f"Backend Engineer {idx}",
                        "applyUrl": f"https://jobs.lever.co/northwind/lev-{idx}",
                        "createdAt": now_ms,
                        "categories": {"location": "Remote"},
                        "workplaceType": "remote",
                        "descriptionPlain": "Python asyncio backend services.",
                    }
                    for idx in (1, 2)
                ],
            )
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": f"ash-{idx}",
                            "title": f"Platform Engineer {idx}",
                            "applyUrl": f"https://jobs.ashbyhq.com/orbit/ash-{idx}/application",
                            "publishedAt": now_iso,
                            "location": "Remote",
                            "isRemote": True,
                            "descriptionPlain": "Python asyncio SQLite platform.",
                        }
                        for idx in (1, 2)
                    ]
                },
            )
        if request.url.host == "jobs.example.com":
            rss = f"""<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0"><channel><title>Feed</title>
              <item><guid>r1</guid><title>Backend Engineer</title><link>https://jobs.example.com/r1</link><pubDate>{now_rfc}</pubDate><description>Python asyncio</description></item>
              <item><guid>r2</guid><title>Backend Engineer 2</title><link>https://jobs.example.com/r2</link><pubDate>{now_rfc}</pubDate><description>Python asyncio</description></item>
            </channel></rss>"""
            return httpx.Response(200, text=rss)
        if request.url.path == "/v1/embeddings":
            req = json.loads(request.content.decode("utf-8"))
            data = [
                {"object": "embedding", "index": idx, "embedding": [1.0, 0.0, 0.0]}
                for idx, _ in enumerate(req["input"])
            ]
            return httpx.Response(200, json={"object": "list", "data": data})
        if request.url.path == "/v1/chat/completions":
            req = json.loads(request.content.decode("utf-8"))
            combined = "\n".join(str(m.get("content", "")) for m in req["messages"])
            if "Top Retrieved Verified Bullets" in combined:
                obj = {
                    "fit_score": 0.9,
                    "missing_must_haves": [],
                    "matching_highlights": ["Python asyncio"],
                }
            else:
                obj = {
                    "summary": "Backend engineer focused on Python asyncio and SQLite.",
                    "selected_bullets": [
                        {
                            "bullet_id": "exp-eds-1",
                            "text": "Reduced p99 event ingestion latency by 38% across 10M daily records by redesigning asyncio worker batching.",
                        }
                    ],
                    "cover_letter_paragraphs": [
                        "I am excited to apply for this backend engineering role.",
                    ],
                }
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-1",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(obj)}}],
                },
            )
        raise AssertionError(f"Unexpected HTTP call: {request.url}")

    transport = httpx.MockTransport(http_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "jobbot.evaluation.httpx.AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    @asynccontextmanager
    async def _stub_open_chromium() -> AsyncIterator[_StubBrowserSession]:
        yield _StubBrowserSession()

    monkeypatch.setattr("jobbot.pipeline.open_headless_chromium", _stub_open_chromium)

    result = CliRunner().invoke(
        app,
        ["--config", str(config_file), "eval", "--limit", "1", "--json"],
    )
    assert result.exit_code == 0, result.output

    # Production DB and artifacts were never created
    assert not (prod_dir / ".jobbot" / "jobbot.sqlite3").exists()
    assert not (prod_dir / ".jobbot" / "artifacts").exists()
    assert not (prod_dir / ".jobbot" / "browser-profile").exists()

    # Default eval sandbox was used and bounded each of the 4 sources to 1 posting
    default_sandbox = prod_dir / ".jobbot" / "sandbox"
    assert (default_sandbox / "jobbot.sqlite3").is_file()
    assert (default_sandbox / "eval_report.json").is_file()

    payload = json.loads(result.output)
    assert payload["sandbox"]["db_path"] == str((default_sandbox / "jobbot.sqlite3").resolve())
    assert payload["pipeline"]["discovery"]["total_enqueued"] == 4
    assert payload["pipeline"]["matched"] == 4
    assert payload["pipeline"]["tailored"] == 4
    assert payload["llm_calls"]["total"] == 8
    assert payload["pdf_verification"]["pass_rate"] == pytest.approx(1.0)

    # Explicit --sandbox-db on `jobbot eval` with --skip-discover uses separate DB/report paths
    custom_sb_db = tmp_path / "custom" / "eval2.sqlite3"
    result2 = CliRunner().invoke(
        app,
        [
            "--config",
            str(config_file),
            "eval",
            "--sandbox-db",
            str(custom_sb_db),
            "--skip-discover",
        ],
    )
    assert result2.exit_code == 0, result2.output
    assert "Sandbox Evaluation Report" in result2.output
    assert (custom_sb_db.parent / "eval2-eval_report.json").is_file()

    # Combining --sandbox-dir and --sandbox-db on `jobbot eval` fails fast with exit code 2
    conflict_result = CliRunner().invoke(
        app,
        [
            "--config",
            str(config_file),
            "eval",
            "--sandbox-dir",
            str(tmp_path / "conflict-dir"),
            "--sandbox-db",
            str(custom_sb_db),
        ],
    )
    assert conflict_result.exit_code == 2
    assert "mutually exclusive" in conflict_result.output

    # `jobbot eval --skip-discover --limit 1` bounds stage execution to 1 item
    async def _seed_two_in_sandbox() -> None:
        async with DurableJobQueue(custom_sb_db) as q:
            for idx in (1, 2):
                await q.enqueue_listing(
                    JobListing(
                        job_id=f"skip-lim-{idx}",
                        title="Senior Backend Engineer",
                        company="CleanCo",
                        apply_url=f"https://boards.greenhouse.io/clean/jobs/{idx}",
                        description="Python asyncio SQLite backend services.",
                        posted_at=datetime.now(timezone.utc),
                        source="greenhouse",
                        work_mode="remote",
                        location="Remote",
                    )
                )

    asyncio.run(_seed_two_in_sandbox())
    skip_limit_result = CliRunner().invoke(
        app,
        [
            "--config",
            str(config_file),
            "eval",
            "--sandbox-db",
            str(custom_sb_db),
            "--skip-discover",
            "--limit",
            "1",
            "--json",
        ],
    )
    assert skip_limit_result.exit_code == 0, skip_limit_result.output
    skip_limit_payload = json.loads(skip_limit_result.output)
    assert skip_limit_payload["pipeline"]["matched"] == 1
    assert skip_limit_payload["pipeline"]["tailored"] == 1


async def test_run_evaluation_forwards_on_source_complete_hook(tmp_path: Path) -> None:
    from jobbot.discovery import SourceDiscoverySummary

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    sandbox_dir = tmp_path / "sandbox"
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(
        (REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    config: JobBotConfig = load_config(config_file, sandbox_dir=sandbox_dir)
    profile = load_master_profile(REPO_ROOT / "master_profile.example.json")
    bullet_ids = [
        b.bullet_id
        for sec in (profile.experience, profile.projects, profile.education)
        for entry in sec
        for b in entry.bullets
    ]
    listings = [
        JobListing(
            job_id="eval-hook-1",
            title="Senior Software Engineer",
            company="CleanCo",
            apply_url="https://boards.greenhouse.io/clean/jobs/99",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        )
    ]
    seen: list[SourceDiscoverySummary] = []

    async def _on_source_complete(summary: SourceDiscoverySummary) -> None:
        seen.append(summary)

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        report = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_StubEmbeddingProvider(),
            matching_llm_client=_StubMatchingLLM(),
            tailoring_llm_client=_StubTailoringLLM(bullet_ids),
            sources=[_StubJobSource(listings)],
            browser_session=_StubBrowserSession(),
            per_source_limit=5,
            clock=lambda: now,
            on_source_complete=_on_source_complete,
        )

    assert report.pipeline.discovery is not None
    assert tuple(seen) == report.pipeline.discovery.sources
    assert len(seen) == 1
    assert seen[0].enqueued == 1


async def test_run_evaluation_excludes_non_pdf_tailoring_failures_from_pdf_checked_and_respects_skip_discover_limit(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    sandbox_dir = tmp_path / "sandbox"
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    config_file = prod_dir / "jobbot.config.json"
    config_file.write_text(
        (REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    config = load_config(config_file, sandbox_dir=sandbox_dir)
    profile = load_master_profile(REPO_ROOT / "master_profile.example.json")
    bullet_ids = [
        b.bullet_id
        for sec in (profile.experience, profile.projects, profile.education)
        for entry in sec
        for b in entry.bullets
    ]

    class _ProviderFailTailoringLLM(_StubTailoringLLM):
        async def generate_json(self, prompt, response_model, *, system_prompt=None):
            if "ProviderFailCo" in prompt:
                raise RuntimeError("LLM provider timeout before PDF rendering")
            return await super().generate_json(prompt, response_model, system_prompt=system_prompt)

    listings = [
        JobListing(
            job_id="eval-ok",
            title="Senior Software Engineer",
            company="CleanCo",
            apply_url="https://boards.greenhouse.io/clean/jobs/1",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        JobListing(
            job_id="eval-llm-fail",
            title="Senior Software Engineer",
            company="ProviderFailCo",
            apply_url="https://boards.greenhouse.io/fail/jobs/2",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        JobListing(
            job_id="eval-queued-extra",
            title="Senior Software Engineer",
            company="ExtraCo",
            apply_url="https://boards.greenhouse.io/extra/jobs/3",
            description="Python asyncio SQLite backend services.",
            posted_at=now,
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
    ]

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        report = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_StubEmbeddingProvider(),
            matching_llm_client=_StubMatchingLLM(),
            tailoring_llm_client=_ProviderFailTailoringLLM(bullet_ids),
            sources=[_StubJobSource(listings[:2])],
            browser_session=_StubBrowserSession(),
            clock=lambda: now,
        )

        # ProviderFailCo failed before PDF rendering, so pdf_checked only counts CleanCo.
        assert report.pipeline.tailored == 2
        assert report.pipeline.failed == 1
        assert report.pdf_verification_checked == 1
        assert report.pdf_verification_passed == 1
        assert report.pdf_verification_pass_rate == pytest.approx(1.0)

        # Enqueue an additional item and verify skip_discover + limit=1 bounds execution.
        await queue.enqueue_listing(listings[2])
        bounded = await run_evaluation(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_StubEmbeddingProvider(),
            matching_llm_client=_StubMatchingLLM(),
            tailoring_llm_client=_ProviderFailTailoringLLM(bullet_ids),
            skip_discover=True,
            limit=1,
            browser_session=_StubBrowserSession(),
        )

    assert bounded.pipeline.matched == 1
    assert bounded.pipeline.tailored == 1
