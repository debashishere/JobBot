"""Tests for unified pipeline orchestration (`run_pipeline`, `run_pipeline_from_config`, `jobbot run`)."""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, TypeVar

from pydantic import BaseModel

from jobbot import (
    ApplicationStatus,
    ApprovalDecision,
    DurableJobQueue,
    EmbeddingStore,
    JobBotConfig,
    JobListing,
    LLMMatchResponse,
    LLMTailoredBullet,
    LLMTailoringResponse,
    MatchAssessment,
    MasterProfile,
    PageSize,
    PipelineRunSummary,
    Stage,
    format_pipeline_summary,
    load_config,
    load_master_profile,
    run_pipeline,
)


TModel = TypeVar("TModel", bound=BaseModel)
REPO_ROOT = Path(__file__).resolve().parent.parent


def _fake_pdf_bytes(page_count: int = 1) -> bytes:
    pages = "\n".join(f"% page {i + 1}\n<< /Type /Page >>" for i in range(page_count))
    return f"%PDF-1.4\n<< /Type /Pages /Count {page_count} >>\n{pages}\n%%EOF\n".encode("ascii")


class _FakePdfPageSession:
    def __init__(self) -> None:
        self.last_html = ""

    async def set_content(self, html: str) -> None:
        self.last_html = html

    async def measure_content_height(self) -> float:
        bullets = len(re.findall(r"<li\b", self.last_html))
        return 300.0 + bullets * 25.0

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
        return _fake_pdf_bytes(1)


class _FakeBrowserSession:
    def __init__(self) -> None:
        self.sessions_opened = 0

    @asynccontextmanager
    async def pdf_page_session(self) -> AsyncIterator[_FakePdfPageSession]:
        self.sessions_opened += 1
        yield _FakePdfPageSession()


class _FakeJobSource:
    def __init__(self, listings: list[JobListing], *, name: str = "greenhouse:acme") -> None:
        self._listings = listings
        self._name = name
        self.fetch_calls = 0

    @property
    def source_name(self) -> str:
        return self._name

    @property
    def source_type(self) -> str:
        return "greenhouse"

    async def fetch_listings(self) -> list[JobListing]:
        self.fetch_calls += 1
        return list(self._listings)


