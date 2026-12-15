"""Real Playwright Chromium integration tests for AshbySubmitter against HTML fixtures."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobbot import (
    ATSSubmissionStatus,
    Application,
    ApplicationStatus,
    AshbySubmitter,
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
    apply_url: str = "https://jobs.ashbyhq.com/acme/role-123/application",
    profile: MasterProfile | None = None,
    with_cover_letter_txt: bool = True,
) -> SubmissionRequest:
    app_id = "app-ashby-1"
    artifacts_dir = tmp_path / "artifacts" / app_id
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = artifacts_dir / "resume.pdf"
    cover_pdf = artifacts_dir / "cover_letter.pdf"
    cover_txt = artifacts_dir / "cover_letter.txt"
    package_json = artifacts_dir / "package.json"

    resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    if with_cover_letter_txt:
        cover_txt.write_text(
            "Dear Acme Hiring Team,\nI look forward to building reliable systems.",
            encoding="utf-8",
        )
    else:
        cover_txt.write_text("", encoding="utf-8")
    package_json.write_text("{}", encoding="utf-8")

    listing = JobListing(
        job_id="role-123",
        title="Senior Backend Engineer",
        company="Acme Corp",
        apply_url=apply_url,
        description="Build reliable Python services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="ashby",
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


_BASIC_ASHBY_APPLY_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Senior Backend Engineer</title></head>
  <body>
    <main>
      <h1>Senior Backend Engineer</h1>
      <form class="ashby-application-form" action="https://jobs.ashbyhq.com/acme/role-123/submitted" method="post">
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="_systemfield_name">Name <span class="required">*</span></label>
          <input id="_systemfield_name" name="_systemfield_name" type="text" required />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="_systemfield_email">Email <span class="required">*</span></label>
          <input id="_systemfield_email" name="_systemfield_email" type="email" required />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="_systemfield_phone">Phone</label>
          <input id="_systemfield_phone" name="_systemfield_phone" type="tel" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="_systemfield_location">Location</label>
          <input id="_systemfield_location" name="_systemfield_location" type="text" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="_systemfield_resume">Resume <span class="required">*</span></label>
          <input id="_systemfield_resume" name="_systemfield_resume" type="file" accept=".pdf" required />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_cover_file">Cover Letter (PDF)</label>
          <input id="field_cover_file" name="cover_letter_file" type="file" accept=".pdf" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_cover_text">Cover Letter</label>
          <textarea id="field_cover_text" name="cover_letter_text"></textarea>
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_linkedin">LinkedIn Profile</label>
          <input id="field_linkedin" name="linkedin_url" type="url" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_github">GitHub</label>
          <input id="field_github" name="github_url" type="url" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_website">Personal Website</label>
          <input id="field_website" name="website" type="url" />
        </div>
        <div class="ashby-application-form-field-entry">
          <label class="ashby-application-form-question-title" for="field_other_url">Other Link</label>
          <input id="field_other_url" name="other_link" type="url" />
        </div>
        <button class="ashby-application-form-submit-button" type="submit">Submit Application</button>
      </form>
      <script>
        window.__submitted = false;
        document.querySelector("form").addEventListener("submit", (e) => {
          e.preventDefault();
          window.__submitted = true;
        });
      </script>
    </main>
  </body>
</html>
"""


