from dataclasses import FrozenInstanceError, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from jobbot.models import JobListing
from jobbot.profile import (
    CandidateIdentity,
    CustomQA,
    EducationEntry,
    EeoPolicy,
    ExperienceEntry,
    HardConstraintResult,
    HardConstraints,
    MasterProfile,
    ProfileValidationError,
    ProjectEntry,
    ScreeningAnswers,
    ScreeningResolution,
    VerifiedBullet,
    WorkMode,
    evaluate_hard_constraints,
    load_master_profile,
    resolve_screening_question,
)


def _complete_profile_payload() -> dict:
    return {
        "identity": {
            "full_name": "Ada Lovelace",
            "email": "ada@example.com",
            "phone": "+1-555-0100",
            "location": "San Francisco, CA",
            "linkedin_url": "https://linkedin.com/in/adalovelace",
            "github_url": "https://github.com/ada",
            "portfolio_url": "https://ada.dev",
            "other_links": ["https://scholar.example.com/ada"],
        },
        "summary": "Staff backend engineer building local-first data pipelines.",
        "experience": [
            {
                "title": "Senior Backend Engineer",
                "company": "Analytical Engines Inc.",
                "start_date": "2022-03",
                "end_date": "present",
                "location": "Remote",
                "bullets": [
                    {
                        "bullet_id": "exp-ae-1",
                        "text": "Reduced p99 ingestion latency by 42% across 12M daily events.",
                        "priority": 10,
                        "tags": ["python", "asyncio", "sqlite"],
                        "metrics": ["42%", "12M"],
                    },
                    {
                        "bullet_id": "exp-ae-2",
                        "text": "Built deterministic provenance checks for generated reports.",
                        "priority": 5,
                        "tags": ["testing"],
                    },
                ],
            }
        ],
        "projects": [
            {
                "name": "JobBot",
                "description": "Local SQLite + asyncio job application pipeline.",
                "url": "https://github.com/ada/jobbot",
                "period": "2025",
                "bullets": [
                    {
                        "bullet_id": "proj-jb-1",
                        "text": "Engineered single-page PDF renderer hitting 100% page-fit checks.",
                        "priority": 8,
                        "tags": ["playwright", "pdf"],
                        "metrics": ["100%"],
                    }
                ],
            }
        ],
        "education": [
            {
                "institution": "University of London",
                "degree": "B.S.",
                "field_of_study": "Mathematics",
                "graduation_date": "2018-06",
                "location": "London, UK",
                "bullets": [
                    {
                        "bullet_id": "edu-ul-1",
                        "text": "Graduated First Class Honours in computational methods.",
                        "priority": 2,
                        "tags": ["math"],
                    }
                ],
            }
        ],
        "skills": ["Python", "SQLite", "asyncio", "Playwright"],
        "hard_constraints": {
            "work_modes": ["remote", "hybrid"],
            "locations": ["San Francisco, CA", "New York, NY"],
            "requires_sponsorship": False,
            "min_base_salary": 180000,
            "excluded_companies": ["Umbrella Corp"],
            "target_titles": ["Backend Engineer", "Staff Software Engineer"],
            "excluded_title_keywords": ["intern", "manager"],
        },
        "screening_answers": {
            "work_authorized": True,
            "requires_sponsorship": False,
            "notice_period": "2 weeks",
            "salary_expectation": "190000 USD",
            "willing_to_relocate": False,
            "eeo_policy": "decline",
        },
        "custom_qa": [
            {
                "patterns": ["why.*company", "why do you want to work"],
                "answer": "I enjoy building reliable local-first developer tools.",
            }
        ],
    }


