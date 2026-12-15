"""SQLite-backed Durable Job Queue for local asyncio orchestration."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jobbot.models import (
    Application,
    ApplicationPage,
    ApplicationStatus,
    ApprovalDecision,
    AuditEvent,
    EnqueueResult,
    JobListing,
    QueueTransitionEvent,
    Stage,
    StagePayload,
    compute_canonical_key,
    serialize_stage_payload,
)

logger = logging.getLogger(__name__)
TransitionListener = Callable[[QueueTransitionEvent], Any]

_STAGE_CLAIM_TRANSITIONS: dict[Stage, tuple[ApplicationStatus, ApplicationStatus]] = {
    Stage.MATCHING: (ApplicationStatus.PENDING_MATCHING, ApplicationStatus.MATCHING),
    Stage.TAILORING: (ApplicationStatus.PENDING_TAILORING, ApplicationStatus.TAILORING),
    Stage.SUBMISSION: (ApplicationStatus.PENDING_SUBMISSION, ApplicationStatus.SUBMISSION),
}

_RECOVERABLE_STAGES: tuple[Stage, ...] = (Stage.MATCHING, Stage.TAILORING)

REQUEUE_SOURCE_STATUSES: frozenset[ApplicationStatus] = frozenset(
    {ApplicationStatus.FAILED, ApplicationStatus.SUBMISSION}
)
REQUEUE_TARGET_STATUSES: frozenset[ApplicationStatus] = frozenset(
    {
        ApplicationStatus.PENDING_MATCHING,
        ApplicationStatus.PENDING_TAILORING,
        ApplicationStatus.PENDING_SUBMISSION,
    }
)

_STAGE_PAYLOAD_COLUMN: dict[Stage, str] = {
    Stage.MATCHING: "match_assessment",
    Stage.TAILORING: "tailored_package",
    Stage.SUBMISSION: "submission_outcome",
}

_STAGE_ALLOWED_NEXT_STATUSES: dict[Stage, frozenset[ApplicationStatus]] = {
    Stage.MATCHING: frozenset({
        ApplicationStatus.PENDING_TAILORING,
        ApplicationStatus.SKIPPED,
    }),
    Stage.TAILORING: frozenset({
        ApplicationStatus.AWAITING_APPROVAL,
        ApplicationStatus.PENDING_SUBMISSION,
        ApplicationStatus.SKIPPED,
    }),
    Stage.SUBMISSION: frozenset({
        ApplicationStatus.SUBMITTED,
        ApplicationStatus.PENDING_SUBMISSION,
        ApplicationStatus.SKIPPED,
    }),
}

_REQUEUE_CLEAR_COLUMNS: dict[ApplicationStatus, tuple[str, ...]] = {
    ApplicationStatus.PENDING_MATCHING: (
        "match_assessment",
        "tailored_package",
        "approval_decision",
        "submission_outcome",
    ),
    ApplicationStatus.PENDING_TAILORING: (
        "tailored_package",
        "approval_decision",
        "submission_outcome",
    ),
    ApplicationStatus.PENDING_SUBMISSION: ("submission_outcome",),
}

_APPROVAL_DECISION_STATUS: dict[ApprovalDecision, ApplicationStatus] = {
    ApprovalDecision.APPROVE: ApplicationStatus.PENDING_SUBMISSION,
    ApprovalDecision.SKIP: ApplicationStatus.SKIPPED,
}

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("location", "TEXT"),
    ("work_mode", "TEXT"),
    ("salary_min", "INTEGER"),
    ("salary_max", "INTEGER"),
    ("currency", "TEXT"),
    ("offers_sponsorship", "INTEGER"),
    ("canonical_key", "TEXT"),
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS applications (
    application_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    job_id TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    apply_url TEXT NOT NULL,
    description TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    location TEXT,
    work_mode TEXT,
    salary_min INTEGER,
    salary_max INTEGER,
    currency TEXT,
    offers_sponsorship INTEGER,
    canonical_key TEXT,
    status TEXT NOT NULL,
    claimed_by TEXT,
    match_assessment TEXT,
    tailored_package TEXT,
    approval_decision TEXT,
    submission_outcome TEXT,
    error TEXT,
    UNIQUE(source, job_id)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    stage TEXT,
    status TEXT NOT NULL,
    detail TEXT,
    created_at TEXT
);
"""