class _FakeEmbeddingProvider:
    model_id = "fake-embed:v1"

    async def embed_text(self, text: str) -> list[float]:
        lowered = text.lower()
        if "python" in lowered or "backend" in lowered or "platform" in lowered or "systems" in lowered:
            return [1.0, 0.0, 0.0]
        return [0.0, 1.0, 0.0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [await self.embed_text(text) for text in texts]


class _FakeMatchingLLM:
    model_id = "fake-llm:match"

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        if "Legacy PHP" in prompt:
            payload = LLMMatchResponse(
                fit_score=0.25,
                missing_must_haves=["PHP"],
                matching_highlights=[],
            )
        else:
            payload = LLMMatchResponse(
                fit_score=0.91,
                missing_must_haves=[],
                matching_highlights=["Distributed Python backend reliability"],
            )
        return response_model.model_validate(payload.model_dump())


class _FakeTailoringLLM:
    model_id = "fake-llm:tailor"

    def __init__(self, profile: MasterProfile) -> None:
        self._bullets = [
            bullet
            for section in (profile.experience, profile.projects, profile.education)
            for entry in section
            for bullet in entry.bullets
        ]

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        selected = [
            LLMTailoredBullet(bullet_id=b.bullet_id, text=b.text)
            for b in self._bullets[:3]
        ]
        payload = LLMTailoringResponse(
            summary="Backend engineer focused on dependable Python services.",
            selected_bullets=selected,
            cover_letter_salutation="Dear Hiring Team,",
            cover_letter_paragraphs=[
                "I enjoy building dependable Python backend systems with clear observability."
            ],
            cover_letter_closing="Sincerely,",
        )
        return response_model.model_validate(payload.model_dump())


def _write_test_workspace(tmp_path: Path) -> tuple[JobBotConfig, MasterProfile]:
    profile_path = tmp_path / "master_profile.json"
    profile_path.write_text(
        (REPO_ROOT / "master_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    raw_config = json.loads(
        (REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8")
    )
    raw_config["workspace_dir"] = str(tmp_path)
    raw_config["profile_path"] = str(profile_path)
    raw_config["db_path"] = str(tmp_path / ".jobbot" / "jobbot.sqlite3")
    raw_config["artifacts_dir"] = str(tmp_path / ".jobbot" / "artifacts")
    raw_config["browser_profile_dir"] = str(tmp_path / ".jobbot" / "browser-profile")
    config_path = tmp_path / "jobbot.config.json"
    config_path.write_text(json.dumps(raw_config), encoding="utf-8")
    config = load_config(config_path)
    profile = load_master_profile(config.profile_path)
    return config, profile


def _make_listing(
    job_id: str,
    *,
    title: str = "Senior Python Backend Engineer",
    company: str = "Acme Corp",
    description: str = "Build reliable Python backend services.",
    posted_at: datetime | None = None,
) -> JobListing:
    return JobListing(
        job_id=job_id,
        title=title,
        company=company,
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        description=description,
        posted_at=posted_at or datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        location="Remote",
        work_mode="remote",
    )


async def test_run_pipeline_recovers_stale_claims_discovers_syncs_and_runs_stages(
    tmp_path: Path,
) -> None:
    config, profile = _write_test_workspace(tmp_path)
    now = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)

    async with DurableJobQueue(config.db_path) as seed_queue:
        stale_match_id = (
            await seed_queue.enqueue_listing(_make_listing("stale-match"))
        ).application.application_id
        claimed_match = await seed_queue.claim_next(Stage.MATCHING, worker_id="crashed-match")
        assert claimed_match is not None

        stale_tailor_id = (
            await seed_queue.enqueue_listing(_make_listing("stale-tailor"))
        ).application.application_id
        await seed_queue.claim_next(Stage.MATCHING, worker_id="w-1")
        await seed_queue.complete_stage(
            stale_tailor_id,
            Stage.MATCHING,
            ApplicationStatus.PENDING_TAILORING,
            MatchAssessment(embedding_similarity=0.95, fit_score=0.92),
        )
        claimed_tailor = await seed_queue.claim_next(Stage.TAILORING, worker_id="crashed-tailor")
        assert claimed_tailor is not None

        stale_submit_id = (
            await seed_queue.enqueue_listing(_make_listing("stale-submit"))
        ).application.application_id
        await seed_queue.claim_next(Stage.MATCHING, worker_id="w-2")
        await seed_queue.complete_stage(
            stale_submit_id,
            Stage.MATCHING,
            ApplicationStatus.PENDING_TAILORING,
            MatchAssessment(embedding_similarity=0.95, fit_score=0.92),
        )
        await seed_queue.claim_next(Stage.TAILORING, worker_id="w-2")
        await seed_queue.complete_stage(
            stale_submit_id,
            Stage.TAILORING,
            ApplicationStatus.AWAITING_APPROVAL,
        )
        await seed_queue.record_approval(stale_submit_id, ApprovalDecision.APPROVE)
        claimed_submit = await seed_queue.claim_next(Stage.SUBMISSION, worker_id="crashed-submit")
        assert claimed_submit is not None

    source = _FakeJobSource(
        [
            _make_listing("fresh-good", posted_at=now),
            _make_listing("fresh-low-fit", title="Legacy PHP Maintainer", posted_at=now),
        ]
    )
    browser_session = _FakeBrowserSession()

    queue = DurableJobQueue(config.db_path)
    await queue.open(recover_stale=False)
    try:
        async with EmbeddingStore(config.db_path) as embedding_store:
            summary = await run_pipeline(
                queue,
                profile=profile,
                config=config,
                embedding_store=embedding_store,
                embedding_provider=_FakeEmbeddingProvider(),
                matching_llm_client=_FakeMatchingLLM(),
                tailoring_llm_client=_FakeTailoringLLM(profile),
                sources=(source,),
                browser_session=browser_session,
                clock=lambda: now,
            )

        stale_match_app = await queue.get_application(stale_match_id)
        stale_tailor_app = await queue.get_application(stale_tailor_id)
        stale_submit_app = await queue.get_application(stale_submit_id)
        awaiting = await queue.list_applications(ApplicationStatus.AWAITING_APPROVAL)
        skipped = await queue.list_applications(ApplicationStatus.SKIPPED)
    finally:
        await queue.close()

    assert isinstance(summary, PipelineRunSummary)
    assert summary.recovered_claims == 2
    assert summary.discovery is not None
    assert summary.discovery.total_enqueued == 2
    assert summary.profile_sync.embedded_count > 0
    assert summary.matched == 3
    assert summary.passed_matching == 2
    assert summary.skipped_matching == 1
    assert summary.tailored == 3
    assert summary.failed == 0
    assert summary.awaiting_approval == 3

    assert stale_match_app.status == ApplicationStatus.AWAITING_APPROVAL
    assert stale_tailor_app.status == ApplicationStatus.AWAITING_APPROVAL
    # ADR 0005: stale SUBMISSION claims are never auto-requeued.
    assert stale_submit_app.status == ApplicationStatus.SUBMISSION
    assert len(awaiting) == 3
    assert len(skipped) == 1
    assert browser_session.sessions_opened == 6  # 3 tailored apps x (resume + cover letter)

    rendered = format_pipeline_summary(summary)
    assert "recovered_claims=2" in rendered
    assert "Awaiting jobbot review: 3" in rendered


async def test_run_pipeline_skip_discover_and_limit_bounds_llm_work(tmp_path: Path) -> None:
    import pytest

    config, profile = _write_test_workspace(tmp_path)

    class _ExplodingSource(_FakeJobSource):
        async def fetch_listings(self) -> list[JobListing]:
            self.fetch_calls += 1
            raise AssertionError("Discovery should not run when skip_discover=True")

    async with DurableJobQueue(config.db_path) as seed_queue:
        app_1 = (await seed_queue.enqueue_listing(_make_listing("limit-1"))).application.application_id
        app_2 = (await seed_queue.enqueue_listing(_make_listing("limit-2"))).application.application_id
        app_3 = (await seed_queue.enqueue_listing(_make_listing("limit-3"))).application.application_id

    source = _ExplodingSource([])
    browser_session = _FakeBrowserSession()
    embedding_provider = _FakeEmbeddingProvider()
    matching_llm = _FakeMatchingLLM()
    tailoring_llm = _FakeTailoringLLM(profile)

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        with pytest.raises(ValueError, match="limit"):
            await run_pipeline(
                queue,
                profile=profile,
                config=config,
                embedding_store=store,
                embedding_provider=embedding_provider,
                matching_llm_client=matching_llm,
                tailoring_llm_client=tailoring_llm,
                sources=(source,),
                browser_session=browser_session,
                skip_discover=True,
                limit=0,
            )

        summary_1 = await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=embedding_provider,
            matching_llm_client=matching_llm,
            tailoring_llm_client=tailoring_llm,
            sources=(source,),
            browser_session=browser_session,
            skip_discover=True,
            limit=1,
        )
        summary_2 = await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=embedding_provider,
            matching_llm_client=matching_llm,
            tailoring_llm_client=tailoring_llm,
            sources=(source,),
            browser_session=browser_session,
            skip_discover=True,
            limit=1,
        )

        first = await queue.get_application(app_1)
        second = await queue.get_application(app_2)
        third = await queue.get_application(app_3)

    assert source.fetch_calls == 0
    assert summary_1.discovery is None
    assert summary_1.matched == 1
    assert summary_1.tailored == 1
    assert summary_1.awaiting_approval == 1
    assert "skipped (--skip-discover)" in format_pipeline_summary(summary_1)

    assert summary_2.discovery is None
    assert summary_2.profile_sync.embedded_count == 0
    assert summary_2.profile_sync.skipped_count > 0
    assert summary_2.matched == 1
    assert summary_2.tailored == 1
    assert summary_2.awaiting_approval == 2

    assert first.status == ApplicationStatus.AWAITING_APPROVAL
    assert second.status == ApplicationStatus.AWAITING_APPROVAL
    assert third.status == ApplicationStatus.PENDING_MATCHING


