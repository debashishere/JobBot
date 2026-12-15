"""Master Profile loader, validation, Hard Constraints, and screening answers."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from jobbot.models import JobListing


class ProfileValidationError(ValueError):
    """Raised when a Master Profile JSON document fails schema or domain validation."""


class WorkMode(StrEnum):
    """Supported workplace arrangements for Hard Constraints."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"


class EeoPolicy(StrEnum):
    """Configured handling for Equal Employment Opportunity prompts."""

    DECLINE = "decline"
    ASK_HUMAN = "ask_human"


@dataclass(frozen=True, slots=True)
class CandidateIdentity:
    """Verified candidate contact and link metadata."""

    full_name: str
    email: str
    phone: str
    location: str
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    other_links: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VerifiedBullet:
    """Single achievement claim preserved verbatim during tailoring."""

    bullet_id: str
    text: str
    priority: int = 0
    tags: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExperienceEntry:
    """Verified work history role inside Master Profile."""

    title: str
    company: str
    start_date: str
    end_date: str | None = None
    location: str | None = None
    bullets: tuple[VerifiedBullet, ...] = ()


@dataclass(frozen=True, slots=True)
class ProjectEntry:
    """Verified project entry inside Master Profile."""

    name: str
    description: str
    url: str | None = None
    period: str | None = None
    bullets: tuple[VerifiedBullet, ...] = ()


@dataclass(frozen=True, slots=True)
class EducationEntry:
    """Verified education entry inside Master Profile."""

    institution: str
    degree: str
    field_of_study: str | None = None
    graduation_date: str | None = None
    location: str | None = None
    bullets: tuple[VerifiedBullet, ...] = ()


@dataclass(frozen=True, slots=True)
class HardConstraints:
    """Deterministic eligibility rules evaluated prior to matching models."""

    work_modes: tuple[WorkMode, ...] = ()
    locations: tuple[str, ...] = ()
    requires_sponsorship: bool = False
    min_base_salary: int | None = None
    excluded_companies: tuple[str, ...] = ()
    target_titles: tuple[str, ...] = ()
    excluded_title_keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HardConstraintResult:
    """Deterministic outcome of evaluating Hard Constraints against a Job Listing."""

    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScreeningAnswers:
    """Typed, deterministic answers for common application screening prompts."""

    work_authorized: bool
    requires_sponsorship: bool
    notice_period: str
    salary_expectation: str
    willing_to_relocate: bool
    eeo_policy: EeoPolicy


@dataclass(frozen=True, slots=True)
class CustomQA:
    """Pattern-matched deterministic Q&A entry for recurring ATS prompts."""

    patterns: tuple[str, ...]
    answer: str


@dataclass(frozen=True, slots=True)
class ScreeningResolution:
    """Deterministic resolution outcome for an ATS screening or custom question."""

    answered: bool
    answer: str | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class MasterProfile:
    """Single-source-of-truth local candidate profile."""

    identity: CandidateIdentity
    summary: str | None = None
    experience: tuple[ExperienceEntry, ...] = ()
    projects: tuple[ProjectEntry, ...] = ()
    education: tuple[EducationEntry, ...] = ()
    skills: tuple[str, ...] = ()
    hard_constraints: HardConstraints = HardConstraints()
    screening_answers: ScreeningAnswers = ScreeningAnswers(
        work_authorized=True,
        requires_sponsorship=False,
        notice_period="",
        salary_expectation="",
        willing_to_relocate=False,
        eeo_policy=EeoPolicy.DECLINE,
    )
    custom_qa: tuple[CustomQA, ...] = ()


def _require_mapping(parent: dict[str, Any], key: str, prefix: str = "") -> dict[str, Any]:
    path = f"{prefix}.{key}" if prefix else key
    if key not in parent:
        raise ProfileValidationError(f"Missing required section: {path}")
    value = parent[key]
    if not isinstance(value, dict):
        raise ProfileValidationError(f"Expected object at {path}")
    return value


