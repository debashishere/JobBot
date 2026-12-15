"""Tests for Stage.MATCHING three-step funnel and PipelineRuntime integration."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
import pytest

from jobbot import (
    ApplicationStatus,
    DurableJobQueue,
    EmbeddingStore,
    JobListing,
    LLMMatchResponse,
    MatchAssessment,
    MatchingConfig,
    PipelineRuntime,
    ProviderError,
    Stage,
    build_matching_handler,
    evaluate_match,
    load_master_profile,
    sync_profile_embeddings,
)

TModel = TypeVar("TModel", bound=BaseModel)


class _SpyEmbeddingProvider:
    def __init__(
        self,
        model_id: str = "test:embed-4",
        vectors: dict[str, tuple[float, ...]] | None = None,
        default_vector: tuple[float, ...] = (1.0, 0.0, 0.0, 0.0),
    ) -> None:
        self._model_id = model_id
        self._vectors = vectors or {}
        self._default_vector = default_vector
        self.calls: list[str] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    async def embed_text(self, text: str) -> tuple[float, ...]:
        self.calls.append(text)
        for key, vec in self._vectors.items():
            if key in text:
                return vec
        return self._default_vector

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        return [await self.embed_text(text) for text in texts]


class _SpyLLMClient:
    def __init__(
        self,
        response: BaseModel | None = None,
        responder: Callable[[str], BaseModel] | None = None,
    ) -> None:
        self._response = response
        self._responder = responder
        self.calls: list[tuple[str, type[BaseModel], str | None]] = []

    @property
    def model_id(self) -> str:
        return "test:llm"

    async def generate_json(
        self,
        prompt: str,
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
    ) -> TModel:
        self.calls.append((prompt, response_model, system_prompt))
        payload = self._responder(prompt) if self._responder is not None else self._response
        assert payload is not None
        return response_model.model_validate(payload.model_dump())


async def test_hard_constraint_violation_short_circuits_to_skipped_without_model_calls(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-101",
        title="Backend Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/101",
        description="Build distributed Python services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="onsite",
        location="San Francisco, CA",
        salary_min=180000,
        salary_max=210000,
    )
    embedding_provider = _SpyEmbeddingProvider()
    llm_client = _SpyLLMClient()

    async with EmbeddingStore(tmp_path / "match.sqlite3") as store:
        result = await evaluate_match(
            listing,
            profile=profile,
            config=MatchingConfig(),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )

    assert result.next_status == ApplicationStatus.SKIPPED
    assert isinstance(result.payload, MatchAssessment)
    assert result.payload.skipped_reason == "hard_constraints"
    assert result.payload.hard_constraint_rejections == (
        "Work mode 'onsite' not in allowed work_modes",
    )
    assert result.payload.embedding_similarity is None
    assert result.payload.top_bullet_ids == ()
    assert result.payload.fit_score is None
    assert embedding_provider.calls == []
    assert llm_client.calls == []


async def test_below_min_embedding_similarity_skips_without_calling_llm(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-102",
        title="Backend Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/102",
        description="Unrelated embedded firmware role in C and RTOS.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="remote",
        location="Remote",
        salary_min=170000,
        salary_max=200000,
    )
    embedding_provider = _SpyEmbeddingProvider(
        vectors={"Unrelated embedded firmware": (0.0, 1.0, 0.0, 0.0)},
    )
    llm_client = _SpyLLMClient()

    async with EmbeddingStore(tmp_path / "match.sqlite3") as store:
        await sync_profile_embeddings(profile, embedding_provider, store)
        embedding_provider.calls.clear()

        result = await evaluate_match(
            listing,
            profile=profile,
            config=MatchingConfig(min_embedding_similarity=0.35),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )

    assert result.next_status == ApplicationStatus.SKIPPED
    assert isinstance(result.payload, MatchAssessment)
    assert result.payload.hard_constraint_rejections == ()
    assert result.payload.skipped_reason == "low_embedding_similarity"
    assert result.payload.embedding_similarity == pytest.approx(0.0, abs=1e-6)
    assert result.payload.top_bullet_ids == ()
    assert result.payload.fit_score is None
    assert len(embedding_provider.calls) == 1
    assert "Backend Engineer" in embedding_provider.calls[0]
    assert llm_client.calls == []


async def test_passing_embedding_retrieves_top_k_bullets_and_routes_fit_to_pending_tailoring(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-103",
        title="Backend Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/103",
        description="Build Python asyncio backend queues and low-latency ingestion pipelines.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="remote",
        location="Remote",
        salary_min=175000,
        salary_max=205000,
    )
    embedding_provider = _SpyEmbeddingProvider(
        vectors={
            "Summary:": (1.0, 0.0, 0.0, 0.0),
            "Reduced p99": (1.0, 0.0, 0.0, 0.0),
            "atomic claim-next": (0.8, 0.6, 0.0, 0.0),
            "schema migration": (0.6, 0.8, 0.0, 0.0),
            "Playwright-backed": (0.0, 1.0, 0.0, 0.0),
            "senior capstone": (0.0, 1.0, 0.0, 0.0),
            "Python asyncio backend": (1.0, 0.0, 0.0, 0.0),
        }
    )
    llm_client = _SpyLLMClient(
        response=LLMMatchResponse(
            fit_score=0.88,
            missing_must_haves=["Go"],
            matching_highlights=["asyncio worker batching", "SQLite WAL"],
        )
    )

    async with EmbeddingStore(tmp_path / "match.sqlite3") as store:
        await sync_profile_embeddings(profile, embedding_provider, store)
        embedding_provider.calls.clear()

        result = await evaluate_match(
            listing,
            profile=profile,
            config=MatchingConfig(
                min_embedding_similarity=0.35,
                min_fit_score=0.7,
                top_k_bullets=2,
            ),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )

    assert result.next_status == ApplicationStatus.PENDING_TAILORING
    assert result.payload == MatchAssessment(
        hard_constraint_rejections=(),
        embedding_similarity=pytest.approx(1.0, abs=1e-6),
        top_bullet_ids=("exp-eds-1", "proj-lq-1"),
        fit_score=0.88,
        missing_must_haves=("Go",),
        matching_highlights=("asyncio worker batching", "SQLite WAL"),
        skipped_reason=None,
    )
    assert len(llm_client.calls) == 1
    prompt, response_model, system_prompt = llm_client.calls[0]
    assert response_model is LLMMatchResponse
    assert system_prompt is not None
    assert "exp-eds-1" in prompt
    assert "proj-lq-1" in prompt
    assert "edu-su-1" not in prompt
    assert "Backend Engineer" in prompt


async def test_below_min_fit_score_routes_to_skipped_with_full_match_assessment(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-104",
        title="Backend Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/104",
        description="Requires 8+ years Rust kernel networking.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="remote",
        location="Remote",
        salary_min=175000,
        salary_max=205000,
    )
    embedding_provider = _SpyEmbeddingProvider(
        vectors={
            "Summary:": (1.0, 0.0, 0.0, 0.0),
            "Reduced p99": (1.0, 0.0, 0.0, 0.0),
            "Rust kernel": (0.8, 0.6, 0.0, 0.0),
        },
        default_vector=(0.0, 1.0, 0.0, 0.0),
    )
    llm_client = _SpyLLMClient(
        response=LLMMatchResponse(
            fit_score=0.45,
            missing_must_haves=["Rust", "Linux kernel networking"],
            matching_highlights=["low-latency ingestion"],
        )
    )

    async with EmbeddingStore(tmp_path / "match.sqlite3") as store:
        await sync_profile_embeddings(profile, embedding_provider, store)
        result = await evaluate_match(
            listing,
            profile=profile,
            config=MatchingConfig(
                min_embedding_similarity=0.35,
                min_fit_score=0.7,
                top_k_bullets=1,
            ),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )

    assert result.next_status == ApplicationStatus.SKIPPED
    assert result.payload == MatchAssessment(
        hard_constraint_rejections=(),
        embedding_similarity=pytest.approx(0.8, abs=1e-5),
        top_bullet_ids=("exp-eds-1",),
        fit_score=0.45,
        missing_must_haves=("Rust", "Linux kernel networking"),
        matching_highlights=("low-latency ingestion",),
        skipped_reason="low_fit_score",
    )


async def test_pipeline_runtime_runs_matching_stage_end_to_end_to_idle(
    tmp_path: Path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listings = [
        JobListing(
            job_id="gh-e2e-hard",
            title="Backend Engineer",
            company="Example Excluded Corp",
            apply_url="https://boards.greenhouse.io/excluded/jobs/1",
            description="Excluded company should short-circuit.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        JobListing(
            job_id="gh-e2e-embed",
            title="Backend Engineer",
            company="Firmware Co",
            apply_url="https://boards.greenhouse.io/firmware/jobs/2",
            description="Embedded C firmware without Python.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        JobListing(
            job_id="gh-e2e-lowfit",
            title="Backend Engineer",
            company="Kernel Co",
            apply_url="https://boards.greenhouse.io/kernel/jobs/3",
            description="Rust kernel networking and distributed queues.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
        JobListing(
            job_id="gh-e2e-pass",
            title="Staff Software Engineer",
            company="Async Systems",
            apply_url="https://boards.greenhouse.io/async/jobs/4",
            description="Python asyncio services and SQLite WAL queues.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
            work_mode="remote",
            location="Remote",
            salary_min=185000,
            salary_max=220000,
        ),
        JobListing(
            job_id="gh-e2e-err",
            title="Platform Engineer",
            company="Flaky LLM Co",
            apply_url="https://boards.greenhouse.io/flaky/jobs/5",
            description="Python asyncio platform engineering.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
            work_mode="remote",
            location="Remote",
        ),
    ]

    embedding_provider = _SpyEmbeddingProvider(
        vectors={
            "Summary:": (1.0, 0.0, 0.0, 0.0),
            "Reduced p99": (1.0, 0.0, 0.0, 0.0),
            "atomic claim-next": (0.8, 0.6, 0.0, 0.0),
            "Embedded C firmware": (0.0, 1.0, 0.0, 0.0),
            "Rust kernel networking": (0.8, 0.6, 0.0, 0.0),
            "Python asyncio services": (1.0, 0.0, 0.0, 0.0),
            "Python asyncio platform": (1.0, 0.0, 0.0, 0.0),
        },
        default_vector=(0.0, 1.0, 0.0, 0.0),
    )

    def _respond(prompt: str) -> LLMMatchResponse:
        if "Flaky LLM Co" in prompt:
            raise ProviderError("upstream 503")
        if "Rust kernel networking" in prompt:
            return LLMMatchResponse(
                fit_score=0.52,
                missing_must_haves=["Rust"],
                matching_highlights=["distributed queues"],
            )
        return LLMMatchResponse(
            fit_score=0.91,
            missing_must_haves=[],
            matching_highlights=["asyncio", "SQLite WAL"],
        )

    llm_client = _SpyLLMClient(responder=_respond)
    db_path = tmp_path / "pipeline.sqlite3"

    async with (
        DurableJobQueue(db_path) as queue,
        EmbeddingStore(db_path) as store,
    ):
        await sync_profile_embeddings(profile, embedding_provider, store)
        embedding_provider.calls.clear()

        app_ids: dict[str, str] = {}
        for listing in listings:
            enqueued = await queue.enqueue_listing(listing)
            app_ids[listing.job_id] = enqueued.application.application_id

        handler = build_matching_handler(
            profile=profile,
            config=MatchingConfig(
                min_embedding_similarity=0.35,
                min_fit_score=0.7,
                top_k_bullets=2,
            ),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )
        runtime = PipelineRuntime(queue=queue, handlers={Stage.MATCHING: handler})
        await runtime.run_until_idle()

        hard_app = await queue.get_application(app_ids["gh-e2e-hard"])
        embed_app = await queue.get_application(app_ids["gh-e2e-embed"])
        lowfit_app = await queue.get_application(app_ids["gh-e2e-lowfit"])
        pass_app = await queue.get_application(app_ids["gh-e2e-pass"])
        err_app = await queue.get_application(app_ids["gh-e2e-err"])

    assert hard_app.status == ApplicationStatus.SKIPPED
    assert hard_app.get_match_assessment() == MatchAssessment(
        hard_constraint_rejections=("Excluded company: Example Excluded Corp",),
        skipped_reason="hard_constraints",
    )

    assert embed_app.status == ApplicationStatus.SKIPPED
    embed_assessment = embed_app.get_match_assessment()
    assert embed_assessment is not None
    assert embed_assessment.skipped_reason == "low_embedding_similarity"
    assert embed_assessment.embedding_similarity == pytest.approx(0.0, abs=1e-6)
    assert embed_assessment.fit_score is None

    assert lowfit_app.status == ApplicationStatus.SKIPPED
    lowfit_assessment = lowfit_app.get_match_assessment()
    assert lowfit_assessment is not None
    assert lowfit_assessment.skipped_reason == "low_fit_score"
    assert lowfit_assessment.embedding_similarity == pytest.approx(0.8, abs=1e-5)
    assert lowfit_assessment.top_bullet_ids == ("proj-lq-1", "exp-eds-1")
    assert lowfit_assessment.fit_score == pytest.approx(0.52)
    assert lowfit_assessment.missing_must_haves == ("Rust",)

    assert pass_app.status == ApplicationStatus.PENDING_TAILORING
    pass_assessment = pass_app.get_match_assessment()
    assert pass_assessment is not None
    assert pass_assessment.skipped_reason is None
    assert pass_assessment.embedding_similarity == pytest.approx(1.0, abs=1e-6)
    assert pass_assessment.top_bullet_ids == ("exp-eds-1", "proj-lq-1")
    assert pass_assessment.fit_score == pytest.approx(0.91)
    assert pass_assessment.matching_highlights == ("asyncio", "SQLite WAL")
    assert [e.status for e in pass_app.audit_history] == [
        ApplicationStatus.PENDING_MATCHING,
        ApplicationStatus.MATCHING,
        ApplicationStatus.PENDING_TAILORING,
    ]

    assert err_app.status == ApplicationStatus.FAILED
    assert err_app.error == "upstream 503"

    # Hard-constraint rejection skipped embedding (4 calls for 5 listings);
    # low-embedding skipped LLM (3 calls for 5 listings).
    assert len(embedding_provider.calls) == 4
    assert len(llm_client.calls) == 3


async def test_evaluate_match_includes_json_schema_keys_in_llm_prompt(tmp_path: Path) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    listing = JobListing(
        job_id="gh-schema",
        title="Backend Engineer",
        company="GoodCo",
        apply_url="https://boards.greenhouse.io/goodco/jobs/1",
        description="Build Python asyncio APIs.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        work_mode="remote",
        location="Remote",
        salary_min=190000,
        salary_max=220000,
    )
    embedding_provider = _SpyEmbeddingProvider()
    llm_client = _SpyLLMClient(
        response=LLMMatchResponse(
            fit_score=0.9,
            missing_must_haves=[],
            matching_highlights=["Python"],
        )
    )

    async with EmbeddingStore(tmp_path / "match.sqlite3") as store:
        await sync_profile_embeddings(profile, embedding_provider, store)
        await evaluate_match(
            listing,
            profile=profile,
            config=MatchingConfig(min_embedding_similarity=0.0),
            embedding_provider=embedding_provider,
            embedding_store=store,
            llm_client=llm_client,
        )

    assert len(llm_client.calls) == 1
    prompt, _, _ = llm_client.calls[0]
    for key in ("fit_score", "missing_must_haves", "matching_highlights"):
        assert key in prompt
