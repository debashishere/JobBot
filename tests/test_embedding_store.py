import sqlite3

import numpy as np
import pytest

from jobbot.embeddings import EmbeddingMetadata, EmbeddingStore, SimilarityMatch


async def test_upsert_persists_normalized_vector_across_reconnect(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert("job_listing", "gh-123", [3.0, 4.0])

    async with EmbeddingStore(db_path) as reopened:
        retrieved = await reopened.get("job_listing", "gh-123")
        missing = await reopened.get("job_listing", "nonexistent")

    assert retrieved is not None
    assert retrieved == pytest.approx((0.6, 0.8), rel=1e-6, abs=1e-6)
    assert missing is None


async def test_upsert_overwrites_and_delete_removes_vector(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert("profile_bullet", "b-1", [1.0, 0.0])
        await store.upsert("profile_bullet", "b-1", [0.0, 5.0])
        updated = await store.get("profile_bullet", "b-1")
        deleted_existing = await store.delete("profile_bullet", "b-1")
        deleted_missing = await store.delete("profile_bullet", "b-1")
        after_delete = await store.get("profile_bullet", "b-1")

    assert updated == pytest.approx((0.0, 1.0), rel=1e-6, abs=1e-6)
    assert deleted_existing is True
    assert deleted_missing is False
    assert after_delete is None


async def test_search_ranks_by_cosine_similarity_descending(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert("job_listing", "opposite", [-5.0, 0.0])
        await store.upsert("job_listing", "angled", [3.0, 4.0])
        await store.upsert("job_listing", "exact", [2.0, 0.0])

        matches = await store.search("job_listing", [10.0, 0.0])

    assert [m.item_id for m in matches] == ["exact", "angled", "opposite"]
    assert isinstance(matches[0], SimilarityMatch)
    assert [m.score for m in matches] == pytest.approx([1.0, 0.6, -1.0], rel=1e-6, abs=1e-6)


async def test_search_applies_top_k_min_score_and_isolates_kinds(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert("job_listing", "j-1", [1.0, 0.0])
        await store.upsert("job_listing", "j-2", [0.8, 0.6])
        await store.upsert("job_listing", "j-3", [0.0, 1.0])
        await store.upsert("profile_bullet", "b-1", [1.0, 0.0, 0.0])

        top_one = await store.search("job_listing", [1.0, 0.0], top_k=1)
        filtered = await store.search("job_listing", [1.0, 0.0], top_k=10, min_score=0.5)
        empty = await store.search("unpopulated_kind", [1.0, 0.0])

    assert [m.item_id for m in top_one] == ["j-1"]
    assert [m.item_id for m in filtered] == ["j-1", "j-2"]
    assert empty == []


@pytest.mark.parametrize(
    "bad_vector",
    [
        [],
        [0.0, 0.0],
        [float("nan"), 1.0],
        [float("inf"), 1.0],
        [[1.0, 2.0]],
    ],
)
async def test_rejects_invalid_vectors_on_upsert_and_search(tmp_path, bad_vector):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        with pytest.raises(ValueError):
            await store.upsert("job_listing", "j-bad", bad_vector)

        with pytest.raises(ValueError):
            await store.search("job_listing", bad_vector)


async def test_rejects_dimension_mismatch_within_kind_and_non_positive_top_k(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert("job_listing", "j-1", [1.0, 0.0])

        with pytest.raises(ValueError):
            await store.upsert("job_listing", "j-2", [1.0, 0.0, 0.0])

        with pytest.raises(ValueError):
            await store.search("job_listing", [1.0, 0.0, 0.0])

        with pytest.raises(ValueError):
            await store.search("job_listing", [1.0, 0.0], top_k=0)






async def test_open_migrates_legacy_embeddings_table_preserving_vectors(tmp_path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    legacy_vec = np.asarray([0.6, 0.8], dtype=np.float32).tobytes()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE embeddings (
                kind TEXT NOT NULL,
                item_id TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                vector BLOB NOT NULL,
                PRIMARY KEY (kind, item_id)
            );
            """
        )
        conn.execute(
            "INSERT INTO embeddings (kind, item_id, dimensions, vector) VALUES (?, ?, ?, ?)",
            ("profile_bullet", "legacy-1", 2, legacy_vec),
        )
        conn.commit()

    async with EmbeddingStore(db_path) as store:
        vec = await store.get("profile_bullet", "legacy-1")
        meta = await store.get_metadata("profile_bullet", "legacy-1")
        matches = await store.search("profile_bullet", [3.0, 4.0])

        await store.upsert(
            "profile_bullet",
            "new-1",
            [1.0, 0.0],
            model_id="ollama:nomic-embed-text",
            content_hash="abc123",
        )

    async with EmbeddingStore(db_path) as reopened:
        new_meta = await reopened.get_metadata("profile_bullet", "new-1")

    assert vec == pytest.approx((0.6, 0.8), rel=1e-6, abs=1e-6)
    assert meta == EmbeddingMetadata(
        kind="profile_bullet",
        item_id="legacy-1",
        dimensions=2,
        model_id=None,
        content_hash=None,
    )
    assert [m.item_id for m in matches] == ["legacy-1"]
    assert new_meta == EmbeddingMetadata(
        kind="profile_bullet",
        item_id="new-1",
        dimensions=2,
        model_id="ollama:nomic-embed-text",
        content_hash="abc123",
    )


async def test_list_metadata_and_model_scoped_search_isolate_models_and_dimensions(tmp_path) -> None:
    db_path = tmp_path / "models.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert(
            "profile_bullet",
            "b-1",
            [1.0, 0.0],
            model_id="ollama:nomic-embed-text",
            content_hash="h1",
        )
        await store.upsert(
            "profile_bullet",
            "b-2",
            [0.0, 1.0, 0.0],
            model_id="openai:text-embedding-3-small",
            content_hash="h2",
        )

        metadata = await store.list_metadata("profile_bullet")
        scoped = await store.search(
            "profile_bullet",
            [1.0, 0.0, 0.0],
            model_id="openai:text-embedding-3-small",
        )
        with pytest.raises(ValueError, match="Dimension mismatch"):
            await store.search("profile_bullet", [1.0, 0.0])

    assert metadata == [
        EmbeddingMetadata(
            kind="profile_bullet",
            item_id="b-1",
            dimensions=2,
            model_id="ollama:nomic-embed-text",
            content_hash="h1",
        ),
        EmbeddingMetadata(
            kind="profile_bullet",
            item_id="b-2",
            dimensions=3,
            model_id="openai:text-embedding-3-small",
            content_hash="h2",
        ),
    ]
    assert [m.item_id for m in scoped] == ["b-2"]


async def test_search_rejects_mixed_models_even_with_matching_dimensions(tmp_path) -> None:
    db_path = tmp_path / "mixed_same_dim.sqlite3"

    async with EmbeddingStore(db_path) as store:
        await store.upsert(
            "profile_bullet",
            "b-1",
            [1.0, 0.0, 0.0],
            model_id="model-a",
            content_hash="h1",
        )
        await store.upsert(
            "profile_bullet",
            "b-2",
            [0.0, 1.0, 0.0],
            model_id="model-b",
            content_hash="h2",
        )

        with pytest.raises(ValueError, match="model_id"):
            await store.search("profile_bullet", [1.0, 0.0, 0.0])

        scoped = await store.search("profile_bullet", [1.0, 0.0, 0.0], model_id="model-a")

    assert [m.item_id for m in scoped] == ["b-1"]