def _require_non_empty_str(mapping: dict[str, Any], key: str, prefix: str) -> str:
    path = f"{prefix}.{key}"
    if key not in mapping:
        raise ProfileValidationError(f"Missing required field: {path}")
    value = mapping[key]
    if not isinstance(value, str) or not value.strip():
        raise ProfileValidationError(f"Expected non-empty string at {path}")
    return value.strip()


def _require_bool(mapping: dict[str, Any], key: str, prefix: str) -> bool:
    path = f"{prefix}.{key}"
    if key not in mapping:
        raise ProfileValidationError(f"Missing required field: {path}")
    value = mapping[key]
    if not isinstance(value, bool):
        raise ProfileValidationError(f"Expected boolean at {path}")
    return value


def _optional_str(mapping: dict[str, Any], key: str, prefix: str) -> str | None:
    if key not in mapping or mapping[key] is None:
        return None
    value = mapping[key]
    if not isinstance(value, str) or not value.strip():
        raise ProfileValidationError(f"Expected non-empty string or null at {prefix}.{key}")
    return value.strip()


def _optional_str_tuple(mapping: dict[str, Any], key: str, prefix: str) -> tuple[str, ...]:
    if key not in mapping or mapping[key] is None:
        return ()
    path = f"{prefix}.{key}"
    raw_items = mapping[key]
    if not isinstance(raw_items, list):
        raise ProfileValidationError(f"Expected list of strings at {path}")
    items: list[str] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, str) or not item.strip():
            raise ProfileValidationError(f"Expected non-empty string at {path}[{idx}]")
        items.append(item.strip())
    return tuple(items)


def _parse_hard_constraints(raw: dict[str, Any]) -> HardConstraints:
    if "hard_constraints" not in raw or raw["hard_constraints"] is None:
        return HardConstraints()
    raw_constraints = raw["hard_constraints"]
    if not isinstance(raw_constraints, dict):
        raise ProfileValidationError("Expected object at hard_constraints")

    raw_work_modes = raw_constraints.get("work_modes")
    if raw_work_modes is None:
        raw_work_modes = []
    if not isinstance(raw_work_modes, list):
        raise ProfileValidationError("Expected list at hard_constraints.work_modes")
    work_modes: list[WorkMode] = []
    for idx, mode in enumerate(raw_work_modes):
        if not isinstance(mode, str):
            raise ProfileValidationError(
                f"Expected work mode string at hard_constraints.work_modes[{idx}]"
            )
        try:
            work_modes.append(WorkMode(mode))
        except ValueError as exc:
            valid = ", ".join(m.value for m in WorkMode)
            raise ProfileValidationError(
                f"Invalid work mode {mode!r} at hard_constraints.work_modes[{idx}] (expected one of: {valid})"
            ) from exc

    requires_sponsorship = raw_constraints.get("requires_sponsorship", False)
    if not isinstance(requires_sponsorship, bool):
        raise ProfileValidationError(
            "Expected boolean at hard_constraints.requires_sponsorship"
        )

    min_base_salary = raw_constraints.get("min_base_salary")
    if min_base_salary is not None:
        if isinstance(min_base_salary, bool) or not isinstance(min_base_salary, int) or min_base_salary < 0:
            raise ProfileValidationError(
                "Expected non-negative integer or null at hard_constraints.min_base_salary"
            )

    return HardConstraints(
        work_modes=tuple(work_modes),
        locations=_optional_str_tuple(raw_constraints, "locations", "hard_constraints"),
        requires_sponsorship=requires_sponsorship,
        min_base_salary=min_base_salary,
        excluded_companies=_optional_str_tuple(
            raw_constraints, "excluded_companies", "hard_constraints"
        ),
        target_titles=_optional_str_tuple(raw_constraints, "target_titles", "hard_constraints"),
        excluded_title_keywords=_optional_str_tuple(
            raw_constraints, "excluded_title_keywords", "hard_constraints"
        ),
    )


