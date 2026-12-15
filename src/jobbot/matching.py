"""Stage.MATCHING three-step funnel (Hard Constraints -> embeddings -> LLM Match Assessment)."""

from __future__ import annotations

import json

from pydantic import BaseModel, Field

from jobbot.config import MatchingConfig
from jobbot.embeddings import (
    PROFILE_BULLET_KIND,
    PROFILE_SUMMARY_KIND,
    EmbeddingStore,
)
from jobbot.models import Application, ApplicationStatus, JobListing, MatchAssessment
from jobbot.profile import MasterProfile, VerifiedBullet, evaluate_hard_constraints
from jobbot.providers import EmbeddingProvider, LLMClient
from jobbot.runtime import StageHandler, StageResult

_MATCHING_SYSTEM_PROMPT = (
    "You evaluate how well a candidate's verified profile and retrieved achievement bullets "
    "match a job listing. Score fit conservatively between 0.0 and 1.0, list any missing "
    "must-have requirements, and cite concrete matching highlights grounded in the profile."
)


class LLMMatchResponse(BaseModel):
    """Structured JSON response produced by LLMClient during Stage.MATCHING."""

    fit_score: float = Field(ge=0.0, le=1.0)
    missing_must_haves: list[str] = Field(default_factory=list)
    matching_highlights: list[str] = Field(default_factory=list)


def _format_listing_text(listing: JobListing) -> str:
    lines = [
        f"Title: {listing.title}",
        f"Company: {listing.company}",
    ]
    if listing.location:
        lines.append(f"Location: {listing.location}")
    if listing.work_mode:
        lines.append(f"Work Mode: {listing.work_mode}")
    if listing.salary_min is not None or listing.salary_max is not None:
        salary_parts = [
            str(listing.salary_min) if listing.salary_min is not None else "?",
            str(listing.salary_max) if listing.salary_max is not None else "?",
        ]
        currency = f" {listing.currency}" if listing.currency else ""
        lines.append(f"Salary Range: {' - '.join(salary_parts)}{currency}")
    if listing.description.strip():
        lines.append(f"Description:\n{listing.description.strip()}")
    return "\n".join(lines)


def _index_profile_bullets(profile: MasterProfile) -> dict[str, VerifiedBullet]:
    bullets: dict[str, VerifiedBullet] = {}
    for section in (profile.experience, profile.projects, profile.education):
        for entry in section:
            for bullet in entry.bullets:
                bullets[bullet.bullet_id] = bullet
    return bullets


def _format_match_prompt(
    listing: JobListing,
    profile: MasterProfile,
    retrieved_bullets: list[tuple[str, float, VerifiedBullet | None]],
) -> str:
    sections = [
        "## Job Listing",
        _format_listing_text(listing),
        "",
        "## Candidate Profile",
    ]
    if profile.summary and profile.summary.strip():
        sections.append(f"Summary: {profile.summary.strip()}")
    if profile.skills:
        sections.append(f"Skills: {', '.join(profile.skills)}")

    sections.append("")
    sections.append("## Top Retrieved Verified Bullets")
    if not retrieved_bullets:
        sections.append("(none)")
    else:
        for bullet_id, score, bullet in retrieved_bullets:
            if bullet is None:
                sections.append(f"- [{bullet_id}] (similarity={score:.3f})")
                continue
            details = [f"- [{bullet_id}] (similarity={score:.3f}) {bullet.text}"]
            if bullet.tags:
                details.append(f"  tags: {', '.join(bullet.tags)}")
            if bullet.metrics:
                details.append(f"  metrics: {', '.join(bullet.metrics)}")
            sections.extend(details)

    sections.extend([
        "",
        "## Output JSON Schema",
        "Respond ONLY with a valid JSON object matching this JSON schema:",
        json.dumps(LLMMatchResponse.model_json_schema(), sort_keys=True),
    ])

    return "\n".join(sections)


async def evaluate_match(
    listing: JobListing,
    *,
    profile: MasterProfile,
    config: MatchingConfig,
    embedding_provider: EmbeddingProvider,
    embedding_store: EmbeddingStore,
    llm_client: LLMClient,
) -> StageResult:
    """Evaluate a Job Listing through Hard Constraints, embeddings, and LLM Match Assessment."""
    hard_result = evaluate_hard_constraints(profile.hard_constraints, listing)
    if not hard_result.passed:
        return StageResult(
            next_status=ApplicationStatus.SKIPPED,
            payload=MatchAssessment(
                hard_constraint_rejections=hard_result.reasons,
                skipped_reason="hard_constraints",
            ),
        )

    listing_text = _format_listing_text(listing)
    listing_vector = await embedding_provider.embed_text(listing_text)
    model_id = embedding_provider.model_id

    summary_matches = await embedding_store.search(
        PROFILE_SUMMARY_KIND,
        listing_vector,
        top_k=1,
        model_id=model_id,
    )
    if summary_matches:
        similarity = summary_matches[0].score
    else:
        bullet_probe = await embedding_store.search(
            PROFILE_BULLET_KIND,
            listing_vector,
            top_k=1,
            model_id=model_id,
        )
        if not bullet_probe:
            raise RuntimeError(
                "Master Profile embeddings are missing from EmbeddingStore; run sync_profile_embeddings first."
            )
        similarity = bullet_probe[0].score

    if similarity < config.min_embedding_similarity:
        return StageResult(
            next_status=ApplicationStatus.SKIPPED,
            payload=MatchAssessment(
                embedding_similarity=similarity,
                skipped_reason="low_embedding_similarity",
            ),
        )

    bullet_matches = await embedding_store.search(
        PROFILE_BULLET_KIND,
        listing_vector,
        top_k=config.top_k_bullets,
        model_id=model_id,
    )
    bullets_by_id = _index_profile_bullets(profile)
    retrieved = [
        (match.item_id, match.score, bullets_by_id.get(match.item_id))
        for match in bullet_matches
    ]
    top_bullet_ids = tuple(match.item_id for match in bullet_matches)

    prompt = _format_match_prompt(listing, profile, retrieved)
    llm_result = await llm_client.generate_json(
        prompt,
        LLMMatchResponse,
        system_prompt=_MATCHING_SYSTEM_PROMPT,
    )

    passed_fit = llm_result.fit_score >= config.min_fit_score
    return StageResult(
        next_status=ApplicationStatus.PENDING_TAILORING if passed_fit else ApplicationStatus.SKIPPED,
        payload=MatchAssessment(
            embedding_similarity=similarity,
            top_bullet_ids=top_bullet_ids,
            fit_score=llm_result.fit_score,
            missing_must_haves=tuple(llm_result.missing_must_haves),
            matching_highlights=tuple(llm_result.matching_highlights),
            skipped_reason=None if passed_fit else "low_fit_score",
        ),
    )


def build_matching_handler(
    *,
    profile: MasterProfile,
    config: MatchingConfig,
    embedding_provider: EmbeddingProvider,
    embedding_store: EmbeddingStore,
    llm_client: LLMClient,
) -> StageHandler:
    """Create a Stage.MATCHING handler for PipelineRuntime."""

    async def _handle(application: Application) -> StageResult:
        return await evaluate_match(
            application.listing,
            profile=profile,
            config=config,
            embedding_provider=embedding_provider,
            embedding_store=embedding_store,
            llm_client=llm_client,
        )

    return _handle
