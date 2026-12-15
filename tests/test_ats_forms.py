"""Tests for ATS form automation seams (#16)."""

from __future__ import annotations

from typing import Any

from jobbot._ats_forms import match_option, resolve_identity_text
from jobbot.profile import CandidateIdentity


def test_match_option_does_not_match_no_to_none_not_applicable_or_no_preference() -> None:
    unrelated_options = [
        {"value": "none", "text": "None"},
        {"value": "na", "text": "Not applicable"},
        {"value": "nopref", "text": "I have no preference"},
    ]
    assert match_option(unrelated_options, "No") is None

    # Still matches genuine "No" variants
    real_options = [
        {"value": "yes", "text": "Yes, I am authorized"},
        {"value": "no", "text": "No, I will require sponsorship"},
    ]
    assert match_option(real_options, "No") == real_options[1]
    assert match_option(real_options, "Yes") == real_options[0]


def test_resolve_identity_text_avoids_unrelated_company_or_office_fields() -> None:
    identity = CandidateIdentity(
        full_name="Alex Rivera",
        email="alex@example.com",
        phone="+1-555-0100",
        location="San Francisco, CA",
        portfolio_url="https://alexrivera.example.dev",
    )

    assert (
        resolve_identity_text(
            identity,
            {"label": "Company website", "id": "company_website", "name": "company_website"},
        )
        is None
    )
    assert (
        resolve_identity_text(
            identity,
            {
                "label": "Preferred office location",
                "id": "preferred_office_location",
                "name": "preferred_office_location",
            },
        )
        is None
    )

    # Genuine candidate fields still resolve
    assert (
        resolve_identity_text(
            identity,
            {"label": "Personal Website", "id": "field_website", "name": "website"},
        )
        == "https://alexrivera.example.dev"
    )
    assert (
        resolve_identity_text(
            identity,
            {"label": "Current location", "id": "input-location", "name": "location"},
        )
        == "San Francisco, CA"
    )


async def test_ashby_and_lever_wait_for_spa_form_hydration_before_giving_up(tmp_path) -> None:
    from datetime import datetime, timezone
    from jobbot.ashby_submitter import AshbySubmitter
    from jobbot.lever_submitter import LeverSubmitter
    from jobbot.models import Application, ApplicationStatus, JobListing, ProvenanceReport, SubmissionMode, TailoredPackage
    from jobbot.profile import EeoPolicy, HardConstraints, MasterProfile, ScreeningAnswers
    from jobbot.submission import ATSSubmissionStatus, SubmissionRequest

    resume_pdf = tmp_path / "resume.pdf"
    cover_pdf = tmp_path / "cover.pdf"
    cover_txt = tmp_path / "cover.txt"
    pkg_json = tmp_path / "pkg.json"
    resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_txt.write_text("Dear team,", encoding="utf-8")
    pkg_json.write_text("{}", encoding="utf-8")

    profile = MasterProfile(
        identity=CandidateIdentity(
            full_name="Alex Rivera",
            email="alex@example.com",
            phone="555-0100",
            location="Remote",
        ),
        summary="Backend engineer",
        skills=("Python",),
        experience=(),
        projects=(),
        education=(),
        hard_constraints=HardConstraints(),
        screening_answers=ScreeningAnswers(
            work_authorized=True,
            requires_sponsorship=False,
            willing_to_relocate=False,
            salary_expectation=None,
            notice_period=None,
            eeo_policy=EeoPolicy.DECLINE,
        ),
    )
    package = TailoredPackage(
        resume_pdf_path=resume_pdf,
        cover_letter_pdf_path=cover_pdf,
        cover_letter_txt_path=cover_txt,
        package_json_path=pkg_json,
        provenance_report=ProvenanceReport(passed=True),
    )

    class _FakeLocator:
        def __init__(self, page: "_SpaFakePage", selector: str) -> None:
            self._page = page
            self._selector = selector

        @property
        def first(self) -> "_FakeLocator":
            return self

        async def count(self) -> int:
            if not self._page.hydrated:
                return 0
            if "form" in self._selector and "trigger" not in self._selector:
                return 1
            return 0

        async def wait_for(self, *, state: str = "visible", timeout: int = 5000) -> None:
            self._page.wait_calls.append((self._selector, state, timeout))
            self._page.hydrated = True

        async def is_visible(self) -> bool:
            return True

        async def fill(self, value: str) -> None:
            self._page.filled[self._selector] = value

        async def click(self) -> None:
            pass

    class _SpaFakePage:
        def __init__(self) -> None:
            self.url = "https://jobs.ashbyhq.com/acme/1/application"
            self.hydrated = False
            self.wait_calls: list[tuple[str, str, int]] = []
            self.filled: dict[str, str] = {}
            self.discover_calls = 0

        async def goto(self, url: str, *, wait_until: str = "domcontentloaded") -> None:
            self.url = url

        async def wait_for_load_state(self, state: str) -> None:
            pass

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(self, selector)

        def get_by_role(self, role: str, name: Any = None) -> _FakeLocator:
            return _FakeLocator(self, f"role:{role}")

        async def evaluate(self, script: str) -> Any:
            if "captchaSelectors" in script:
                return None
            if "confirmationSelectors" in script:
                return {"kind": "confirmed", "text": "Application received"}
            if "querySelectorAll" in script:
                self.discover_calls += 1
                assert self.hydrated, "SPA form must hydrate before control discovery"
                if self.discover_calls == 1:
                    return [
                        {
                            "selector": "[data-jobbot-idx='jb-0']",
                            "tag": "input",
                            "type": "text",
                            "id": "_systemfield_name",
                            "name": "_systemfield_name",
                            "label": "Full Name",
                            "required": True,
                            "hasValue": False,
                            "options": [],
                        }
                    ]
                # Second pass reveals a conditional required field after filling pass 1
                return [
                    {
                        "selector": "[data-jobbot-idx='jb-0']",
                        "tag": "input",
                        "type": "text",
                        "id": "_systemfield_name",
                        "name": "_systemfield_name",
                        "label": "Full Name",
                        "required": True,
                        "hasValue": True,
                        "options": [],
                    },
                    {
                        "selector": "[data-jobbot-idx='jb-1']",
                        "tag": "input",
                        "type": "text",
                        "id": "conditional_req",
                        "name": "conditional_req",
                        "label": "Referred By Employee Email",
                        "required": True,
                        "hasValue": False,
                        "options": [],
                    },
                ]
            return None

        async def screenshot(self, **kwargs: Any) -> None:
            pass

    for submitter, url in (
        (AshbySubmitter(), "https://jobs.ashbyhq.com/acme/1/application"),
        (LeverSubmitter(), "https://jobs.lever.co/acme/1/apply"),
    ):
        page = _SpaFakePage()
        listing = JobListing(
            job_id="spa-1",
            title="Engineer",
            company="Acme",
            apply_url=url,
            description="desc",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source=submitter.adapter_name,
        )
        req = SubmissionRequest(
            application=Application(
                application_id="app-spa",
                listing=listing,
                status=ApplicationStatus.SUBMISSION,
            ),
            profile=profile,
            tailored_package=package,
            mode=SubmissionMode.LIVE,
            page=page,
            artifacts_dir=tmp_path,
            pre_submit_screenshot_path=tmp_path / "pre.png",
            confirmation_screenshot_path=tmp_path / "conf.png",
        )
        result = await submitter.submit(req)
        assert page.wait_calls, f"{submitter.adapter_name} must wait for SPA form hydration"
        assert result.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert result.handoff_reason == "unmapped_required_fields"
        assert "Referred By Employee Email" in result.missing_fields
