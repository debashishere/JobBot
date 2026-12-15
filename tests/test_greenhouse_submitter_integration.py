"""Real Playwright Chromium integration tests for GreenhouseSubmitter against HTML fixtures."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobbot import (
    ATSSubmissionStatus,
    Application,
    ApplicationStatus,
    GreenhouseSubmitter,
    JobListing,
    MasterProfile,
    ProvenanceReport,
    SubmissionMode,
    SubmissionRequest,
    TailoredPackage,
    load_master_profile,
    open_persistent_browser_context,
)


pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_example_profile() -> MasterProfile:
    return load_master_profile(REPO_ROOT / "master_profile.example.json")


def _make_request(
    tmp_path: Path,
    *,
    page: object,
    mode: SubmissionMode,
    apply_url: str = "https://boards.greenhouse.io/acme/jobs/123",
    profile: MasterProfile | None = None,
    with_cover_letter_txt: bool = True,
) -> SubmissionRequest:
    app_id = "app-gh-1"
    artifacts_dir = tmp_path / "artifacts" / app_id
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = artifacts_dir / "resume.pdf"
    cover_pdf = artifacts_dir / "cover_letter.pdf"
    cover_txt = artifacts_dir / "cover_letter.txt"
    package_json = artifacts_dir / "package.json"

    resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    if with_cover_letter_txt:
        cover_txt.write_text("Dear Acme Hiring Team,\nI look forward to building reliable systems.", encoding="utf-8")
    else:
        cover_txt.write_text("", encoding="utf-8")
    package_json.write_text("{}", encoding="utf-8")

    listing = JobListing(
        job_id="123",
        title="Senior Backend Engineer",
        company="Acme Corp",
        apply_url=apply_url,
        description="Build reliable Python services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    package = TailoredPackage(
        resume_pdf_path=resume_pdf,
        cover_letter_pdf_path=cover_pdf,
        cover_letter_txt_path=cover_txt,
        package_json_path=package_json,
        provenance_report=ProvenanceReport(passed=True),
    )
    application = Application(
        application_id=app_id,
        listing=listing,
        status=ApplicationStatus.SUBMISSION,
        tailored_package=package.to_dict(),
    )
    return SubmissionRequest(
        application=application,
        profile=_load_example_profile() if profile is None else profile,
        tailored_package=package,
        mode=mode,
        page=page,
        artifacts_dir=artifacts_dir,
        pre_submit_screenshot_path=artifacts_dir / "pre_submit.png",
        confirmation_screenshot_path=artifacts_dir / "confirmation.png",
    )


_BASIC_GREENHOUSE_HTML = """<!doctype html>
<html>
  <head><title>Apply for Senior Backend Engineer at Acme</title></head>
  <body>
    <main id="main">
      <h1>Senior Backend Engineer</h1>
      <form id="application_form" action="https://boards.greenhouse.io/acme/jobs/123/confirmation" method="post">
        <div class="field">
          <label for="first_name">First Name <span class="asterisk">*</span></label>
          <input id="first_name" name="job_application[first_name]" type="text" required />
        </div>
        <div class="field">
          <label for="last_name">Last Name <span class="asterisk">*</span></label>
          <input id="last_name" name="job_application[last_name]" type="text" required />
        </div>
        <div class="field">
          <label for="email">Email <span class="asterisk">*</span></label>
          <input id="email" name="job_application[email]" type="email" required />
        </div>
        <div class="field">
          <label for="phone">Phone <span class="asterisk">*</span></label>
          <input id="phone" name="job_application[phone]" type="tel" required />
        </div>
        <div class="field">
          <label for="job_application_location">Location (City)</label>
          <input id="job_application_location" name="job_application[location]" type="text" />
        </div>
        <div class="field">
          <label for="resume">Resume/CV <span class="asterisk">*</span></label>
          <input id="resume" name="job_application[resume]" type="file" accept=".pdf,.doc,.docx" required />
        </div>
        <div class="field">
          <label for="cover_letter">Cover Letter</label>
          <input id="cover_letter" name="job_application[cover_letter]" type="file" accept=".pdf,.doc,.docx" />
        </div>
        <div class="field">
          <label for="cover_letter_text">Cover Letter (Paste Text)</label>
          <textarea id="cover_letter_text" name="job_application[cover_letter_text]"></textarea>
        </div>
        <div class="field">
          <label for="question_linkedin">LinkedIn Profile</label>
          <input id="question_linkedin" name="job_application[answers_attributes][0][text_value]" type="text" />
        </div>
        <div class="field">
          <label for="question_github">GitHub URL</label>
          <input id="question_github" name="job_application[answers_attributes][1][text_value]" type="text" />
        </div>
        <div class="field">
          <label for="question_website">Portfolio Website</label>
          <input id="question_website" name="job_application[answers_attributes][2][text_value]" type="text" />
        </div>
        <button id="submit_app" type="submit">Submit Application</button>
      </form>
    </main>
    <script>
      window.__submitted = false;
      document.getElementById("application_form").addEventListener("submit", () => {
        window.__submitted = true;
      });
    </script>
  </body>