class DurableJobQueue:
    """Single-machine SQLite-backed Durable Job Queue with async interface."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        self._listeners: list[TransitionListener] = []

    def add_transition_listener(self, listener: TransitionListener) -> None:
        """Register a sync or async listener notified outside the lock on status transitions."""
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_transition_listener(self, listener: TransitionListener) -> None:
        """Unregister a previously added transition listener (no-op if absent)."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    async def _notify_listeners(self, *events: QueueTransitionEvent) -> None:
        if not events or not self._listeners:
            return
        listeners = tuple(self._listeners)
        for event in events:
            for listener in listeners:
                try:
                    result = listener(event)
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    logger.exception(
                        "Queue transition listener %r failed for application %s",
                        listener,
                        event.application_id,
                    )

    async def __aenter__(self) -> DurableJobQueue:
        await self.open()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    async def open(self, *, recover_stale: bool = True) -> None:
        """Open the SQLite connection, ensure schema exists, and optionally recover stale claims."""
        recovered: list[Application] = []
        async with self._lock:
            if self._conn is not None:
                return
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                _ensure_schema(conn)
                if recover_stale:
                    recovered = _recover_stale_claims_sync(
                        conn, detail="Recovered stale claim on startup"
                    )
            except Exception:
                conn.close()
                raise
            self._conn = conn
        if recovered:
            await self._notify_listeners(*(_transition_event_from_app(app) for app in recovered))

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        async with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("DurableJobQueue must be opened before use.")
        return self._conn

    async def enqueue_listing(self, listing: JobListing) -> EnqueueResult:
        """Insert a Job Listing if unseen, or return the existing Application."""
        canonical_key = listing.canonical_key
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    """
                    SELECT * FROM applications
                    WHERE (source = ? AND job_id = ?) OR canonical_key = ?
                    ORDER BY rowid ASC
                    LIMIT 1
                    """,
                    (listing.source, listing.job_id, canonical_key),
                ).fetchone()
                if existing is not None:
                    conn.rollback()
                    return EnqueueResult(application=_load_application(conn, existing), created=False)

                application_id = uuid.uuid4().hex
                status = ApplicationStatus.PENDING_MATCHING
                conn.execute(
                    """
                    INSERT INTO applications (
                        application_id, source, job_id, title, company,
                        apply_url, description, posted_at,
                        location, work_mode, salary_min, salary_max, currency,
                        offers_sponsorship, canonical_key, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        application_id,
                        listing.source,
                        listing.job_id,
                        listing.title,
                        listing.company,
                        listing.apply_url,
                        listing.description,
                        listing.posted_at.isoformat(),
                        listing.location,
                        listing.work_mode,
                        listing.salary_min,
                        listing.salary_max,
                        listing.currency,
                        (
                            1
                            if listing.offers_sponsorship is True
                            else (0 if listing.offers_sponsorship is False else None)
                        ),
                        canonical_key,
                        status.value,
                    ),
                )
                created_at = _record_audit_event(
                    conn, application_id, stage=None, status=status, detail=None
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM applications WHERE application_id = ?",
                    (application_id,),
                ).fetchone()
                application = _load_application(conn, row)
            except Exception:
                _safe_rollback(conn)
                raise
        await self._notify_listeners(
            QueueTransitionEvent(
                application_id=application_id,
                stage=None,
                status=status,
                detail=None,
                created_at=created_at,
                application=application,
            )
        )
        return EnqueueResult(application=application, created=True)

    async def claim_next(
        self,
        stage: Stage,
        worker_id: str,
        *,
        exclude_application_ids: Iterable[str] = (),
    ) -> Application | None:
        """Atomically claim the next pending Application for the given Pipeline Stage."""
        pending_status, active_status = _STAGE_CLAIM_TRANSITIONS[stage]
        excluded = tuple(exclude_application_ids)
        exclude_clause = ""
        params: list[Any] = [active_status.value, worker_id, pending_status.value]
        if excluded:
            placeholders = ", ".join("?" for _ in excluded)
            exclude_clause = f"AND application_id NOT IN ({placeholders})"
            params.extend(excluded)
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    f"""
                    UPDATE applications
                    SET status = ?, claimed_by = ?
                    WHERE application_id = (
                        SELECT application_id
                        FROM applications
                        WHERE status = ? {exclude_clause}
                        ORDER BY rowid ASC
                        LIMIT 1
                    )
                    RETURNING *
                    """,
                    params,
                ).fetchone()
                created_at: datetime | None = None
                if row is not None:
                    created_at = _record_audit_event(
                        conn,
                        row["application_id"],
                        stage=stage,
                        status=active_status,
                        detail=worker_id,
                    )
                conn.commit()
                application = _load_application(conn, row) if row is not None else None
            except Exception:
                _safe_rollback(conn)
                raise
        if application is not None:
            await self._notify_listeners(
                QueueTransitionEvent(
                    application_id=application.application_id,
                    stage=stage,
                    status=active_status,
                    detail=worker_id,
                    created_at=created_at,
                    application=application,
                )
            )
        return application

    async def complete_stage(
        self,
        application_id: str,
        stage: Stage,
        next_status: ApplicationStatus,
        payload: StagePayload | None = None,
        *,
        detail: str | None = None,
    ) -> Application:
        """Persist a successful Pipeline Stage completion and advance status."""
        allowed_next = _STAGE_ALLOWED_NEXT_STATUSES[stage]
        if next_status not in allowed_next:
            allowed_str = ", ".join(s.value for s in sorted(allowed_next, key=lambda x: x.value))
            raise ValueError(
                f"Invalid transition for stage {stage.value}: {next_status.value!r} "
                f"(allowed: {allowed_str})"
            )
        _, active_status = _STAGE_CLAIM_TRANSITIONS[stage]
        payload_col = _STAGE_PAYLOAD_COLUMN[stage]
        payload_dict = serialize_stage_payload(stage, payload)
        serialized_payload = json.dumps(payload_dict) if payload_dict is not None else None
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    f"""
                    UPDATE applications
                    SET status = ?, claimed_by = NULL, error = NULL,
                        {payload_col} = COALESCE(?, {payload_col})
                    WHERE application_id = ? AND status = ?
                    RETURNING *
                    """,
                    (next_status.value, serialized_payload, application_id, active_status.value),
                ).fetchone()
                if row is None:
                    raise ValueError(
                        f"Cannot complete stage {stage.value} for application {application_id}"
                    )
                created_at = _record_audit_event(
                    conn, application_id, stage=stage, status=next_status, detail=detail
                )
                conn.commit()
                application = _load_application(conn, row)
            except Exception:
                _safe_rollback(conn)
                raise
        await self._notify_listeners(
            QueueTransitionEvent(
                application_id=application_id,
                stage=stage,
                status=next_status,
                detail=detail,
                created_at=created_at,
                application=application,
            )
        )
        return application

    async def fail_stage(
        self,
        application_id: str,
        stage: Stage,
        error: str,
    ) -> Application:
        """Mark an active Pipeline Stage as failed and persist the error."""
        _, active_status = _STAGE_CLAIM_TRANSITIONS[stage]
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    """
                    UPDATE applications
                    SET status = ?, claimed_by = NULL, error = ?
                    WHERE application_id = ? AND status = ?
                    RETURNING *
                    """,
                    (ApplicationStatus.FAILED.value, error, application_id, active_status.value),
                ).fetchone()
                if row is None:
                    raise ValueError(
                        f"Cannot fail stage {stage.value} for application {application_id}"
                    )
                created_at = _record_audit_event(
                    conn,
                    application_id,
                    stage=stage,
                    status=ApplicationStatus.FAILED,
                    detail=error,
                )
                conn.commit()
                application = _load_application(conn, row)
            except Exception:
                _safe_rollback(conn)
                raise
        await self._notify_listeners(
            QueueTransitionEvent(
                application_id=application_id,
                stage=stage,
                status=ApplicationStatus.FAILED,
                detail=error,
                created_at=created_at,
                application=application,
            )
        )
        return application

    async def record_approval(
        self,
        application_id: str,
        decision: ApprovalDecision,
    ) -> Application:
        """Record an Approval Gate decision for a tailored Application."""
        next_status = _APPROVAL_DECISION_STATUS[decision]
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute(
                    """
                    UPDATE applications
                    SET status = ?, approval_decision = ?
                    WHERE application_id = ? AND status = ?
                    RETURNING *
                    """,
                    (
                        next_status.value,
                        decision.value,
                        application_id,
                        ApplicationStatus.AWAITING_APPROVAL.value,
                    ),
                ).fetchone()
                if row is None:
                    raise ValueError(
                        f"Application {application_id} is not awaiting Approval Gate decision"
                    )
                created_at = _record_audit_event(
                    conn,
                    application_id,
                    stage=None,
                    status=next_status,
                    detail=decision.value,
                )
                conn.commit()
                application = _load_application(conn, row)
            except Exception:
                _safe_rollback(conn)
                raise
        await self._notify_listeners(
            QueueTransitionEvent(
                application_id=application_id,
                stage=None,
                status=next_status,
                detail=decision.value,
                created_at=created_at,
                application=application,
            )
        )
        return application

    async def has_work_for(self, stages: Iterable[Stage]) -> bool:
        """Return True if any Application is pending or active in the given stages."""
        statuses = [
            status.value
            for stage in stages
            for status in _STAGE_CLAIM_TRANSITIONS[stage]
        ]
        if not statuses:
            return False
        placeholders = ", ".join("?" for _ in statuses)
        async with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                f"SELECT 1 FROM applications WHERE status IN ({placeholders}) LIMIT 1",
                statuses,
            ).fetchone()
            return row is not None

    async def count_by_status(self) -> dict[ApplicationStatus, int]:
        """Count Applications per ApplicationStatus via SQL aggregation."""
        counts: dict[ApplicationStatus, int] = {member: 0 for member in ApplicationStatus}
        async with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM applications GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[ApplicationStatus(row["status"])] = int(row["cnt"])
        return counts

    async def get_application(self, application_id: str) -> Application:
        """Fetch an Application by ID."""
        async with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT * FROM applications WHERE application_id = ?",
                (application_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Application not found: {application_id}")
            return _load_application(conn, row)

    async def list_applications(
        self,
        status: ApplicationStatus | Iterable[ApplicationStatus] | None = None,
        *,
        limit: int | None = None,
    ) -> list[Application]:
        """List Applications ordered by insertion order, optionally filtered by status."""
        if limit is not None and limit < 0:
            raise ValueError(f"limit must be non-negative, got {limit}")

        where_clause = ""
        params: list[Any] = []
        statuses = _normalize_status_values(status)
        if statuses is not None:
            if not statuses:
                return []
            placeholders = ", ".join("?" for _ in statuses)
            where_clause = f"WHERE status IN ({placeholders})"
            params.extend(statuses)

        limit_clause = ""
        if limit is not None:
            limit_clause = "LIMIT ?"
            params.append(limit)

        query = f"SELECT * FROM applications {where_clause} ORDER BY rowid ASC {limit_clause}"
        async with self._lock:
            conn = self._require_conn()
            rows = conn.execute(query, params).fetchall()
            return _load_applications(conn, rows)

    async def query_applications(
        self,
        status: ApplicationStatus | Iterable[ApplicationStatus] | None = None,
        *,
        source: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> ApplicationPage:
        """Filter, search, and paginate Applications in SQLite with total matching count."""
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        if offset < 0:
            raise ValueError(f"offset must be non-negative, got {offset}")

        clauses: list[str] = []
        params: list[Any] = []

        statuses = _normalize_status_values(status)
        if statuses is not None:
            if not statuses:
                return ApplicationPage(items=(), total=0, limit=limit, offset=offset)
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)

        if source is not None:
            normalized_source = source.strip()
            if normalized_source:
                clauses.append("source = ?")
                params.append(normalized_source)

        if q is not None:
            normalized_q = q.strip().lower()
            if normalized_q:
                clauses.append(
                    "(INSTR(LOWER(title), ?) > 0 "
                    "OR INSTR(LOWER(company), ?) > 0 "
                    "OR INSTR(LOWER(application_id), ?) > 0)"
                )
                params.extend((normalized_q, normalized_q, normalized_q))

        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        async with self._lock:
            conn = self._require_conn()
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM applications {where_clause}",
                    params,
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"SELECT * FROM applications {where_clause} ORDER BY rowid ASC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            items = tuple(_load_applications(conn, rows))

        return ApplicationPage(items=items, total=total, limit=limit, offset=offset)

    async def recover_stale_claims(
        self,
        detail: str = "Recovered stale claim on startup",
    ) -> list[Application]:
        """Requeue stale active MATCHING and TAILORING claims; never auto-requeue SUBMISSION."""
        async with self._lock:
            conn = self._require_conn()
            recovered = _recover_stale_claims_sync(conn, detail=detail)
        if recovered:
            await self._notify_listeners(*(_transition_event_from_app(app) for app in recovered))
        return recovered

    async def requeue_application(
        self,
        application_id: str,
        target_status: ApplicationStatus,
        detail: str | None = None,
    ) -> Application:
        """Explicitly requeue a FAILED or stale SUBMISSION Application to a pending status."""
        target = ApplicationStatus(target_status)
        if target not in REQUEUE_TARGET_STATUSES:
            allowed = ", ".join(s.value for s in sorted(REQUEUE_TARGET_STATUSES, key=lambda x: x.value))
            raise ValueError(
                f"Invalid target_status {target.value!r}; expected one of: {allowed}"
            )
        async with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = conn.execute(
                    "SELECT status FROM applications WHERE application_id = ?",
                    (application_id,),
                ).fetchone()
                if existing is None:
                    raise KeyError(f"Application not found: {application_id}")
                current_status = ApplicationStatus(existing["status"])
                if current_status not in REQUEUE_SOURCE_STATUSES:
                    raise ValueError(
                        f"Cannot requeue application {application_id} from status "
                        f"{current_status.value}; Only FAILED or SUBMISSION records can be requeued"
                    )
                clear_assignments = "".join(
                    f", {col} = NULL" for col in _REQUEUE_CLEAR_COLUMNS[target]
                )
                row = conn.execute(
                    f"""
                    UPDATE applications
                    SET status = ?, claimed_by = NULL, error = NULL{clear_assignments}
                    WHERE application_id = ? AND status IN (?, ?)
                    RETURNING *
                    """,
                    (
                        target.value,
                        application_id,
                        ApplicationStatus.FAILED.value,
                        ApplicationStatus.SUBMISSION.value,
                    ),
                ).fetchone()
                assert row is not None
                created_at = _record_audit_event(
                    conn,
                    application_id,
                    stage=None,
                    status=target,
                    detail=detail,
                )
                conn.commit()
                application = _load_application(conn, row)
            except Exception:
                _safe_rollback(conn)
                raise
        await self._notify_listeners(
            QueueTransitionEvent(
                application_id=application_id,
                stage=None,
                status=target,
                detail=detail,
                created_at=created_at,
                application=application,
            )
        )
        return application


def _safe_rollback(conn: sqlite3.Connection) -> None:
    try:
        if conn.in_transaction:
            conn.rollback()
    except sqlite3.Error:
        logger.warning("SQLite rollback failed during error handling", exc_info=True)


def _normalize_status_values(
    status: ApplicationStatus | Iterable[ApplicationStatus] | None,
) -> list[str] | None:
    if status is None:
        return None
    if isinstance(status, ApplicationStatus):
        return [status.value]
    return [ApplicationStatus(item).value for item in status]


def _transition_event_from_app(application: Application) -> QueueTransitionEvent:
    latest = application.audit_history[-1] if application.audit_history else None
    return QueueTransitionEvent(
        application_id=application.application_id,
        stage=latest.stage if latest is not None else None,
        status=application.status,
        detail=latest.detail if latest is not None else None,
        created_at=latest.created_at if latest is not None else None,
        application=application,
    )


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)
    existing_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(applications)").fetchall()
    }
    for column_name, column_type in _MIGRATION_COLUMNS:
        if column_name not in existing_columns:
            conn.execute(f"ALTER TABLE applications ADD COLUMN {column_name} {column_type}")

    legacy_rows = conn.execute(
        """
        SELECT application_id, title, company, apply_url
        FROM applications
        WHERE canonical_key IS NULL
        """
    ).fetchall()
    for row in legacy_rows:
        canonical_key = compute_canonical_key(row["title"], row["company"], row["apply_url"])
        conn.execute(
            "UPDATE applications SET canonical_key = ? WHERE application_id = ?",
            (canonical_key, row["application_id"]),
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_applications_canonical_key ON applications(canonical_key)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_events_application_id ON audit_events(application_id, id)"
    )

    audit_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(audit_events)").fetchall()
    }
    if "created_at" not in audit_columns:
        conn.execute("ALTER TABLE audit_events ADD COLUMN created_at TEXT")

    conn.commit()


def _recover_stale_claims_sync(conn: sqlite3.Connection, detail: str) -> list[Application]:
    recovery_by_active = {
        active_status.value: (stage, pending_status)
        for stage in _RECOVERABLE_STAGES
        for pending_status, active_status in (_STAGE_CLAIM_TRANSITIONS[stage],)
    }
    placeholders = ", ".join("?" for _ in recovery_by_active)
    conn.execute("BEGIN IMMEDIATE;")
    try:
        stale_rows = conn.execute(
            f"""
            SELECT application_id, status
            FROM applications
            WHERE status IN ({placeholders})
            ORDER BY rowid ASC
            """,
            tuple(recovery_by_active),
        ).fetchall()
        recovered_ids: list[str] = []
        for stale in stale_rows:
            stage, pending_status = recovery_by_active[stale["status"]]
            app_id = stale["application_id"]
            conn.execute(
                """
                UPDATE applications
                SET status = ?, claimed_by = NULL
                WHERE application_id = ?
                """,
                (pending_status.value, app_id),
            )
            _record_audit_event(conn, app_id, stage=stage, status=pending_status, detail=detail)
            recovered_ids.append(app_id)
        conn.commit()
    except Exception:
        _safe_rollback(conn)
        raise

    if not recovered_ids:
        return []
    placeholders = ", ".join("?" for _ in recovered_ids)
    recovered_rows = conn.execute(
        f"SELECT * FROM applications WHERE application_id IN ({placeholders})",
        recovered_ids,
    ).fetchall()
    rows_by_id = {row["application_id"]: row for row in recovered_rows}
    ordered_rows = [rows_by_id[app_id] for app_id in recovered_ids if app_id in rows_by_id]
    return _load_applications(conn, ordered_rows)


def _record_audit_event(
    conn: sqlite3.Connection,
    application_id: str,
    stage: Stage | None,
    status: ApplicationStatus,
    detail: str | None,
) -> datetime:
    created_at = datetime.now(timezone.utc)
    conn.execute(
        """
        INSERT INTO audit_events (application_id, stage, status, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            application_id,
            stage.value if stage is not None else None,
            status.value,
            detail,
            created_at.isoformat(),
        ),
    )
    return created_at