def test_jobbot_run_cli_executes_pipeline_with_sandbox_and_prints_summary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import asyncio
    from typer.testing import CliRunner
    from jobbot.cli import app

    config, profile = _write_test_workspace(tmp_path)
    config_path = tmp_path / "jobbot.config.json"
    sandbox_dir = tmp_path / "sandbox"
    sandbox_db = sandbox_dir / "jobbot.sqlite3"

    async def _seed() -> tuple[str, str]:
        async with DurableJobQueue(sandbox_db) as queue:
            a1 = (await queue.enqueue_listing(_make_listing("cli-1"))).application.application_id
            a2 = (await queue.enqueue_listing(_make_listing("cli-2"))).application.application_id
            return a1, a2

    app_1, app_2 = asyncio.run(_seed())
    fake_browser = _FakeBrowserSession()

    monkeypatch.setattr(
        "jobbot.pipeline.build_embedding_provider",
        lambda cfg, client: _FakeEmbeddingProvider(),
    )
    monkeypatch.setattr(
        "jobbot.pipeline.build_llm_client",
        lambda cfg, client: (
            _FakeMatchingLLM() if cfg == config.providers.matching else _FakeTailoringLLM(profile)
        ),
    )

    @asynccontextmanager
    async def _fake_open_headless():
        yield fake_browser

    monkeypatch.setattr("jobbot.pipeline.open_headless_chromium", _fake_open_headless)

    result = CliRunner().invoke(
        app,
        [
            "--config",
            str(config_path),
            "--sandbox-dir",
            str(sandbox_dir),
            "run",
            "--skip-discover",
            "--limit",
            "1",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "skipped (--skip-discover)" in result.output
    assert "Awaiting jobbot review: 1" in result.output
    assert (sandbox_dir / "artifacts" / app_1 / "resume.pdf").is_file()
    assert not (sandbox_dir / "artifacts" / app_2).exists()

    async def _inspect():
        async with DurableJobQueue(sandbox_db) as queue:
            return await queue.get_application(app_1), await queue.get_application(app_2)

    first, second = asyncio.run(_inspect())
    assert first.status == ApplicationStatus.AWAITING_APPROVAL
    assert second.status == ApplicationStatus.PENDING_MATCHING


def test_jobbot_run_cli_reports_profile_and_provider_errors(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner
    from jobbot import ProviderError
    from jobbot.cli import app

    _write_test_workspace(tmp_path)
    config_path = tmp_path / "jobbot.config.json"
    profile_path = tmp_path / "master_profile.json"
    sandbox_dir = tmp_path / "sandbox"

    profile_path.unlink()
    missing_profile = CliRunner().invoke(
        app,
        ["--config", str(config_path), "--sandbox-dir", str(sandbox_dir), "run", "--skip-discover"],
    )
    assert missing_profile.exit_code == 2
    assert "Profile error:" in missing_profile.output

    _write_test_workspace(tmp_path)

    class _FailingEmbedder:
        model_id = "broken-embed"

        async def embed_text(self, text: str) -> list[float]:
            raise ProviderError("missing OPENAI_API_KEY")

        async def embed_batch(self, texts: list[str]) -> list[list[float]]:
            raise ProviderError("missing OPENAI_API_KEY")

    monkeypatch.setattr(
        "jobbot.pipeline.build_embedding_provider",
        lambda cfg, client: _FailingEmbedder(),
    )
    monkeypatch.setattr(
        "jobbot.pipeline.build_llm_client",
        lambda cfg, client: _FakeMatchingLLM(),
    )

    provider_fail = CliRunner().invoke(
        app,
        ["--config", str(config_path), "--sandbox-dir", str(sandbox_dir), "run", "--skip-discover"],
    )
    assert provider_fail.exit_code == 2
    assert "Provider error:" in provider_fail.output


async def test_run_pipeline_forwards_on_source_complete_hook(tmp_path: Path) -> None:
    from jobbot.discovery import SourceDiscoverySummary

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    config, profile = _write_test_workspace(tmp_path)
    source = _FakeJobSource([_make_listing("hook-1", posted_at=now)])
    seen: list[SourceDiscoverySummary] = []

    async def _on_source_complete(summary: SourceDiscoverySummary) -> None:
        seen.append(summary)

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        summary = await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_FakeEmbeddingProvider(),
            matching_llm_client=_FakeMatchingLLM(),
            tailoring_llm_client=_FakeTailoringLLM(profile),
            sources=(source,),
            browser_session=_FakeBrowserSession(),
            clock=lambda: now,
            on_source_complete=_on_source_complete,
        )
        assert summary.discovery is not None
        assert tuple(seen) == summary.discovery.sources

        seen.clear()
        skipped_summary = await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_FakeEmbeddingProvider(),
            matching_llm_client=_FakeMatchingLLM(),
            tailoring_llm_client=_FakeTailoringLLM(profile),
            sources=(source,),
            browser_session=_FakeBrowserSession(),
            skip_discover=True,
            clock=lambda: now,
            on_source_complete=_on_source_complete,
        )

    assert skipped_summary.discovery is None
    assert seen == []


async def test_run_pipeline_uses_count_by_status_for_awaiting_approval_count(
    tmp_path: Path,
    monkeypatch,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    config, profile = _write_test_workspace(tmp_path)
    source = _FakeJobSource([_make_listing("count-1", posted_at=now)])

    async with DurableJobQueue(config.db_path) as queue, EmbeddingStore(config.db_path) as store:
        count_calls = 0
        list_calls = 0
        original_count = queue.count_by_status
        original_list = queue.list_applications

        async def _spy_count():
            nonlocal count_calls
            count_calls += 1
            return await original_count()

        async def _spy_list(*args, **kwargs):
            nonlocal list_calls
            list_calls += 1
            return await original_list(*args, **kwargs)

        monkeypatch.setattr(queue, "count_by_status", _spy_count)
        monkeypatch.setattr(queue, "list_applications", _spy_list)

        summary = await run_pipeline(
            queue,
            profile=profile,
            config=config,
            embedding_store=store,
            embedding_provider=_FakeEmbeddingProvider(),
            matching_llm_client=_FakeMatchingLLM(),
            tailoring_llm_client=_FakeTailoringLLM(profile),
            sources=(source,),
            browser_session=_FakeBrowserSession(),
            clock=lambda: now,
        )

    assert summary.awaiting_approval == 1
    assert count_calls == 1
    assert list_calls == 0