</html>
"""


async def test_greenhouse_fills_identity_uploads_and_pauses_before_submit(tmp_path: Path) -> None:
    apply_url = "https://boards.greenhouse.io/acme/jobs/123"
    browser_dir = tmp_path / "browser-profile"

    async with open_persistent_browser_context(browser_dir, headless=True) as context:
        page = await context.new_page()

        async def _serve_fixture(route):
            await route.fulfill(status=200, content_type="text/html", body=_BASIC_GREENHOUSE_HTML)

        await page.route(apply_url, _serve_fixture)
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
        )

        result = await GreenhouseSubmitter().submit(request)

        values = await page.evaluate(
            """() => ({
                firstName: document.getElementById('first_name').value,
                lastName: document.getElementById('last_name').value,
                email: document.getElementById('email').value,
                phone: document.getElementById('phone').value,
                location: document.getElementById('job_application_location').value,
                resumeFile: document.getElementById('resume').files[0]?.name || null,
                coverFile: document.getElementById('cover_letter').files[0]?.name || null,
                coverText: document.getElementById('cover_letter_text').value,
                linkedin: document.getElementById('question_linkedin').value,
                github: document.getElementById('question_github').value,
                website: document.getElementById('question_website').value,
                submitted: window.__submitted,
            })"""
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert result.final_url == apply_url
    assert result.pre_submit_screenshot_path == request.pre_submit_screenshot_path
    assert request.pre_submit_screenshot_path.is_file()
    assert not request.confirmation_screenshot_path.exists()

    assert values == {
        "firstName": "Alex",
        "lastName": "Rivera",
        "email": "alex.rivera@example.com",
        "phone": "+1-555-0142",
        "location": "San Francisco, CA",
        "resumeFile": "resume.pdf",
        "coverFile": "cover_letter.pdf",
        "coverText": "Dear Acme Hiring Team,\nI look forward to building reliable systems.",
        "linkedin": "https://www.linkedin.com/in/alex-rivera-example",
        "github": "https://github.com/alex-rivera-example",
        "website": "https://alexrivera.example.dev",
        "submitted": False,
    }


_SCREENING_QA_GREENHOUSE_HTML = """<!doctype html>
<html>
  <head><title>Apply for Staff Engineer at Acme</title></head>
  <body>
    <form id="application_form" action="https://boards.greenhouse.io/acme/jobs/456/confirmation" method="post">
      <div class="field">
        <label for="first_name">First Name <span class="asterisk">*</span></label>
        <input id="first_name" name="job_application[first_name]" type="text" required />
      </div>
      <div class="field">
        <label for="last_name">Last Name <span class="asterisk">*</span></label>
        <input id="last_name" name="job_application[last_name]" type="text" required />
      </div>
      <div class="field">
        <label for="email">Email <span class="asterisk">*</span></label>
        <input id="email" name="job_application[email]" type="email" required />
      </div>
      <div class="field">
        <label for="phone">Phone <span class="asterisk">*</span></label>
        <input id="phone" name="job_application[phone]" type="tel" required />
      </div>
      <div class="field">
        <label for="resume">Resume/CV <span class="asterisk">*</span></label>
        <input id="resume" name="job_application[resume]" type="file" required />
      </div>

      <div class="field">
        <label for="q_work_auth">Are you legally authorized to work in the United States? <span class="asterisk">*</span></label>
        <select id="q_work_auth" name="job_application[answers_attributes][0][boolean_value]" required>
          <option value="">Please select</option>
          <option value="1">Yes</option>
          <option value="0">No</option>
        </select>
      </div>

      <fieldset class="field">
        <legend>Will you now or in the future require sponsorship for employment visa status? <span class="asterisk">*</span></legend>
        <label><input type="radio" name="q_sponsor" value="1" required /> Yes</label>
        <label><input type="radio" name="q_sponsor" value="0" required /> No</label>
      </fieldset>

      <div class="field">
        <label for="q_notice">What is your notice period? <span class="asterisk">*</span></label>
        <input id="q_notice" name="job_application[answers_attributes][2][text_value]" type="text" required />
      </div>

      <div class="field">
        <label for="q_salary">Desired compensation expectation <span class="asterisk">*</span></label>
        <input id="q_salary" name="job_application[answers_attributes][3][text_value]" type="text" required />
      </div>

      <div class="field">
        <label for="q_relocate">Are you willing to relocate? <span class="asterisk">*</span></label>
        <select id="q_relocate" name="job_application[answers_attributes][4][boolean_value]" required>
          <option value="">Please select</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </select>
      </div>

      <div class="field">
        <label for="q_eeo">Voluntary Self-Identification - Gender Identity</label>
        <select id="q_eeo" name="job_application[gender]">
          <option value="">Select...</option>
          <option value="male">Male</option>
          <option value="female">Female</option>
          <option value="decline">Decline to self-identify</option>
        </select>
      </div>

      <div class="field">
        <label for="q_why">Why do you want to work at Acme Corp? <span class="asterisk">*</span></label>
        <textarea id="q_why" name="job_application[answers_attributes][5][text_value]" required></textarea>
      </div>

      <div class="field">
        <label for="q_pronouns">Preferred pronouns</label>
        <input id="q_pronouns" name="job_application[answers_attributes][6][text_value]" type="text" />
      </div>

      <div class="field">
        <label for="q_privacy">
          <input id="q_privacy" name="job_application[answers_attributes][7][boolean_value]" type="checkbox" value="1" />
          Confirm you agree to our candidate privacy notice
        </label>
      </div>

      <div class="field">
        <label for="q_optional_ref">How did you hear about this opening?</label>
        <input id="q_optional_ref" name="job_application[answers_attributes][8][text_value]" type="text" />
      </div>

      <button id="submit_app" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""