def test_load_complete_master_profile_returns_frozen_domain_objects(tmp_path):
    profile_path = tmp_path / "master_profile.json"
    profile_path.write_text(json.dumps(_complete_profile_payload()), encoding="utf-8")

    profile = load_master_profile(profile_path)

    assert isinstance(profile, MasterProfile)
    assert profile.identity == CandidateIdentity(
        full_name="Ada Lovelace",
        email="ada@example.com",
        phone="+1-555-0100",
        location="San Francisco, CA",
        linkedin_url="https://linkedin.com/in/adalovelace",
        github_url="https://github.com/ada",
        portfolio_url="https://ada.dev",
        other_links=("https://scholar.example.com/ada",),
    )
    assert profile.summary == "Staff backend engineer building local-first data pipelines."
    assert profile.experience == (
        ExperienceEntry(
            title="Senior Backend Engineer",
            company="Analytical Engines Inc.",
            start_date="2022-03",
            end_date="present",
            location="Remote",
            bullets=(
                VerifiedBullet(
                    bullet_id="exp-ae-1",
                    text="Reduced p99 ingestion latency by 42% across 12M daily events.",
                    priority=10,
                    tags=("python", "asyncio", "sqlite"),
                    metrics=("42%", "12M"),
                ),
                VerifiedBullet(
                    bullet_id="exp-ae-2",
                    text="Built deterministic provenance checks for generated reports.",
                    priority=5,
                    tags=("testing",),
                    metrics=(),
                ),
            ),
        ),
    )
    assert profile.projects == (
        ProjectEntry(
            name="JobBot",
            description="Local SQLite + asyncio job application pipeline.",
            url="https://github.com/ada/jobbot",
            period="2025",
            bullets=(
                VerifiedBullet(
                    bullet_id="proj-jb-1",
                    text="Engineered single-page PDF renderer hitting 100% page-fit checks.",
                    priority=8,
                    tags=("playwright", "pdf"),
                    metrics=("100%",),
                ),
            ),
        ),
    )
    assert profile.education == (
        EducationEntry(
            institution="University of London",
            degree="B.S.",
            field_of_study="Mathematics",
            graduation_date="2018-06",
            location="London, UK",
            bullets=(
                VerifiedBullet(
                    bullet_id="edu-ul-1",
                    text="Graduated First Class Honours in computational methods.",
                    priority=2,
                    tags=("math",),
                    metrics=(),
                ),
            ),
        ),
    )
    assert profile.skills == ("Python", "SQLite", "asyncio", "Playwright")
    assert profile.hard_constraints == HardConstraints(
        work_modes=(WorkMode.REMOTE, WorkMode.HYBRID),
        locations=("San Francisco, CA", "New York, NY"),
        requires_sponsorship=False,
        min_base_salary=180000,
        excluded_companies=("Umbrella Corp",),
        target_titles=("Backend Engineer", "Staff Software Engineer"),
        excluded_title_keywords=("intern", "manager"),
    )
    assert profile.screening_answers == ScreeningAnswers(
        work_authorized=True,
        requires_sponsorship=False,
        notice_period="2 weeks",
        salary_expectation="190000 USD",
        willing_to_relocate=False,
        eeo_policy=EeoPolicy.DECLINE,
    )
    assert profile.custom_qa == (
        CustomQA(
            patterns=("why.*company", "why do you want to work"),
            answer="I enjoy building reliable local-first developer tools.",
        ),
    )

    with pytest.raises(FrozenInstanceError):
        profile.summary = "mutated"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        profile.experience[0].bullets[0].text = "mutated"  # type: ignore[misc]


def test_duplicate_bullet_id_fails_fast_naming_offending_field(tmp_path):
    payload = _complete_profile_payload()
    payload["projects"][0]["bullets"][0]["bullet_id"] = "exp-ae-1"
    profile_path = tmp_path / "duplicate.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    message = str(exc_info.value)
    assert "bullet_id" in message
    assert "exp-ae-1" in message
    assert "projects[0].bullets[0].bullet_id" in message


@pytest.mark.parametrize(
    ("section", "field", "bad_value", "expected_field"),
    [
        ("identity", "full_name", None, "identity.full_name"),
        ("identity", "email", "   ", "identity.email"),
        ("identity", "phone", None, "identity.phone"),
        ("identity", "location", "", "identity.location"),
        ("screening_answers", "work_authorized", None, "screening_answers.work_authorized"),
        ("screening_answers", "work_authorized", "yes", "screening_answers.work_authorized"),
        ("screening_answers", "requires_sponsorship", None, "screening_answers.requires_sponsorship"),
        ("screening_answers", "notice_period", "  ", "screening_answers.notice_period"),
        ("screening_answers", "salary_expectation", None, "screening_answers.salary_expectation"),
        ("screening_answers", "willing_to_relocate", None, "screening_answers.willing_to_relocate"),
        ("screening_answers", "eeo_policy", "invalid_policy", "screening_answers.eeo_policy"),
    ],
)
def test_missing_or_invalid_required_identity_and_screening_fields_fail_fast(
    tmp_path, section, field, bad_value, expected_field
):
    payload = _complete_profile_payload()
    if bad_value is None:
        payload[section].pop(field)
    else:
        payload[section][field] = bad_value

    profile_path = tmp_path / "invalid.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    assert expected_field in str(exc_info.value)