async def test_ashby_fills_identity_links_uploads_and_pauses_before_submit(tmp_path: Path) -> None:
    apply_url = "https://jobs.ashbyhq.com/acme/role-123/application"
    base_profile = _load_example_profile()
    profile = replace(
        base_profile,
        identity=replace(base_profile.identity, other_links=("https://notes.example.dev/alex",)),
    )

    async with open_persistent_browser_context(tmp_path / "browser-profile", headless=True) as context:
        page = await context.new_page()
        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_BASIC_ASHBY_APPLY_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
            profile=profile,
        )

        result = await AshbySubmitter().submit(request)

        values = await page.evaluate(
            """() => ({
                name: document.getElementById('_systemfield_name').value,
                email: document.getElementById('_systemfield_email').value,
                phone: document.getElementById('_systemfield_phone').value,
                location: document.getElementById('_systemfield_location').value,
                resumeFile: document.getElementById('_systemfield_resume').files[0]?.name || null,
                coverFile: document.getElementById('field_cover_file').files[0]?.name || null,
                coverText: document.getElementById('field_cover_text').value,
                linkedin: document.getElementById('field_linkedin').value,
                github: document.getElementById('field_github').value,
                website: document.getElementById('field_website').value,
                otherUrl: document.getElementById('field_other_url').value,
                submitted: window.__submitted,
            })"""
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert result.final_url == apply_url
    assert result.pre_submit_screenshot_path == request.pre_submit_screenshot_path
    assert request.pre_submit_screenshot_path.is_file()
    assert not request.confirmation_screenshot_path.exists()

    assert values == {
        "name": "Alex Rivera",
        "email": "alex.rivera@example.com",
        "phone": "+1-555-0142",
        "location": "San Francisco, CA",
        "resumeFile": "resume.pdf",
        "coverFile": "cover_letter.pdf",
        "coverText": "Dear Acme Hiring Team,\nI look forward to building reliable systems.",
        "linkedin": "https://www.linkedin.com/in/alex-rivera-example",
        "github": "https://github.com/alex-rivera-example",
        "website": "https://alexrivera.example.dev",
        "otherUrl": "https://notes.example.dev/alex",
        "submitted": False,
    }


_ASHBY_POSTING_PAGE_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Senior Backend Engineer</title></head>
  <body>
    <main>
      <h1>Senior Backend Engineer</h1>
      <div class="ashby-job-posting-brief-details">San Francisco, CA - Full Time</div>
      <a class="ashby-job-posting-apply-button" href="https://jobs.ashbyhq.com/acme/role-123/application">
        Apply for this job
      </a>
    </main>
  </body>
</html>
"""


async def test_ashby_navigates_from_posting_url_to_application_form(tmp_path: Path) -> None:
    posting_url = "https://jobs.ashbyhq.com/acme/role-123"
    apply_url = f"{posting_url}/application"

    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as context:
        page = await context.new_page()
        await page.route(
            posting_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_ASHBY_POSTING_PAGE_HTML,
            ),
        )
        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_BASIC_ASHBY_APPLY_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=posting_url,
        )

        result = await AshbySubmitter().submit(request)
        filled_name = await page.evaluate(
            "() => document.getElementById('_systemfield_name').value"
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert result.final_url == apply_url
    assert filled_name == "Alex Rivera"


_SCREENING_QA_ASHBY_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Staff Engineer</title></head>
  <body>
    <form class="ashby-application-form" action="https://jobs.ashbyhq.com/acme/role-456/submitted" method="post">
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_name">Name <span class="required">*</span></label>
        <input id="_systemfield_name" name="_systemfield_name" type="text" required />
      </div>
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_email">Email <span class="required">*</span></label>
        <input id="_systemfield_email" name="_systemfield_email" type="email" required />
      </div>
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_resume">Resume <span class="required">*</span></label>
        <input id="_systemfield_resume" name="_systemfield_resume" type="file" required />
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_work_auth">
          Are you legally authorized to work in the United States? <span class="required">*</span>
        </label>
        <select id="q_work_auth" name="q_work_auth" required>
          <option value="">Select...</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </select>
      </div>

      <div class="ashby-application-form-field-entry">
        <span class="ashby-application-form-question-title">
          Will you now or in the future require sponsorship for employment visa status? <span class="required">*</span>
        </span>
        <div role="radiogroup">
          <label><input type="radio" name="q_sponsor" value="yes" required /> Yes</label>
          <label><input type="radio" name="q_sponsor" value="no" required /> No</label>
        </div>
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_notice">What is your notice period? <span class="required">*</span></label>
        <input id="q_notice" name="q_notice" type="text" required />
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_salary">Desired compensation expectation <span class="required">*</span></label>
        <input id="q_salary" name="q_salary" type="text" required />
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_relocate">Are you willing to relocate? <span class="required">*</span></label>
        <select id="q_relocate" name="q_relocate" required>
          <option value="">Select...</option>
          <option value="true">Yes</option>
          <option value="false">No</option>
        </select>
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_eeo">Voluntary Self-Identification - Gender</label>
        <select id="q_eeo" name="q_eeo">
          <option value="">Select...</option>
          <option value="woman">Woman</option>
          <option value="man">Man</option>
          <option value="decline">Decline to self-identify</option>
        </select>
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_why">Why do you want to work at Acme Corp? <span class="required">*</span></label>
        <textarea id="q_why" name="q_why" required></textarea>
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_pronouns">Preferred pronouns</label>
        <input id="q_pronouns" name="q_pronouns" type="text" />
      </div>

      <div class="ashby-application-form-field-entry">
        <label for="q_privacy">
          <input id="q_privacy" name="q_privacy" type="checkbox" value="1" />
          Confirm you agree to our candidate privacy notice
        </label>
      </div>

      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_optional_ref">How did you hear about this opening?</label>
        <input id="q_optional_ref" name="q_optional_ref" type="text" />
      </div>

      <button class="ashby-application-form-submit-button" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""


async def test_ashby_maps_screening_answers_and_custom_qa_across_controls(
    tmp_path: Path,
) -> None:
    from jobbot import CustomQA

    apply_url = "https://jobs.ashbyhq.com/acme/role-456/application"
    base_profile = _load_example_profile()
    profile = replace(
        base_profile,
        custom_qa=base_profile.custom_qa
        + (CustomQA(patterns=(r"candidate privacy notice",), answer="yes"),),
    )

    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as context:
        page = await context.new_page()
        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_SCREENING_QA_ASHBY_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
            profile=profile,
        )

        result = await AshbySubmitter().submit(request)

        values = await page.evaluate(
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
    assert values == {
        "workAuth": "yes",
        "sponsorChecked": "no",
        "notice": "2 weeks",
        "salary": "185000 USD",
        "relocate": "false",
        "eeo": "decline",
        "why": "I enjoy building dependable backend systems and practical developer tools with clear observability.",
        "pronouns": "they/them",
        "privacyChecked": True,
        "optionalRef": "",
    }


_UNMAPPED_REQUIRED_ASHBY_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Security Engineer</title></head>
  <body>
    <form class="ashby-application-form" action="https://jobs.ashbyhq.com/acme/role-789/submitted" method="post">
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_name">Name <span class="ashby-application-form-required-indicator">*</span></label>
        <input id="_systemfield_name" name="_systemfield_name" type="text" required />
      </div>
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_email">Email <span class="ashby-application-form-required-indicator">*</span></label>
        <input id="_systemfield_email" name="_systemfield_email" type="email" required />
      </div>
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_resume">Resume <span class="ashby-application-form-required-indicator">*</span></label>
        <input id="_systemfield_resume" name="_systemfield_resume" type="file" required />
      </div>
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="q_clearance">
          What is your security clearance level? <span class="ashby-application-form-required-indicator">*</span>
        </label>
        <input id="q_clearance" name="q_clearance" type="text" />
      </div>
      <button class="ashby-application-form-submit-button" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""

_ASHBY_CAPTCHA_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Staff Engineer</title></head>
  <body>
    <form class="ashby-application-form" action="https://jobs.ashbyhq.com/acme/role-790/submitted" method="post">
      <div class="ashby-application-form-field-entry">
        <label class="ashby-application-form-question-title" for="_systemfield_name">Name</label>
        <input id="_systemfield_name" name="_systemfield_name" type="text" />
      </div>
      <div class="cf-turnstile" data-sitekey="0x4AAAAAAATEST" style="width: 300px; height: 65px;">Turnstile</div>
      <button class="ashby-application-form-submit-button" type="submit">Submit Application</button>
    </form>
  </body>
</html>
"""

_ASHBY_VERIFICATION_HTML = """<!doctype html>
<html>
  <head><title>Verify your application</title></head>
  <body>
    <main>
      <h2>Enter the verification code sent to your email</h2>
      <p>Please verify your identity before continuing.</p>
      <input id="verification_code" name="verification_code" type="text" />
    </main>
  </body>
</html>
"""


async def test_ashby_triggers_human_handoff_for_unmapped_required_captcha_and_verification(
    tmp_path: Path,
) -> None:
    from contextlib import asynccontextmanager
    from jobbot import (
        ApprovalDecision,
        DurableJobQueue,
        HumanHandoffController,
        Stage,
        submit_applications,
    )

    browser_dir = tmp_path / "browser-profile"
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    unmapped_url = "https://jobs.ashbyhq.com/acme/role-789/application"
    prompts_seen: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="role-789",
            title="Security Engineer",
            company="Acme Corp",
            apply_url=unmapped_url,
            description="Security systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="ashby",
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
                    unmapped_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=_UNMAPPED_REQUIRED_ASHBY_HTML,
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

    async with open_persistent_browser_context(tmp_path / "browser-2", headless=True) as ctx:
        page = await ctx.new_page()

        captcha_url = "https://jobs.ashbyhq.com/acme/role-790/application"
        await page.route(
            captcha_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=_ASHBY_CAPTCHA_HTML),
        )
        captcha_req = _make_request(
            tmp_path / "c1",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=captcha_url,
        )
        captcha_res = await AshbySubmitter().submit(captcha_req)
        assert captcha_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert captcha_res.handoff_reason == "captcha_detected"

        verify_url = "https://jobs.ashbyhq.com/acme/role-791/application"
        await page.route(
            verify_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=_ASHBY_VERIFICATION_HTML),
        )
        verify_req = _make_request(
            tmp_path / "v1",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await AshbySubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"


_ASHBY_CONFIRMATION_HTML = """<!doctype html>
<html>
  <head><title>Application Submitted - Acme Corp</title></head>
  <body>
    <main>
      <div class="ashby-application-form-success" data-testid="application-confirmation">
        <h2>Success</h2>
        <p>Your application was submitted for Senior Backend Engineer at Acme Corp.</p>
      </div>
    </main>
  </body>
</html>
"""

_ASHBY_VALIDATION_ERROR_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Senior Backend Engineer</title></head>
  <body>
    <main>
      <div class="ashby-application-form-error">Please fix the highlighted fields before submitting.</div>
    </main>
  </body>
</html>
"""

_ASHBY_LIVE_APPLY_HTML = _BASIC_ASHBY_APPLY_HTML.replace(
    """      <script>
        window.__submitted = false;
        document.querySelector("form").addEventListener("submit", (e) => {
          e.preventDefault();
          window.__submitted = true;
        });
      </script>""",
    "",
)


async def test_ashby_live_submission_captures_confirmation_and_persists_outcome(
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
    apply_url = "https://jobs.ashbyhq.com/acme/role-999/application"
    submitted_url = "https://jobs.ashbyhq.com/acme/role-999/submitted"
    live_form_html = _ASHBY_LIVE_APPLY_HTML.replace(
        "https://jobs.ashbyhq.com/acme/role-123/submitted",
        submitted_url,
    )

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="role-999",
            title="Staff Python Engineer",
            company="Acme Corp",
            apply_url=apply_url,
            description="Python asyncio systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="ashby",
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
                    submitted_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=_ASHBY_CONFIRMATION_HTML,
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
    assert outcome.ats_adapter == "ashby"
    assert outcome.mode == SubmissionMode.LIVE
    assert outcome.final_url == submitted_url
    assert outcome.confirmation_text is not None
    assert "Your application was submitted" in outcome.confirmation_text
    assert outcome.submitted_at is not None
    assert outcome.confirmation_screenshot_path == expected_confirmation_png


async def test_ashby_live_submission_handles_validation_error_and_post_submit_verification(
    tmp_path: Path,
) -> None:
    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as ctx:
        page = await ctx.new_page()

        err_url = "https://jobs.ashbyhq.com/acme/role-998/application"
        err_submit_url = "https://jobs.ashbyhq.com/acme/role-998/submitted"
        err_form_html = _ASHBY_LIVE_APPLY_HTML.replace(
            "https://jobs.ashbyhq.com/acme/role-123/submitted",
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
                body=_ASHBY_VALIDATION_ERROR_HTML,
            ),
        )
        err_req = _make_request(
            tmp_path / "err",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=err_url,
        )
        err_res = await AshbySubmitter().submit(err_req)
        assert err_res.status == ATSSubmissionStatus.FAILED
        assert err_res.error is not None
        assert "Please fix the highlighted fields" in err_res.error

        verify_url = "https://jobs.ashbyhq.com/acme/role-997/application"
        verify_submit_url = "https://jobs.ashbyhq.com/acme/role-997/submitted"
        verify_form_html = _ASHBY_LIVE_APPLY_HTML.replace(
            "https://jobs.ashbyhq.com/acme/role-123/submitted",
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
                body=_ASHBY_VERIFICATION_HTML,
            ),
        )
        verify_req = _make_request(
            tmp_path / "verify",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await AshbySubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"




