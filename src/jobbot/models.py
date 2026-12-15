"""Domain models for the JobBot pipeline and Durable Job Queue."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit


_TRACKING_QUERY_PARAMS = frozenset({"gh_src", "ref", "source", "trk", "fbclid", "gclid"})


def _normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", " ", normalized, flags=re.UNICODE).strip()


def compute_canonical_key(title: str, company: str, apply_url: str) -> str:
    """Compute a deterministic canonical key from a normalized apply URL or company/title."""
    parsed = urlsplit(apply_url.strip())
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        host = parsed.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = parsed.path.rstrip("/")
        filtered_params = sorted(
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_QUERY_PARAMS
        )
        query = urlencode(filtered_params)
        return f"url:{host}{path}?{query}" if query else f"url:{host}{path}"
    return f"role:{_normalize_text(company)}::{_normalize_text(title)}"


class Stage(StrEnum):
    """Bounded Pipeline Stage names for worker claims."""

    MATCHING = "matching"
    TAILORING = "tailoring"
    SUBMISSION = "submission"


class ApplicationStatus(StrEnum):
    """Lifecycle states for an Application in the Durable Job Queue."""

    PENDING_MATCHING = "pending_matching"
    MATCHING = "matching"
    PENDING_TAILORING = "pending_tailoring"
    TAILORING = "tailoring"
    AWAITING_APPROVAL = "awaiting_approval"
    PENDING_SUBMISSION = "pending_submission"
    SUBMISSION = "submission"
    SUBMITTED = "submitted"
    SKIPPED = "skipped"
    FAILED = "failed"


class ApprovalDecision(StrEnum):
    """Human-in-the-loop decision at the Approval Gate."""

    APPROVE = "approve"
    SKIP = "skip"


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """Single persisted state transition in an Application's audit trail."""

    stage: Stage | None
    status: ApplicationStatus
    detail: str | None = None
    created_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class JobListing:
    """Canonical, source-agnostic representation of a discovered role."""

    job_id: str
    title: str
    company: str
    apply_url: str
    description: str
    posted_at: datetime
    source: str
    location: str | None = None
    work_mode: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    currency: str | None = None
    offers_sponsorship: bool | None = None
    canonical_key: str | None = None

    def __post_init__(self) -> None:
        if self.canonical_key is None:
            object.__setattr__(
                self,
                "canonical_key",
                compute_canonical_key(self.title, self.company, self.apply_url),
            )


def _parse_str_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError(f"{field_name} must be a sequence of strings")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field_name} entries must be strings")
        items.append(item)
    return tuple(items)