async def test_greenhouse_maps_screening_answers_and_custom_qa_across_control_types(
    tmp_path: Path,
) -> None:
    from dataclasses import replace
    from jobbot import CustomQA

    apply_url = "https://boards.greenhouse.io/acme/jobs/456"
    browser_dir = tmp_path / "browser-profile"
    base_profile = _load_example_profile()
    profile = replace(
        base_profile,
        custom_qa=base_profile.custom_qa
        + (CustomQA(patterns=("privacy notice",), answer="Yes"),),
    )

    async with open_persistent_browser_context(browser_dir, headless=True) as context:
        page = await context.new_page()

        async def _serve_fixture(route):
            await route.fulfill(
                status=200,
                content_type="text/html",
                body=_SCREENING_QA_GREENHOUSE_HTML,
            )

        await page.route(apply_url, _serve_fixture)
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
            profile=profile,
        )

        result = await GreenhouseSubmitter().submit(request)
        answers = await page.evaluate(
            """() => ({
                workAuth: document.getElementById('q_work_auth').value,
                sponsorChecked: document.querySelector('input[name="q_sponsor"]:checked')?.value || null,
                notice: document.getElementById('q_notice').value,
                salary: document.getElementById('q_salary').value,
                relocate: document.getElementById('q_relocate').value,
                eeo: document.getElementById('q_eeo').value,
                why: document.getElementById('q_why').value,
                pronouns: document.getElementById('q_pronouns').value,
                privacyChecked: document.getElementById('q_privacy').checked,
                optionalRef: document.getElementById('q_optional_ref').value,
            })"""
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert answers == {
        "workAuth": "1",
        "sponsorChecked": "0",
        "notice": "2 weeks",
        "salary": "185000 USD",
        "relocate": "no",
        "eeo": "decline",
        "why": (
            "I enjoy building dependable backend systems and practical developer "
            "tools with clear observability."
        ),
        "pronouns": "they/them",
        "privacyChecked": True,
        "optionalRef": "",
    }


_UNMAPPED_REQUIRED_HTML = """<!doctype html>
<html>
  <body>
    <form id="application_form" action="https://boards.greenhouse.io/acme/jobs/789/confirmation" method="post">
      <div class="field">
        <label for="first_name">First Name <span class="asterisk">*</span></label>
        <input id="first_name" name="job_application[first_name]" type="text" required />
      </div>
      <div class="field">
        <label for="last_name">Last Name <span class="asterisk">*</span></label>
        <input id="last_name" name="job_application[last_name]" type="text" required />
      </div>
      <div class="field">
        <label for="email">Email <span class="asterisk">*</span></label>
        <input id="email" name="job_application[email]" type="email" required />
      </div>
      <div class="field">
        <label for="phone">Phone <span class="asterisk">*</span></label>
        <input id="phone" name="job_application[phone]" type="tel" required />
      </div>
      <div class="field">
        <label for="resume">Resume/CV <span class="asterisk">*</span></label>
        <input id="resume" name="job_application[resume]" type="file" required />
      </div>
      <div class="field">
        <label for="q_clearance">What is your security clearance level? <span class="asterisk">*</span></label>
        <input id="q_clearance" name="job_application[answers_attributes][0][text_value]" type="text" required />
      </div>
      <div class="field">
        <label for="q_optional">Optional note</label>
        <input id="q_optional" name="job_application[answers_attributes][1][text_value]" type="text" />
      </div>
      <button id="submit_app" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""

_CAPTCHA_HTML = """<!doctype html>
<html>
  <body>
    <form id="application_form" action="https://boards.greenhouse.io/acme/jobs/790/confirmation" method="post">
      <div class="field">
        <label for="first_name">First Name *</label>
        <input id="first_name" type="text" required />
      </div>
      <div class="g-recaptcha" data-sitekey="test-site-key"></div>
      <button id="submit_app" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""

_VERIFICATION_HTML = """<!doctype html>
<html>
  <body>
    <main>
      <h1>Verify your identity</h1>
      <p>Please enter the verification code sent to your email address.</p>
      <form id="verification_form" method="post">
        <label for="security_code">Security Code *</label>
        <input id="security_code" name="security_code" type="text" required />
        <button type="submit">Verify</button>
      </form>
    </main>
  </body>
</html>
"""


async def test_greenhouse_triggers_human_handoff_for_unmapped_required_captcha_and_verification(
    tmp_path: Path,
) -> None:
    from contextlib import asynccontextmanager
    from jobbot import (
        ApprovalDecision,
        DurableJobQueue,
        HumanHandoffController,
        submit_applications,
    )

    browser_dir = tmp_path / "browser-profile"

    # 1. Unmapped required question via full submit_applications runtime + HumanHandoffController
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    unmapped_url = "https://boards.greenhouse.io/acme/jobs/789"
    prompts_seen: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="789",
            title="Security Engineer",
            company="Acme Corp",
            apply_url=unmapped_url,
            description="Security systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
        )
        app = (await queue.enqueue_listing(listing)).application
        await queue.claim_next(
            __import__("jobbot").Stage.MATCHING,
            worker_id="m1",
        )
        await queue.complete_stage(
            app.application_id,
            stage=__import__("jobbot").Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(
            __import__("jobbot").Stage.TAILORING,
            worker_id="t1",
        )
        app_dir = artifacts_dir / app.application_id
        app_dir.mkdir(parents=True, exist_ok=True)
        resume_pdf = app_dir / "resume.pdf"
        cover_pdf = app_dir / "cover_letter.pdf"
        cover_txt = app_dir / "cover_letter.txt"
        package_json = app_dir / "package.json"
        resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_txt.write_text("Dear Acme,", encoding="utf-8")
        package_json.write_text("{}", encoding="utf-8")
        pkg = TailoredPackage(
            resume_pdf_path=resume_pdf,
            cover_letter_pdf_path=cover_pdf,
            cover_letter_txt_path=cover_txt,
            package_json_path=package_json,
            provenance_report=ProvenanceReport(passed=True),
        )
        await queue.complete_stage(
            app.application_id,
            stage=__import__("jobbot").Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload=pkg,
        )
        await queue.record_approval(app.application_id, ApprovalDecision.APPROVE)

        @asynccontextmanager
        async def _routed_headless_context(user_data_dir: Path | str, *, headless: bool = False, **kwargs):
            async with open_persistent_browser_context(user_data_dir, headless=True) as ctx:
                await ctx.route(
                    unmapped_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=_UNMAPPED_REQUIRED_HTML,
                    ),
                )
                yield ctx

        outputs: list[str] = []
        controller = HumanHandoffController(
            prompt=lambda text: (prompts_seen.append(text), "k")[1],
            output=outputs.append,
        )
        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_dir,
            handoff_controller=controller,
            output=outputs.append,
            browser_context_provider=_routed_headless_context,
        )
        after = await queue.get_application(app.application_id)

    rendered = "\n".join(outputs)
    assert summary.skipped == 1
    assert summary.submitted == 0
    assert after.status == ApplicationStatus.SKIPPED
    assert "What is your security clearance level?" in rendered
    assert "unmapped_required_fields" in rendered
    assert len(prompts_seen) == 1

    # 2. CAPTCHA and verification prompts directly at GreenhouseSubmitter seam
    async with open_persistent_browser_context(tmp_path / "browser-2", headless=True) as ctx:
        page = await ctx.new_page()
        captcha_url = "https://boards.greenhouse.io/acme/jobs/790"
        await page.route(
            captcha_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=_CAPTCHA_HTML),
        )
        captcha_req = _make_request(
            tmp_path / "c1",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=captcha_url,
        )
        captcha_res = await GreenhouseSubmitter().submit(captcha_req)
        assert captcha_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert captcha_res.handoff_reason == "captcha_detected"

        verify_url = "https://boards.greenhouse.io/acme/jobs/791"
        await page.route(
            verify_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_VERIFICATION_HTML,
            ),
        )
        verify_req = _make_request(
            tmp_path / "c2",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await GreenhouseSubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"


_CONFIRMATION_HTML = """<!doctype html>
<html>
  <head><title>Application Confirmation</title></head>
  <body>
    <main>
      <div id="application_confirmation">
        <h1>Thank you for applying</h1>
        <p>Your application for Staff Python Engineer at Acme Corp has been received.</p>
      </div>
    </main>
  </body>
</html>
"""

_VALIDATION_ERROR_HTML = """<!doctype html>
<html>
  <body>
    <form id="application_form" action="https://boards.greenhouse.io/acme/jobs/998/confirmation" method="post">
      <div class="flash-error">Please fix the errors below before submitting.</div>
      <div class="field field_with_errors">
        <label for="first_name">First Name *</label>
        <input id="first_name" type="text" required />
        <span class="error-message">Invalid input</span>
      </div>
      <button id="submit_app" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""


async def test_greenhouse_live_submission_captures_confirmation_and_persists_outcome(
    tmp_path: Path,
) -> None:
    from contextlib import asynccontextmanager
    from jobbot import (
        ApprovalDecision,
        DurableJobQueue,
        Stage,
        SubmissionOutcome,
        SubmissionRunSummary,
        submit_applications,
    )

    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_dir = tmp_path / "browser-profile"
    apply_url = "https://boards.greenhouse.io/acme/jobs/999"
    confirmation_url = f"{apply_url}/confirmation"
    live_form_html = _BASIC_GREENHOUSE_HTML.replace(
        "https://boards.greenhouse.io/acme/jobs/123/confirmation",
        confirmation_url,
    )

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="999",
            title="Staff Python Engineer",
            company="Acme Corp",
            apply_url=apply_url,
            description="Python asyncio systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="greenhouse",
        )
        app = (await queue.enqueue_listing(listing)).application
        await queue.claim_next(Stage.MATCHING, worker_id="m1")
        await queue.complete_stage(
            app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(Stage.TAILORING, worker_id="t1")
        app_dir = artifacts_dir / app.application_id
        app_dir.mkdir(parents=True, exist_ok=True)
        resume_pdf = app_dir / "resume.pdf"
        cover_pdf = app_dir / "cover_letter.pdf"
        cover_txt = app_dir / "cover_letter.txt"
        package_json = app_dir / "package.json"
        resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_txt.write_text("Dear Acme,", encoding="utf-8")
        package_json.write_text("{}", encoding="utf-8")
        pkg = TailoredPackage(
            resume_pdf_path=resume_pdf,
            cover_letter_pdf_path=cover_pdf,
            cover_letter_txt_path=cover_txt,
            package_json_path=package_json,
            provenance_report=ProvenanceReport(passed=True),
        )
        await queue.complete_stage(
            app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload=pkg,
        )
        await queue.record_approval(app.application_id, ApprovalDecision.APPROVE)

        @asynccontextmanager
        async def _routed_headless_context(user_data_dir: Path | str, *, headless: bool = False, **kwargs):
            async with open_persistent_browser_context(user_data_dir, headless=True) as ctx:
                await ctx.route(
                    apply_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=live_form_html,
                    ),
                )
                await ctx.route(
                    confirmation_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=_CONFIRMATION_HTML,
                    ),
                )
                yield ctx

        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_dir,
            mode=SubmissionMode.LIVE,
            browser_context_provider=_routed_headless_context,
        )
        submitted_app = await queue.get_application(app.application_id)

    assert summary == SubmissionRunSummary(
        claimed=1,
        submitted=1,
        pre_submit_paused=0,
        skipped=0,
        failed=0,
        unsupported_ats=0,
    )
    expected_confirmation_png = artifacts_dir / app.application_id / "confirmation.png"
    assert expected_confirmation_png.is_file()
    assert not (artifacts_dir / app.application_id / "pre_submit.png").exists()
    assert submitted_app.status == ApplicationStatus.SUBMITTED

    outcome = submitted_app.get_submission_outcome()
    assert isinstance(outcome, SubmissionOutcome)
    assert outcome.ats_adapter == "greenhouse"
    assert outcome.mode == SubmissionMode.LIVE
    assert outcome.final_url == confirmation_url
    assert outcome.confirmation_text is not None
    assert "Thank you for applying" in outcome.confirmation_text
    assert outcome.submitted_at is not None
    assert outcome.confirmation_screenshot_path == expected_confirmation_png


async def test_greenhouse_live_submission_handles_validation_error_and_post_submit_verification(
    tmp_path: Path,
) -> None:
    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as ctx:
        page = await ctx.new_page()

        err_url = "https://boards.greenhouse.io/acme/jobs/998"
        err_submit_url = f"{err_url}/confirmation"
        err_form_html = _BASIC_GREENHOUSE_HTML.replace(
            "https://boards.greenhouse.io/acme/jobs/123/confirmation",
            err_submit_url,
        )
        await page.route(
            err_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=err_form_html),
        )
        await page.route(
            err_submit_url,
            lambda route: route.fulfill(
                status=422,
                content_type="text/html",
                body=_VALIDATION_ERROR_HTML,
            ),
        )
        err_req = _make_request(
            tmp_path / "err",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=err_url,
        )
        err_res = await GreenhouseSubmitter().submit(err_req)
        assert err_res.status == ATSSubmissionStatus.FAILED
        assert err_res.error is not None
        assert "Please fix the errors below" in err_res.error

        verify_url = "https://boards.greenhouse.io/acme/jobs/997"
        verify_submit_url = f"{verify_url}/confirmation"
        verify_form_html = _BASIC_GREENHOUSE_HTML.replace(
            "https://boards.greenhouse.io/acme/jobs/123/confirmation",
            verify_submit_url,
        )
        await page.route(
            verify_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=verify_form_html),
        )
        await page.route(
            verify_submit_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_VERIFICATION_HTML,
            ),
        )
        verify_req = _make_request(
            tmp_path / "verify",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await GreenhouseSubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"
