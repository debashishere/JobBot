"""Tests for idempotent Master Profile embedding synchronization."""

from __future__ import annotations

from dataclasses import replace
from collections.abc import Sequence
from pathlib import Path

import pytest

from jobbot.embeddings import (
    PROFILE_BULLET_KIND,
    PROFILE_SUMMARY_ITEM_ID,
    PROFILE_SUMMARY_KIND,
    EmbeddingStore,
    ProfileSyncResult,
    sync_profile_embeddings,
)
from jobbot.profile import load_master_profile


class _FakeEmbeddingProvider:
    def __init__(self, model_id: str, dimensions: int = 4) -> None:
        self._model_id = model_id
        self._dimensions = dimensions
        self.batch_calls: list[list[str]] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    async def embed_text(self, text: str) -> tuple[float, ...]:
        return (await self.embed_batch([text]))[0]

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        items = list(texts)
        self.batch_calls.append(items)
        vectors: list[tuple[float, ...]] = []
        for idx, text in enumerate(items):
            vec = [0.0] * self._dimensions
            vec[idx % self._dimensions] = 1.0
            vec[(idx + 1) % self._dimensions] = float((len(text) % 5) + 1)
            vectors.append(tuple(vec))
        return vectors


async def test_sync_profile_embeddings_embeds_summary_and_bullets_idempotently(tmp_path) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    provider = _FakeEmbeddingProvider("ollama:nomic-embed-text", dimensions=4)
    db_path = tmp_path / "sync.sqlite3"

    async with EmbeddingStore(db_path) as store:
        first = await sync_profile_embeddings(profile, provider, store)
        second = await sync_profile_embeddings(profile, provider, store)

        summary_meta = await store.list_metadata(PROFILE_SUMMARY_KIND)
        bullet_meta = await store.list_metadata(PROFILE_BULLET_KIND)

    assert isinstance(first, ProfileSyncResult)
    assert first.model_id == "ollama:nomic-embed-text"
    # master_profile.example.json has 1 summary+skills + 5 VerifiedBullets (3 exp + 1 proj + 1 edu)
    assert first.embedded_count == 6
    assert first.skipped_count == 0
    assert first.deleted_count == 0
    assert len(provider.batch_calls) == 1
    assert len(provider.batch_calls[0]) == 6

    assert second.embedded_count == 0
    assert second.skipped_count == 6
    assert second.deleted_count == 0
    assert len(provider.batch_calls) == 1

    assert [m.item_id for m in summary_meta] == [PROFILE_SUMMARY_ITEM_ID]
    assert [m.item_id for m in bullet_meta] == [
        "edu-su-1",
        "exp-eds-1",
        "exp-eds-2",
        "exp-nc-1",
        "proj-lq-1",
    ]
    assert all(m.model_id == "ollama:nomic-embed-text" and m.content_hash for m in summary_meta + bullet_meta)


async def test_sync_profile_embeddings_reembeds_only_edited_bullet_and_deletes_orphans(
    tmp_path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    provider = _FakeEmbeddingProvider("ollama:nomic-embed-text", dimensions=4)
    db_path = tmp_path / "sync-edit.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await sync_profile_embeddings(profile, provider, store)
        provider.batch_calls.clear()

        first_exp = profile.experience[0]
        edited_bullet = replace(
            first_exp.bullets[0],
            text="Reduced p99 event ingestion latency by 42% across 10M daily records.",
        )
        # Keep only edited first bullet in first experience (removing exp-eds-2).
        updated_profile = replace(
            profile,
            experience=(
                replace(first_exp, bullets=(edited_bullet,)),
                *profile.experience[1:],
            ),
        )

        resync = await sync_profile_embeddings(updated_profile, provider, store)
        removed_vector = await store.get(PROFILE_BULLET_KIND, "exp-eds-2")
        bullet_ids = [m.item_id for m in await store.list_metadata(PROFILE_BULLET_KIND)]

    assert resync.embedded_count == 1
    assert resync.embedded_ids == ("profile_bullet:exp-eds-1",)
    assert resync.skipped_count == 4
    assert resync.deleted_count == 1
    assert resync.deleted_ids == ("profile_bullet:exp-eds-2",)
    assert len(provider.batch_calls) == 1
    assert len(provider.batch_calls[0]) == 1
    assert "42%" in provider.batch_calls[0][0]
    assert removed_vector is None
    assert "exp-eds-2" not in bullet_ids


async def test_sync_profile_embeddings_handles_model_switch_and_keeps_search_dimension_consistent(
    tmp_path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    provider_v1 = _FakeEmbeddingProvider("ollama:nomic-embed-text", dimensions=3)
    provider_v2 = _FakeEmbeddingProvider("openai:text-embedding-3-small@5", dimensions=5)
    db_path = tmp_path / "sync-switch.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await sync_profile_embeddings(profile, provider_v1, store)
        switched = await sync_profile_embeddings(profile, provider_v2, store)

        summary_meta = await store.list_metadata(PROFILE_SUMMARY_KIND)
        bullet_meta = await store.list_metadata(PROFILE_BULLET_KIND)
        matches = await store.search(PROFILE_BULLET_KIND, [1.0, 0.0, 0.0, 0.0, 0.0], top_k=3)

    assert switched.model_id == "openai:text-embedding-3-small@5"
    assert switched.embedded_count == 6
    assert switched.skipped_count == 0
    assert switched.deleted_count == 0
    assert all(
        m.model_id == "openai:text-embedding-3-small@5" and m.dimensions == 5
        for m in summary_meta + bullet_meta
    )
    assert len(matches) == 3


async def test_sync_profile_embeddings_generates_embeddings_before_deleting_stale_rows(
    tmp_path,
) -> None:
    profile = load_master_profile(Path("master_profile.example.json"))
    provider = _FakeEmbeddingProvider("ollama:nomic-embed-text", dimensions=4)
    db_path = tmp_path / "sync-atomic.sqlite3"

    class _FailingProvider(_FakeEmbeddingProvider):
        async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
            raise RuntimeError("embedding service unavailable")

    async with EmbeddingStore(db_path) as store:
        await sync_profile_embeddings(profile, provider, store)

        first_exp = profile.experience[0]
        edited_bullet = replace(
            first_exp.bullets[0],
            text="Updated metric text that requires embedding generation.",
        )
        # Drop exp-eds-2 AND edit exp-eds-1 so sync must call embed_batch.
        updated_profile = replace(
            profile,
            experience=(
                replace(first_exp, bullets=(edited_bullet,)),
                *profile.experience[1:],
            ),
        )

        with pytest.raises(RuntimeError, match="embedding service unavailable"):
            await sync_profile_embeddings(
                updated_profile,
                _FailingProvider("ollama:nomic-embed-text", dimensions=4),
                store,
            )

        # Because embedding generation failed, stale row exp-eds-2 must NOT have been deleted yet.
        still_present = await store.get(PROFILE_BULLET_KIND, "exp-eds-2")

    assert still_present is not None