def _parse_optional_float(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a float or null")
    return float(value)


def _parse_optional_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or null")
    return value


def _parse_required_str(data: Mapping[str, Any], field_name: str) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _parse_required_path(data: Mapping[str, Any], field_name: str) -> Path:
    value = data.get(field_name)
    if isinstance(value, Path):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty path")
    return Path(value)


def _parse_optional_path(value: Any, field_name: str) -> Path | None:
    if value is None:
        return None
    if isinstance(value, Path):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty path or null")
    return Path(value)


def _parse_bool(value: Any, field_name: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _parse_int(value: Any, field_name: str, *, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


def _coerce_path(value: Path | str) -> Path:
    return value if isinstance(value, Path) else Path(value)


@dataclass(frozen=True, slots=True)
class MatchAssessment:
    """Typed Stage.MATCHING outcome persisted on an Application."""

    hard_constraint_rejections: tuple[str, ...] = ()
    embedding_similarity: float | None = None
    top_bullet_ids: tuple[str, ...] = ()
    fit_score: float | None = None
    missing_must_haves: tuple[str, ...] = ()
    matching_highlights: tuple[str, ...] = ()
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize this MatchAssessment into a JSON-compatible dict."""
        return {
            "hard_constraint_rejections": list(self.hard_constraint_rejections),
            "embedding_similarity": self.embedding_similarity,
            "top_bullet_ids": list(self.top_bullet_ids),
            "fit_score": self.fit_score,
            "missing_must_haves": list(self.missing_must_haves),
            "matching_highlights": list(self.matching_highlights),
            "skipped_reason": self.skipped_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MatchAssessment:
        """Reconstruct a MatchAssessment from a persisted JSON dict."""
        if not isinstance(data, Mapping):
            raise ValueError("MatchAssessment payload must be a mapping")
        return cls(
            hard_constraint_rejections=_parse_str_tuple(
                data.get("hard_constraint_rejections"), "hard_constraint_rejections"
            ),
            embedding_similarity=_parse_optional_float(
                data.get("embedding_similarity"), "embedding_similarity"
            ),
            top_bullet_ids=_parse_str_tuple(data.get("top_bullet_ids"), "top_bullet_ids"),
            fit_score=_parse_optional_float(data.get("fit_score"), "fit_score"),
            missing_must_haves=_parse_str_tuple(
                data.get("missing_must_haves"), "missing_must_haves"
            ),
            matching_highlights=_parse_str_tuple(
                data.get("matching_highlights"), "matching_highlights"
            ),
            skipped_reason=_parse_optional_str(data.get("skipped_reason"), "skipped_reason"),
        )


@dataclass(frozen=True, slots=True)
class ProvenanceReport:
    """Deterministic Stage.TAILORING provenance check outcome (ADR 0004)."""

    passed: bool
    violations: tuple[str, ...] = ()
    fallback_bullet_ids: tuple[str, ...] = ()
    retries: int = 0
    used_fallback: bool = False

    def __post_init__(self) -> None:
        if self.fallback_bullet_ids and not self.used_fallback:
            object.__setattr__(self, "used_fallback", True)

    def to_dict(self) -> dict[str, Any]:
        """Serialize this ProvenanceReport into a JSON-compatible dict."""
        return {
            "passed": self.passed,
            "violations": list(self.violations),
            "fallback_bullet_ids": list(self.fallback_bullet_ids),
            "retries": self.retries,
            "used_fallback": self.used_fallback,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProvenanceReport:
        """Reconstruct a ProvenanceReport from a persisted JSON dict."""
        if not isinstance(data, Mapping):
            raise ValueError("ProvenanceReport payload must be a mapping")
        if "passed" not in data or not isinstance(data["passed"], bool):
            raise ValueError("passed must be a boolean")
        return cls(
            passed=data["passed"],
            violations=_parse_str_tuple(data.get("violations"), "violations"),
            fallback_bullet_ids=_parse_str_tuple(
                data.get("fallback_bullet_ids"), "fallback_bullet_ids"
            ),
            retries=_parse_int(data.get("retries"), "retries", default=0),
            used_fallback=_parse_bool(data.get("used_fallback"), "used_fallback", default=False),
        )


@dataclass(frozen=True, slots=True)
class TailoredPackage:
    """Typed Stage.TAILORING outcome persisted on an Application."""

    resume_pdf_path: Path
    cover_letter_pdf_path: Path
    cover_letter_txt_path: Path
    package_json_path: Path
    provenance_report: ProvenanceReport
    kept_bullet_ids: tuple[str, ...] = ()
    trimmed_bullet_ids: tuple[str, ...] = ()
    auto_approved: bool = False
    auto_approved_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "resume_pdf_path", _coerce_path(self.resume_pdf_path))
        object.__setattr__(
            self, "cover_letter_pdf_path", _coerce_path(self.cover_letter_pdf_path)
        )
        object.__setattr__(
            self, "cover_letter_txt_path", _coerce_path(self.cover_letter_txt_path)
        )
        object.__setattr__(self, "package_json_path", _coerce_path(self.package_json_path))

    def to_dict(self) -> dict[str, Any]:
        """Serialize this TailoredPackage into a JSON-compatible dict."""
        return {
            "resume_pdf_path": str(self.resume_pdf_path),
            "cover_letter_pdf_path": str(self.cover_letter_pdf_path),
            "cover_letter_txt_path": str(self.cover_letter_txt_path),
            "package_json_path": str(self.package_json_path),
            "provenance_report": self.provenance_report.to_dict(),
            "kept_bullet_ids": list(self.kept_bullet_ids),
            "trimmed_bullet_ids": list(self.trimmed_bullet_ids),
            "auto_approved": self.auto_approved,
            "auto_approved_reason": self.auto_approved_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TailoredPackage:
        """Reconstruct a TailoredPackage from a persisted JSON dict."""
        if not isinstance(data, Mapping):
            raise ValueError("TailoredPackage payload must be a mapping")
        raw_report = data.get("provenance_report")
        if not isinstance(raw_report, Mapping):
            raise ValueError("provenance_report must be a mapping")
        return cls(
            resume_pdf_path=_parse_required_path(data, "resume_pdf_path"),
            cover_letter_pdf_path=_parse_required_path(data, "cover_letter_pdf_path"),
            cover_letter_txt_path=_parse_required_path(data, "cover_letter_txt_path"),
            package_json_path=_parse_required_path(data, "package_json_path"),
            provenance_report=ProvenanceReport.from_dict(raw_report),
            kept_bullet_ids=_parse_str_tuple(data.get("kept_bullet_ids"), "kept_bullet_ids"),
            trimmed_bullet_ids=_parse_str_tuple(
                data.get("trimmed_bullet_ids"), "trimmed_bullet_ids"
            ),
            auto_approved=_parse_bool(data.get("auto_approved"), "auto_approved", default=False),
            auto_approved_reason=_parse_optional_str(
                data.get("auto_approved_reason"), "auto_approved_reason"
            ),
        )


class SubmissionMode(StrEnum):
    """Execution mode for Stage.SUBMISSION runs."""

    LIVE = "live"
    STOP_BEFORE_SUBMIT = "stop_before_submit"


@dataclass(frozen=True, slots=True)
class SubmissionOutcome:
    """Typed Stage.SUBMISSION outcome persisted on an Application."""

    ats_adapter: str
    mode: SubmissionMode
    final_url: str
    confirmation_text: str | None = None
    submitted_at: datetime | None = None
    confirmation_screenshot_path: Path | None = None
    pre_submit_screenshot_path: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", SubmissionMode(self.mode))
        if self.confirmation_screenshot_path is not None:
            object.__setattr__(
                self,
                "confirmation_screenshot_path",
                _coerce_path(self.confirmation_screenshot_path),
            )
        if self.pre_submit_screenshot_path is not None:
            object.__setattr__(
                self,
                "pre_submit_screenshot_path",
                _coerce_path(self.pre_submit_screenshot_path),
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this SubmissionOutcome into a JSON-compatible dict."""
        return {
            "ats_adapter": self.ats_adapter,
            "mode": self.mode.value,
            "final_url": self.final_url,
            "confirmation_text": self.confirmation_text,
            "submitted_at": (
                self.submitted_at.isoformat() if self.submitted_at is not None else None
            ),
            "confirmation_screenshot_path": (
                str(self.confirmation_screenshot_path)
                if self.confirmation_screenshot_path is not None
                else None
            ),
            "pre_submit_screenshot_path": (
                str(self.pre_submit_screenshot_path)
                if self.pre_submit_screenshot_path is not None
                else None
            ),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SubmissionOutcome:
        """Reconstruct a SubmissionOutcome from a persisted JSON dict."""
        if not isinstance(data, Mapping):
            raise ValueError("SubmissionOutcome payload must be a mapping")
        raw_mode = _parse_required_str(data, "mode")
        try:
            mode = SubmissionMode(raw_mode)
        except ValueError as exc:
            raise ValueError(f"Unsupported submission mode: {raw_mode}") from exc

        raw_submitted_at = data.get("submitted_at")
        if raw_submitted_at is None:
            submitted_at = None
        elif isinstance(raw_submitted_at, datetime):
            submitted_at = raw_submitted_at
        elif isinstance(raw_submitted_at, str) and raw_submitted_at.strip():
            submitted_at = datetime.fromisoformat(raw_submitted_at)
        else:
            raise ValueError("submitted_at must be an ISO-8601 string or null")

        return cls(
            ats_adapter=_parse_required_str(data, "ats_adapter"),
            mode=mode,
            final_url=_parse_required_str(data, "final_url"),
            confirmation_text=_parse_optional_str(
                data.get("confirmation_text"), "confirmation_text"
            ),
            submitted_at=submitted_at,
            confirmation_screenshot_path=_parse_optional_path(
                data.get("confirmation_screenshot_path"), "confirmation_screenshot_path"
            ),
            pre_submit_screenshot_path=_parse_optional_path(
                data.get("pre_submit_screenshot_path"), "pre_submit_screenshot_path"
            ),
        )


StagePayload = MatchAssessment | TailoredPackage | SubmissionOutcome | dict[str, Any]

_STAGE_CONTRACT_TYPES: dict[Stage, type[MatchAssessment | TailoredPackage | SubmissionOutcome]] = {
    Stage.MATCHING: MatchAssessment,
    Stage.TAILORING: TailoredPackage,
    Stage.SUBMISSION: SubmissionOutcome,
}


def serialize_stage_payload(stage: Stage, payload: StagePayload | None) -> dict[str, Any] | None:
    """Validate and serialize a Stage payload (typed contract or raw dict) for persistence."""
    if payload is None:
        return None
    expected_type = _STAGE_CONTRACT_TYPES[stage]
    if isinstance(payload, dict):
        return expected_type.from_dict(payload).to_dict()
    if not isinstance(payload, expected_type):
        raise TypeError(
            f"Stage {stage.value} expects {expected_type.__name__} or dict, "
            f"got {type(payload).__name__}"
        )
    return payload.to_dict()


@dataclass(frozen=True, slots=True)
class Application:
    """Stateful audit and execution record for a single Job Listing."""

    application_id: str
    listing: JobListing
    status: ApplicationStatus
    claimed_by: str | None = None
    match_assessment: dict[str, Any] | None = None
    tailored_package: dict[str, Any] | None = None
    approval_decision: ApprovalDecision | None = None
    submission_outcome: dict[str, Any] | None = None
    error: str | None = None
    audit_history: tuple[AuditEvent, ...] = ()

    def get_match_assessment(self) -> MatchAssessment | None:
        """Return match_assessment parsed as a typed MatchAssessment, if present."""
        if self.match_assessment is None:
            return None
        return MatchAssessment.from_dict(self.match_assessment)

    def get_tailored_package(self) -> TailoredPackage | None:
        """Return tailored_package parsed as a typed TailoredPackage, if present."""
        if self.tailored_package is None:
            return None
        return TailoredPackage.from_dict(self.tailored_package)

    def get_submission_outcome(self) -> SubmissionOutcome | None:
        """Return submission_outcome parsed as a typed SubmissionOutcome, if present."""
        if self.submission_outcome is None:
            return None
        return SubmissionOutcome.from_dict(self.submission_outcome)


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    """Outcome of enqueueing a Job Listing, indicating whether it was newly created."""

    application: Application
    created: bool


@dataclass(frozen=True, slots=True)
class ApplicationPage:
    """Paginated SQL query result of Applications with total matching count."""

    items: tuple[Application, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class QueueTransitionEvent:
    """Notification emitted by DurableJobQueue after a committed status transition."""

    application_id: str
    stage: Stage | None
    status: ApplicationStatus
    detail: str | None = None
    created_at: datetime | None = None
    application: Application | None = None