def _parse_custom_qa(raw: dict[str, Any]) -> tuple[CustomQA, ...]:
    raw_entries = raw.get("custom_qa")
    if raw_entries is None:
        return ()
    if not isinstance(raw_entries, list):
        raise ProfileValidationError("Expected list at custom_qa")
    entries: list[CustomQA] = []
    for idx, item in enumerate(raw_entries):
        prefix = f"custom_qa[{idx}]"
        if not isinstance(item, dict):
            raise ProfileValidationError(f"Expected object at {prefix}")
        patterns = _optional_str_tuple(item, "patterns", prefix)
        if not patterns:
            raise ProfileValidationError(f"Expected non-empty pattern list at {prefix}.patterns")
        for p_idx, pattern in enumerate(patterns):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ProfileValidationError(
                    f"Invalid regex {pattern!r} at {prefix}.patterns[{p_idx}]: {exc}"
                ) from exc
        answer = _require_non_empty_str(item, "answer", prefix)
        entries.append(CustomQA(patterns=patterns, answer=answer))
    return tuple(entries)


def _optional_int(mapping: dict[str, Any], key: str, prefix: str, *, default: int = 0) -> int:
    if key not in mapping or mapping[key] is None:
        return default
    value = mapping[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileValidationError(f"Expected integer at {prefix}.{key}")
    return value


def _optional_object_list(
    mapping: dict[str, Any],
    key: str,
    prefix: str,
) -> list[tuple[str, dict[str, Any]]]:
    path = f"{prefix}.{key}" if prefix else key
    if key not in mapping or mapping[key] is None:
        return []
    raw_items = mapping[key]
    if not isinstance(raw_items, list):
        raise ProfileValidationError(f"Expected list of objects at {path}")
    objects: list[tuple[str, dict[str, Any]]] = []
    for idx, item in enumerate(raw_items):
        item_path = f"{path}[{idx}]"
        if not isinstance(item, dict):
            raise ProfileValidationError(f"Expected object at {item_path}")
        objects.append((item_path, item))
    return objects


def _parse_bullet(raw: dict[str, Any], field_prefix: str, seen_bullet_ids: set[str]) -> VerifiedBullet:
    bullet_id = _require_non_empty_str(raw, "bullet_id", field_prefix)
    if bullet_id in seen_bullet_ids:
        raise ProfileValidationError(
            f"Duplicate bullet_id {bullet_id!r} at {field_prefix}.bullet_id"
        )
    seen_bullet_ids.add(bullet_id)
    text = _require_non_empty_str(raw, "text", field_prefix)
    return VerifiedBullet(
        bullet_id=bullet_id,
        text=text,
        priority=_optional_int(raw, "priority", field_prefix, default=0),
        tags=_optional_str_tuple(raw, "tags", field_prefix),
        metrics=_optional_str_tuple(raw, "metrics", field_prefix),
    )


def load_master_profile(path: Path | str) -> MasterProfile:
    """Load and validate a Master Profile JSON file into immutable domain objects."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProfileValidationError(f"Invalid Master Profile JSON at {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ProfileValidationError("Master Profile root must be a JSON object")

    seen_bullet_ids: set[str] = set()

    raw_identity = _require_mapping(raw, "identity")
    identity = CandidateIdentity(
        full_name=_require_non_empty_str(raw_identity, "full_name", "identity"),
        email=_require_non_empty_str(raw_identity, "email", "identity"),
        phone=_require_non_empty_str(raw_identity, "phone", "identity"),
        location=_require_non_empty_str(raw_identity, "location", "identity"),
        linkedin_url=_optional_str(raw_identity, "linkedin_url", "identity"),
        github_url=_optional_str(raw_identity, "github_url", "identity"),
        portfolio_url=_optional_str(raw_identity, "portfolio_url", "identity"),
        other_links=_optional_str_tuple(raw_identity, "other_links", "identity"),
    )

    summary = _optional_str(raw, "summary", "profile")

    experience = tuple(
        ExperienceEntry(
            title=_require_non_empty_str(item, "title", item_path),
            company=_require_non_empty_str(item, "company", item_path),
            start_date=_require_non_empty_str(item, "start_date", item_path),
            end_date=_optional_str(item, "end_date", item_path),
            location=_optional_str(item, "location", item_path),
            bullets=tuple(
                _parse_bullet(b, b_path, seen_bullet_ids)
                for b_path, b in _optional_object_list(item, "bullets", item_path)
            ),
        )
        for item_path, item in _optional_object_list(raw, "experience", "")
    )

    projects = tuple(
        ProjectEntry(
            name=_require_non_empty_str(item, "name", item_path),
            description=_require_non_empty_str(item, "description", item_path),
            url=_optional_str(item, "url", item_path),
            period=_optional_str(item, "period", item_path),
            bullets=tuple(
                _parse_bullet(b, b_path, seen_bullet_ids)
                for b_path, b in _optional_object_list(item, "bullets", item_path)
            ),
        )
        for item_path, item in _optional_object_list(raw, "projects", "")
    )

    education = tuple(
        EducationEntry(
            institution=_require_non_empty_str(item, "institution", item_path),
            degree=_require_non_empty_str(item, "degree", item_path),
            field_of_study=_optional_str(item, "field_of_study", item_path),
            graduation_date=_optional_str(item, "graduation_date", item_path),
            location=_optional_str(item, "location", item_path),
            bullets=tuple(
                _parse_bullet(b, b_path, seen_bullet_ids)
                for b_path, b in _optional_object_list(item, "bullets", item_path)
            ),
        )
        for item_path, item in _optional_object_list(raw, "education", "")
    )

    hard_constraints = _parse_hard_constraints(raw)

    raw_screening = _require_mapping(raw, "screening_answers")
    raw_eeo = _require_non_empty_str(raw_screening, "eeo_policy", "screening_answers")
    try:
        eeo_policy = EeoPolicy(raw_eeo)
    except ValueError as exc:
        valid_values = ", ".join(p.value for p in EeoPolicy)
        raise ProfileValidationError(
            f"Invalid value {raw_eeo!r} at screening_answers.eeo_policy (expected one of: {valid_values})"
        ) from exc

    screening_answers = ScreeningAnswers(
        work_authorized=_require_bool(raw_screening, "work_authorized", "screening_answers"),
        requires_sponsorship=_require_bool(raw_screening, "requires_sponsorship", "screening_answers"),
        notice_period=_require_non_empty_str(raw_screening, "notice_period", "screening_answers"),
        salary_expectation=_require_non_empty_str(
            raw_screening, "salary_expectation", "screening_answers"
        ),
        willing_to_relocate=_require_bool(raw_screening, "willing_to_relocate", "screening_answers"),
        eeo_policy=eeo_policy,
    )

    custom_qa = _parse_custom_qa(raw)

    return MasterProfile(
        identity=identity,
        summary=summary,
        experience=experience,
        projects=projects,
        education=education,
        skills=_optional_str_tuple(raw, "skills", "profile"),
        hard_constraints=hard_constraints,
        screening_answers=screening_answers,
        custom_qa=custom_qa,
    )


def evaluate_hard_constraints(
    constraints: HardConstraints,
    listing: JobListing,
) -> HardConstraintResult:
    """Evaluate Hard Constraints deterministically; missing listing fields pass through."""
    reasons: list[str] = []

    company = (getattr(listing, "company", None) or "").strip()
    company_lower = company.lower()
    if company_lower and any(
        company_lower == excluded.strip().lower() for excluded in constraints.excluded_companies
    ):
        reasons.append(f"Excluded company: {company}")

    title = (getattr(listing, "title", None) or "").strip()
    title_lower = title.lower()
    if title_lower:
        for keyword in constraints.excluded_title_keywords:
            normalized_kw = keyword.strip()
            if normalized_kw and re.search(
                rf"(?<!\w){re.escape(normalized_kw)}(?!\w)",
                title,
                re.IGNORECASE,
            ):
                reasons.append(f"Excluded title keyword {keyword!r} in {title!r}")
                break

        if constraints.target_titles and not any(
            target.strip().lower() in title_lower for target in constraints.target_titles
        ):
            reasons.append(f"Title {title!r} does not match target_titles")

    work_mode = getattr(listing, "work_mode", None)
    if work_mode is not None and constraints.work_modes:
        normalized_mode = str(work_mode).strip().lower()
        allowed_modes = {mode.value for mode in constraints.work_modes}
        if normalized_mode and normalized_mode not in allowed_modes:
            reasons.append(f"Work mode {normalized_mode!r} not in allowed work_modes")

    location = getattr(listing, "location", None)
    if location is not None and str(location).strip() and constraints.locations:
        location_lower = str(location).strip().lower()
        if not any(loc.strip().lower() in location_lower for loc in constraints.locations):
            reasons.append(f"Location {str(location).strip()!r} not in allowed locations")

    if constraints.min_base_salary is not None:
        salary_max = getattr(listing, "salary_max", None)
        salary_min = getattr(listing, "salary_min", None)
        known_ceiling = salary_max if salary_max is not None else salary_min
        if known_ceiling is not None and known_ceiling < constraints.min_base_salary:
            reasons.append(
                f"Maximum listed base salary {known_ceiling} is below minimum {constraints.min_base_salary}"
            )

    if constraints.requires_sponsorship:
        offers_sponsorship = getattr(listing, "offers_sponsorship", None)
        if offers_sponsorship is None:
            offers_sponsorship = getattr(listing, "sponsorship_available", None)
        if offers_sponsorship is False:
            reasons.append("Listing explicitly does not offer visa sponsorship")

    return HardConstraintResult(passed=not reasons, reasons=tuple(reasons))


def _bool_answer(value: bool) -> str:
    return "Yes" if value else "No"


_SCREENING_RULES: tuple[tuple[re.Pattern[str], Callable[[ScreeningAnswers], str | None]], ...] = (
    (
        re.compile(r"require.*sponsorship|visa sponsorship|employment visa", re.IGNORECASE),
        lambda s: _bool_answer(s.requires_sponsorship),
    ),
    (
        re.compile(r"authorized to work|work authorization|legally authorized", re.IGNORECASE),
        lambda s: _bool_answer(s.work_authorized),
    ),
    (
        re.compile(
            r"notice period|how soon can you start|earliest start date|when can you start",
            re.IGNORECASE,
        ),
        lambda s: s.notice_period,
    ),
    (
        re.compile(
            r"salary expectation|desired (?:base )?(?:salary|compensation)|expected compensation|compensation expectation",
            re.IGNORECASE,
        ),
        lambda s: s.salary_expectation,
    ),
    (
        re.compile(r"willing to relocate|open to relocation|\brelocate\b", re.IGNORECASE),
        lambda s: _bool_answer(s.willing_to_relocate),
    ),
    (
        re.compile(
            r"equal employment|\beeo\b|voluntary self-identification|veteran status|disability status|race\s*/?\s*ethnicity|gender identity",
            re.IGNORECASE,
        ),
        lambda s: "Decline to self-identify" if s.eeo_policy is EeoPolicy.DECLINE else None,
    ),
)


def resolve_screening_question(profile: MasterProfile, prompt: str) -> ScreeningResolution:
    """Resolve recurring screening/custom prompts deterministically without synthesis."""
    normalized_prompt = prompt.strip()
    if not normalized_prompt:
        return ScreeningResolution(answered=False)

    for qa in profile.custom_qa:
        if any(re.search(pattern, normalized_prompt, re.IGNORECASE) for pattern in qa.patterns):
            return ScreeningResolution(answered=True, answer=qa.answer, source="custom_qa")

    for pattern, resolver in _SCREENING_RULES:
        if pattern.search(normalized_prompt):
            answer = resolver(profile.screening_answers)
            if answer is None:
                return ScreeningResolution(answered=False)
            return ScreeningResolution(answered=True, answer=answer, source="screening_answers")

    return ScreeningResolution(answered=False)