def test_malformed_json_or_missing_section_raises_profile_validation_error(tmp_path):
    bad_json_path = tmp_path / "bad.json"
    bad_json_path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ProfileValidationError):
        load_master_profile(bad_json_path)

    missing_section_path = tmp_path / "no_identity.json"
    payload = _complete_profile_payload()
    payload.pop("identity")
    missing_section_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(missing_section_path)
    assert "identity" in str(exc_info.value)


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_field"),
    [
        ("work_modes", ["telepathy"], "hard_constraints.work_modes"),
        ("work_modes", "remote", "hard_constraints.work_modes"),
        ("min_base_salary", -100, "hard_constraints.min_base_salary"),
        ("min_base_salary", True, "hard_constraints.min_base_salary"),
        ("min_base_salary", "180000", "hard_constraints.min_base_salary"),
        ("requires_sponsorship", "no", "hard_constraints.requires_sponsorship"),
        ("locations", [""], "hard_constraints.locations"),
        ("excluded_companies", [123], "hard_constraints.excluded_companies"),
        ("target_titles", ["   "], "hard_constraints.target_titles"),
        ("excluded_title_keywords", "intern", "hard_constraints.excluded_title_keywords"),
    ],
)
def test_malformed_hard_constraints_fail_fast_naming_offending_field(
    tmp_path, field, bad_value, expected_field
):
    payload = _complete_profile_payload()
    payload["hard_constraints"][field] = bad_value
    profile_path = tmp_path / "bad_constraints.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    assert expected_field in str(exc_info.value)


def test_non_object_hard_constraints_raises_validation_error(tmp_path):
    payload = _complete_profile_payload()
    payload["hard_constraints"] = ["remote"]
    profile_path = tmp_path / "bad_constraints_type.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    assert "hard_constraints" in str(exc_info.value)


@dataclass(frozen=True)
class _ListingWithMetadata(JobListing):
    location: str | None = None
    work_mode: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    offers_sponsorship: bool | None = None


def _make_listing(**overrides) -> _ListingWithMetadata:
    defaults = {
        "job_id": "gh-100",
        "title": "Staff Backend Engineer",
        "company": "Acme Robotics",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/100",
        "description": "Build resilient Python services.",
        "posted_at": datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        "source": "greenhouse",
        "location": "San Francisco, CA",
        "work_mode": "remote",
        "salary_min": 170000,
        "salary_max": 210000,
        "offers_sponsorship": True,
    }
    defaults.update(overrides)
    return _ListingWithMetadata(**defaults)


def test_evaluate_hard_constraints_accepts_compliant_listing_and_rejects_violations():
    constraints = HardConstraints(
        work_modes=(WorkMode.REMOTE, WorkMode.HYBRID),
        locations=("San Francisco, CA", "New York, NY"),
        requires_sponsorship=True,
        min_base_salary=180000,
        excluded_companies=("Umbrella Corp",),
        target_titles=("Backend Engineer", "Platform Engineer"),
        excluded_title_keywords=("intern", "manager"),
    )

    compliant = evaluate_hard_constraints(constraints, _make_listing())
    assert compliant == HardConstraintResult(passed=True, reasons=())

    rejected_company = evaluate_hard_constraints(
        constraints, _make_listing(company="umbrella corp")
    )
    assert rejected_company.passed is False
    assert any("company" in reason.lower() for reason in rejected_company.reasons)

    rejected_excluded_kw = evaluate_hard_constraints(
        constraints, _make_listing(title="Backend Engineering Manager")
    )
    assert rejected_excluded_kw.passed is False
    assert any("manager" in reason.lower() for reason in rejected_excluded_kw.reasons)

    rejected_title = evaluate_hard_constraints(
        constraints, _make_listing(title="iOS Designer")
    )
    assert rejected_title.passed is False
    assert any("title" in reason.lower() for reason in rejected_title.reasons)

    rejected_work_mode = evaluate_hard_constraints(
        constraints, _make_listing(work_mode="onsite")
    )
    assert rejected_work_mode.passed is False
    assert any("work_mode" in reason.lower() or "work mode" in reason.lower() for reason in rejected_work_mode.reasons)

    rejected_location = evaluate_hard_constraints(
        constraints, _make_listing(location="Austin, TX")
    )
    assert rejected_location.passed is False
    assert any("location" in reason.lower() for reason in rejected_location.reasons)

    rejected_salary = evaluate_hard_constraints(
        constraints, _make_listing(salary_min=140000, salary_max=175000)
    )
    assert rejected_salary.passed is False
    assert any("salary" in reason.lower() for reason in rejected_salary.reasons)

    rejected_sponsorship = evaluate_hard_constraints(
        constraints, _make_listing(offers_sponsorship=False)
    )
    assert rejected_sponsorship.passed is False
    assert any("sponsorship" in reason.lower() for reason in rejected_sponsorship.reasons)