def _build_application(row: sqlite3.Row, audit_history: tuple[AuditEvent, ...]) -> Application:
    listing = JobListing(
        job_id=row["job_id"],
        title=row["title"],
        company=row["company"],
        apply_url=row["apply_url"],
        description=row["description"],
        posted_at=datetime.fromisoformat(row["posted_at"]),
        source=row["source"],
        location=row["location"],
        work_mode=row["work_mode"],
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        currency=row["currency"],
        offers_sponsorship=(
            bool(row["offers_sponsorship"])
            if "offers_sponsorship" in row.keys() and row["offers_sponsorship"] is not None
            else None
        ),
        canonical_key=row["canonical_key"],
    )
    return Application(
        application_id=row["application_id"],
        listing=listing,
        status=ApplicationStatus(row["status"]),
        claimed_by=row["claimed_by"],
        match_assessment=json.loads(row["match_assessment"]) if row["match_assessment"] else None,
        tailored_package=json.loads(row["tailored_package"]) if row["tailored_package"] else None,
        approval_decision=(
            ApprovalDecision(row["approval_decision"]) if row["approval_decision"] else None
        ),
        submission_outcome=json.loads(row["submission_outcome"]) if row["submission_outcome"] else None,
        error=row["error"],
        audit_history=audit_history,
    )


def _load_applications(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[Application]:
    if not rows:
        return []
    app_ids = [row["application_id"] for row in rows]
    events_by_app_id: dict[str, list[AuditEvent]] = {app_id: [] for app_id in app_ids}
    chunk_size = 500
    for start in range(0, len(app_ids), chunk_size):
        chunk = app_ids[start : start + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        event_rows = conn.execute(
            f"""
            SELECT application_id, stage, status, detail, created_at
            FROM audit_events
            WHERE application_id IN ({placeholders})
            ORDER BY id ASC
            """,
            chunk,
        ).fetchall()
        for event in event_rows:
            events_by_app_id[event["application_id"]].append(
                AuditEvent(
                    stage=Stage(event["stage"]) if event["stage"] is not None else None,
                    status=ApplicationStatus(event["status"]),
                    detail=event["detail"],
                    created_at=(
                        datetime.fromisoformat(event["created_at"])
                        if event["created_at"] is not None
                        else None
                    ),
                )
            )
    return [
        _build_application(row, tuple(events_by_app_id[row["application_id"]]))
        for row in rows
    ]


def _load_application(conn: sqlite3.Connection, row: sqlite3.Row) -> Application:
    return _load_applications(conn, [row])[0]
