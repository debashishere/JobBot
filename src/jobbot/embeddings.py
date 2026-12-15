"""SQLite BLOB embedding storage with in-process numpy cosine similarity."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from jobbot.profile import MasterProfile, VerifiedBullet
from jobbot.providers import EmbeddingProvider

PROFILE_SUMMARY_KIND = "profile_summary"
PROFILE_BULLET_KIND = "profile_bullet"
PROFILE_SUMMARY_ITEM_ID = "master"


@dataclass(frozen=True, slots=True)
class SimilarityMatch:
    """Ranked cosine similarity result from EmbeddingStore.search."""

    item_id: str
    score: float


@dataclass(frozen=True, slots=True)
class EmbeddingMetadata:
    """Stored metadata for one embedding entry in EmbeddingStore."""

    kind: str
    item_id: str
    dimensions: int
    model_id: str | None
    content_hash: str | None


@dataclass(frozen=True, slots=True)
class ProfileSyncResult:
    """Summary of an idempotent sync_profile_embeddings execution."""

    model_id: str
    embedded_count: int
    skipped_count: int
    deleted_count: int
    embedded_ids: tuple[str, ...] = ()
    skipped_ids: tuple[str, ...] = ()
    deleted_ids: tuple[str, ...] = ()


_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("model_id", "TEXT"),
    ("content_hash", "TEXT"),
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS embeddings (
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    vector BLOB NOT NULL,
    model_id TEXT,
    content_hash TEXT,
    PRIMARY KEY (kind, item_id)
);
"""