def test_evaluate_hard_constraints_passes_through_missing_listing_fields():
    constraints = HardConstraints(
        work_modes=(WorkMode.REMOTE,),
        locations=("San Francisco, CA",),
        requires_sponsorship=True,
        min_base_salary=180000,
        excluded_companies=("Umbrella Corp",),
        target_titles=("Backend Engineer",),
        excluded_title_keywords=("intern",),
    )

    bare_listing = JobListing(
        job_id="gh-bare",
        title="Backend Engineer",
        company="Acme Robotics",
        apply_url="https://boards.greenhouse.io/acme/jobs/bare",
        description="Build Python services.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    none_metadata_listing = _make_listing(
        location=None,
        work_mode=None,
        salary_min=None,
        salary_max=None,
        offers_sponsorship=None,
    )
    overlapping_salary_band = _make_listing(salary_min=150000, salary_max=195000)

    assert evaluate_hard_constraints(constraints, bare_listing) == HardConstraintResult(
        passed=True, reasons=()
    )
    assert evaluate_hard_constraints(constraints, none_metadata_listing) == HardConstraintResult(
        passed=True, reasons=()
    )
    assert evaluate_hard_constraints(constraints, overlapping_salary_band) == HardConstraintResult(
        passed=True, reasons=()
    )


def test_resolve_screening_question_handles_typed_answers_custom_qa_and_refuses_synthesis(tmp_path):
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(_complete_profile_payload()), encoding="utf-8")
    profile = load_master_profile(profile_path)

    assert resolve_screening_question(
        profile, "Are you legally authorized to work in the United States?"
    ) == ScreeningResolution(answered=True, answer="Yes", source="screening_answers")

    assert resolve_screening_question(
        profile, "Will you now or in the future require visa sponsorship?"
    ) == ScreeningResolution(answered=True, answer="No", source="screening_answers")

    assert resolve_screening_question(
        profile, "What is your notice period?"
    ) == ScreeningResolution(answered=True, answer="2 weeks", source="screening_answers")

    assert resolve_screening_question(
        profile, "What are your salary expectations?"
    ) == ScreeningResolution(answered=True, answer="190000 USD", source="screening_answers")

    assert resolve_screening_question(
        profile, "Are you willing to relocate for this role?"
    ) == ScreeningResolution(answered=True, answer="No", source="screening_answers")

    assert resolve_screening_question(
        profile, "Veteran Status (Voluntary Self-Identification)"
    ) == ScreeningResolution(
        answered=True, answer="Decline to self-identify", source="screening_answers"
    )

    assert resolve_screening_question(
        profile, "Why do you want to work at Analytical Engines?"
    ) == ScreeningResolution(
        answered=True,
        answer="I enjoy building reliable local-first developer tools.",
        source="custom_qa",
    )

    assert resolve_screening_question(
        profile, "Are you bound by a non-compete agreement with a former employer?"
    ) == ScreeningResolution(answered=False, answer=None, source=None)

    assert resolve_screening_question(
        profile, "Have you ever been convicted of a felony?"
    ) == ScreeningResolution(answered=False, answer=None, source=None)

    ask_human_payload = _complete_profile_payload()
    ask_human_payload["screening_answers"]["eeo_policy"] = "ask_human"
    ask_human_path = tmp_path / "ask_human.json"
    ask_human_path.write_text(json.dumps(ask_human_payload), encoding="utf-8")
    ask_human_profile = load_master_profile(ask_human_path)

    assert resolve_screening_question(
        ask_human_profile, "Gender Identity (EEO)"
    ) == ScreeningResolution(answered=False, answer=None, source=None)