class EmbeddingStore:
    """Async SQLite-backed store for L2-normalized float32 embedding BLOBs."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> EmbeddingStore:
        await self.open()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    async def open(self) -> None:
        """Open the SQLite connection and ensure the embeddings table exists."""
        async with self._lock:
            if self._conn is not None:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA journal_mode=WAL;")
                _ensure_schema(conn)
            except Exception:
                conn.close()
                raise
            self._conn = conn

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        async with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("EmbeddingStore must be opened before use.")
        return self._conn

    async def upsert(
        self,
        kind: str,
        item_id: str,
        vector: Sequence[float],
        *,
        model_id: str | None = None,
        content_hash: str | None = None,
    ) -> None:
        """Normalize a vector to float32 and store it as a SQLite BLOB."""
        normalized = _normalize_vector(vector)
        dimensions = int(normalized.shape[0])
        blob = normalized.tobytes()

        async with self._lock:
            conn = self._require_conn()
            if model_id is None:
                existing_dim = conn.execute(
                    "SELECT dimensions FROM embeddings WHERE kind = ? AND item_id != ? LIMIT 1",
                    (kind, item_id),
                ).fetchone()
            else:
                existing_dim = conn.execute(
                    "SELECT dimensions FROM embeddings WHERE kind = ? AND model_id = ? AND item_id != ? LIMIT 1",
                    (kind, model_id, item_id),
                ).fetchone()
            if existing_dim is not None and existing_dim["dimensions"] != dimensions:
                raise ValueError(
                    f"Dimension mismatch for kind {kind!r}: expected {existing_dim['dimensions']}, got {dimensions}."
                )
            conn.execute(
                """
                INSERT INTO embeddings (kind, item_id, dimensions, vector, model_id, content_hash)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(kind, item_id) DO UPDATE SET
                    dimensions = excluded.dimensions,
                    vector = excluded.vector,
                    model_id = excluded.model_id,
                    content_hash = excluded.content_hash
                """,
                (kind, item_id, dimensions, blob, model_id, content_hash),
            )
            conn.commit()

    async def get_metadata(self, kind: str, item_id: str) -> EmbeddingMetadata | None:
        """Fetch stored dimensions, model_id, and content_hash for (kind, item_id)."""
        async with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT kind, item_id, dimensions, model_id, content_hash
                FROM embeddings
                WHERE kind = ? AND item_id = ?
                """,
                (kind, item_id),
            ).fetchone()
            if row is None:
                return None
            return _row_to_metadata(row)

    async def list_metadata(self, kind: str) -> list[EmbeddingMetadata]:
        """List stored metadata rows for a given kind ordered by item_id."""
        async with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT kind, item_id, dimensions, model_id, content_hash
                FROM embeddings
                WHERE kind = ?
                ORDER BY item_id ASC
                """,
                (kind,),
            ).fetchall()
            return [_row_to_metadata(row) for row in rows]

    async def get(self, kind: str, item_id: str) -> tuple[float, ...] | None:
        """Fetch the stored normalized embedding vector for (kind, item_id)."""
        async with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT vector FROM embeddings WHERE kind = ? AND item_id = ?",
                (kind, item_id),
            ).fetchone()
            if row is None:
                return None
            arr = np.frombuffer(row["vector"], dtype=np.float32)
            return tuple(float(x) for x in arr)

    async def delete(self, kind: str, item_id: str) -> bool:
        """Delete a stored embedding vector, returning True if it existed."""
        async with self._lock:
            conn = self._require_conn()
            cursor = conn.execute(
                "DELETE FROM embeddings WHERE kind = ? AND item_id = ?",
                (kind, item_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def search(
        self,
        kind: str,
        query_vector: Sequence[float],
        *,
        top_k: int = 10,
        min_score: float | None = None,
        model_id: str | None = None,
    ) -> list[SimilarityMatch]:
        """Rank stored vectors in kind by in-process cosine similarity."""
        if top_k <= 0:
            raise ValueError("top_k must be positive.")

        normalized_query = _normalize_vector(query_vector)
        query_dims = int(normalized_query.shape[0])

        async with self._lock:
            conn = self._require_conn()
            if model_id is None:
                rows = conn.execute(
                    "SELECT item_id, dimensions, vector, model_id FROM embeddings WHERE kind = ?",
                    (kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT item_id, dimensions, vector, model_id FROM embeddings WHERE kind = ? AND model_id = ?",
                    (kind, model_id),
                ).fetchall()

        if not rows:
            return []

        stored_dims = {int(row["dimensions"]) for row in rows}
        if len(stored_dims) > 1:
            raise ValueError(
                f"Dimension mismatch for kind {kind!r}: mixed stored dimensions {sorted(stored_dims)}."
            )

        if model_id is None:
            stored_models = {row["model_id"] for row in rows}
            if len(stored_models) > 1:
                labels = sorted(str(m or "<legacy>") for m in stored_models)
                raise ValueError(
                    f"Mixed model_id values stored for kind {kind!r} ({', '.join(labels)}); "
                    "pass model_id to search()."
                )

        expected_dims = next(iter(stored_dims))
        if query_dims != expected_dims:
            raise ValueError(
                f"Dimension mismatch for kind {kind!r}: expected {expected_dims}, got {query_dims}."
            )

        item_ids = [row["item_id"] for row in rows]
        arrays = [np.frombuffer(row["vector"], dtype=np.float32) for row in rows]
        if any(arr.shape != (expected_dims,) for arr in arrays):
            raise ValueError(f"Corrupted embedding vector length stored for kind {kind!r}.")
        matrix = np.vstack(arrays)
        scores = matrix @ normalized_query
        order = np.argsort(-scores)
        matches = [
            SimilarityMatch(item_id=item_ids[idx], score=float(scores[idx]))
            for idx in order
            if min_score is None or float(scores[idx]) >= min_score
        ]
        return matches[:top_k]


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)
    existing_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(embeddings)").fetchall()
    }
    for column_name, column_type in _MIGRATION_COLUMNS:
        if column_name not in existing_columns:
            conn.execute(f"ALTER TABLE embeddings ADD COLUMN {column_name} {column_type}")
    conn.commit()


def _row_to_metadata(row: sqlite3.Row) -> EmbeddingMetadata:
    return EmbeddingMetadata(
        kind=row["kind"],
        item_id=row["item_id"],
        dimensions=int(row["dimensions"]),
        model_id=row["model_id"],
        content_hash=row["content_hash"],
    )


def _normalize_vector(vector: Sequence[float]) -> np.ndarray:
    arr = np.asarray(vector, dtype=np.float32)
    if arr.ndim != 1 or arr.shape[0] == 0:
        raise ValueError("Embedding vector must be a non-empty 1D sequence.")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Embedding vector must contain only finite numbers.")
    norm = float(np.linalg.norm(arr))
    if norm == 0.0 or not np.isfinite(norm):
        raise ValueError("Embedding vector must have a finite non-zero norm.")
    return (arr / norm).astype(np.float32, copy=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _format_summary_text(profile: MasterProfile) -> str | None:
    parts: list[str] = []
    if profile.summary is not None and profile.summary.strip():
        parts.append(f"Summary: {profile.summary.strip()}")
    skills = [skill.strip() for skill in profile.skills if skill.strip()]
    if skills:
        parts.append(f"Skills: {', '.join(skills)}")
    return "\n".join(parts) if parts else None


def _format_bullet_text(bullet: VerifiedBullet) -> str:
    parts = [bullet.text.strip()]
    tags = [tag.strip() for tag in bullet.tags if tag.strip()]
    if tags:
        parts.append(f"Tags: {', '.join(tags)}")
    metrics = [metric.strip() for metric in bullet.metrics if metric.strip()]
    if metrics:
        parts.append(f"Metrics: {', '.join(metrics)}")
    return "\n".join(parts)


def _iter_profile_entries(profile: MasterProfile) -> list[tuple[str, str, str, str]]:
    entries: list[tuple[str, str, str, str]] = []
    summary_text = _format_summary_text(profile)
    if summary_text is not None:
        entries.append(
            (PROFILE_SUMMARY_KIND, PROFILE_SUMMARY_ITEM_ID, summary_text, _sha256_text(summary_text))
        )

    for section in (profile.experience, profile.projects, profile.education):
        for item in section:
            for bullet in item.bullets:
                bullet_text = _format_bullet_text(bullet)
                entries.append(
                    (PROFILE_BULLET_KIND, bullet.bullet_id, bullet_text, _sha256_text(bullet_text))
                )
    return entries


async def sync_profile_embeddings(
    profile: MasterProfile,
    provider: EmbeddingProvider,
    store: EmbeddingStore,
) -> ProfileSyncResult:
    """Idempotently sync Master Profile summary/skills and Verified Bullets to EmbeddingStore."""
    model_id = provider.model_id
    desired_entries = _iter_profile_entries(profile)
    desired_keys = {(kind, item_id) for kind, item_id, _, _ in desired_entries}

    existing_by_key: dict[tuple[str, str], EmbeddingMetadata] = {}
    for kind in (PROFILE_SUMMARY_KIND, PROFILE_BULLET_KIND):
        for meta in await store.list_metadata(kind):
            existing_by_key[(meta.kind, meta.item_id)] = meta

    to_embed: list[tuple[str, str, str, str]] = []
    skipped_ids: list[str] = []
    for kind, item_id, text, content_hash in desired_entries:
        existing = existing_by_key.get((kind, item_id))
        if (
            existing is not None
            and existing.model_id == model_id
            and existing.content_hash == content_hash
        ):
            skipped_ids.append(f"{kind}:{item_id}")
        else:
            to_embed.append((kind, item_id, text, content_hash))

    vectors: list[tuple[float, ...]] = []
    if to_embed:
        vectors = await provider.embed_batch([text for _, _, text, _ in to_embed])
        if len(vectors) != len(to_embed):
            raise ValueError(
                f"EmbeddingProvider returned {len(vectors)} vectors for {len(to_embed)} profile entries."
            )

    embedded_ids: list[str] = []
    for (kind, item_id, _, content_hash), vector in zip(to_embed, vectors, strict=True):
        await store.upsert(
            kind,
            item_id,
            vector,
            model_id=model_id,
            content_hash=content_hash,
        )
        embedded_ids.append(f"{kind}:{item_id}")

    deleted_ids: list[str] = []
    for kind, item_id in sorted(existing_by_key):
        if (kind, item_id) not in desired_keys:
            await store.delete(kind, item_id)
            deleted_ids.append(f"{kind}:{item_id}")

    return ProfileSyncResult(
        model_id=model_id,
        embedded_count=len(embedded_ids),
        skipped_count=len(skipped_ids),
        deleted_count=len(deleted_ids),
        embedded_ids=tuple(embedded_ids),
        skipped_ids=tuple(skipped_ids),
        deleted_ids=tuple(deleted_ids),
    )