def test_invalid_custom_qa_pattern_fails_fast(tmp_path):
    payload = _complete_profile_payload()
    payload["custom_qa"] = [{"patterns": ["[unclosed"], "answer": "Valid answer"}]
    profile_path = tmp_path / "bad_custom_qa.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    assert "custom_qa[0].patterns" in str(exc_info.value)


def test_committed_example_template_passes_master_profile_validation():
    repo_root = Path(__file__).resolve().parent.parent
    example_path = repo_root / "master_profile.example.json"

    profile = load_master_profile(example_path)

    assert isinstance(profile, MasterProfile)
    assert profile.experience
    assert any(bullet.metrics for exp in profile.experience for bullet in exp.bullets)
    assert profile.skills
    assert profile.hard_constraints.work_modes
    assert profile.custom_qa


@pytest.mark.parametrize(
    ("mutator", "expected_field"),
    [
        (lambda p: p["experience"][0]["bullets"][0].__setitem__("priority", "high"), "priority"),
        (lambda p: p["experience"][0]["bullets"][0].__setitem__("priority", True), "priority"),
        (lambda p: p["experience"][0]["bullets"][0].__setitem__("tags", "python"), "tags"),
        (lambda p: p["experience"][0]["bullets"][0].__setitem__("metrics", "42%"), "metrics"),
        (lambda p: p["identity"].__setitem__("other_links", "https://ada.dev"), "other_links"),
        (lambda p: p.__setitem__("skills", "Python"), "skills"),
        (lambda p: p.__setitem__("summary", 123), "summary"),
        (lambda p: p.__setitem__("experience", "none"), "experience"),
        (lambda p: p["experience"][0].__setitem__("bullets", "bad-bullets"), "bullets"),
        (lambda p: p["experience"][0].__setitem__("bullets", [123]), "bullets"),
    ],
)
def test_unvalidated_profile_fields_and_containers_raise_profile_validation_error(
    tmp_path, mutator, expected_field
):
    payload = _complete_profile_payload()
    mutator(payload)
    profile_path = tmp_path / "bad_types.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ProfileValidationError) as exc_info:
        load_master_profile(profile_path)

    assert expected_field in str(exc_info.value)


def test_null_optional_profile_lists_default_to_empty_tuples(tmp_path):
    payload = _complete_profile_payload()
    payload["skills"] = None
    payload["summary"] = None
    payload["identity"]["other_links"] = None
    payload["experience"][0]["bullets"] = None
    profile_path = tmp_path / "null_optionals.json"
    profile_path.write_text(json.dumps(payload), encoding="utf-8")

    profile = load_master_profile(profile_path)
    assert profile.skills == ()
    assert profile.summary is None
    assert profile.identity.other_links == ()
    assert profile.experience[0].bullets == ()


def test_real_job_listing_supports_offers_sponsorship_and_boundary_excluded_keywords():
    constraints = HardConstraints(
        requires_sponsorship=True,
        excluded_title_keywords=("intern",),
    )

    no_sponsor = JobListing(
        job_id="real-1",
        title="Internal Tools Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/real-1",
        description="Build internal developer tooling.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        offers_sponsorship=False,
    )
    res_no_sponsor = evaluate_hard_constraints(constraints, no_sponsor)
    assert res_no_sponsor.passed is False
    assert any("sponsorship" in reason.lower() for reason in res_no_sponsor.reasons)

    # "intern" must NOT match "Internal Tools Engineer"
    internal_tools = JobListing(
        job_id="real-2",
        title="Internal Tools Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/real-2",
        description="Build internal developer tooling.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        offers_sponsorship=True,
    )
    assert evaluate_hard_constraints(constraints, internal_tools).passed is True

    # "intern" MUST still reject "Backend Engineering Intern"
    intern_role = JobListing(
        job_id="real-3",
        title="Backend Engineering Intern",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/real-3",
        description="Summer internship.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        offers_sponsorship=True,
    )
    assert evaluate_hard_constraints(constraints, intern_role).passed is False
