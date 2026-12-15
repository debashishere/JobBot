"""Real Playwright Chromium integration tests for LeverSubmitter against HTML fixtures."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobbot import (
    ATSSubmissionStatus,
    Application,
    ApplicationStatus,
    JobListing,
    LeverSubmitter,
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
    apply_url: str = "https://jobs.lever.co/acme/role-123/apply",
    profile: MasterProfile | None = None,
    with_cover_letter_txt: bool = True,
) -> SubmissionRequest:
    app_id = "app-lever-1"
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
        source="lever",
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


_BASIC_LEVER_APPLY_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Senior Backend Engineer</title></head>
  <body>
    <main class="main">
      <h2>Submit your application</h2>
      <form id="application-form" class="application-form" action="https://jobs.lever.co/acme/role-123/thanks" method="post">
        <ul>
          <li class="application-question">
            <label for="resume-upload-input">
              <div class="application-label">Resume/CV <span class="required">✱</span></div>
              <div class="application-field">
                <input id="resume-upload-input" class="application-file-input" name="resume" type="file" accept=".pdf,.doc,.docx" required />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="cover-letter-upload-input">
              <div class="application-label">Cover Letter (PDF)</div>
              <div class="application-field">
                <input id="cover-letter-upload-input" name="coverLetter" type="file" accept=".pdf,.doc,.docx" />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="input-name">
              <div class="application-label">Full name <span class="required">✱</span></div>
              <div class="application-field">
                <input id="input-name" name="name" type="text" required />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="input-email">
              <div class="application-label">Email <span class="required">✱</span></div>
              <div class="application-field">
                <input id="input-email" name="email" type="email" required />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="input-phone">
              <div class="application-label">Phone <span class="required">✱</span></div>
              <div class="application-field">
                <input id="input-phone" name="phone" type="tel" required />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="input-location">
              <div class="application-label">Current location</div>
              <div class="application-field">
                <input id="input-location" name="location" type="text" />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="input-org">
              <div class="application-label">Current company</div>
              <div class="application-field">
                <input id="input-org" name="org" type="text" />
              </div>
            </label>
          </li>
        </ul>
        <h4>Links</h4>
        <ul>
          <li class="application-question">
            <label for="url-linkedin">
              <div class="application-label">LinkedIn URL</div>
              <div class="application-field">
                <input id="url-linkedin" name="urls[LinkedIn]" type="text" />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="url-github">
              <div class="application-label">GitHub URL</div>
              <div class="application-field">
                <input id="url-github" name="urls[GitHub]" type="text" />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="url-portfolio">
              <div class="application-label">Portfolio URL</div>
              <div class="application-field">
                <input id="url-portfolio" name="urls[Portfolio]" type="text" />
              </div>
            </label>
          </li>
          <li class="application-question">
            <label for="url-other">
              <div class="application-label">Other website</div>
              <div class="application-field">
                <input id="url-other" name="urls[Other]" type="text" />
              </div>
            </label>
          </li>
        </ul>
        <div class="application-question">
          <label for="cover-letter-text">
            <div class="application-label">Cover Letter</div>
            <div class="application-field">
              <textarea id="cover-letter-text" name="comments"></textarea>
            </div>
          </label>
        </div>
        <button id="btn-submit" class="postings-btn template-btn-submit cerulean" type="submit">Submit application</button>
      </form>
    </main>
    <script>
      window.__submitted = false;
      document.getElementById("application-form").addEventListener("submit", () => {
        window.__submitted = true;
      });
    </script>
  </body>
</html>
"""


_LEVER_POSTING_PAGE_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Senior Backend Engineer</title></head>
  <body>
    <main class="posting-page">
      <h2>Senior Backend Engineer</h2>
      <div class="posting-apply">
        <a class="postings-btn template-btn-submit" href="https://jobs.lever.co/acme/role-123/apply">Apply for this job</a>
      </div>
    </main>
  </body>
</html>
"""


async def test_lever_fills_identity_links_uploads_and_pauses_before_submit(tmp_path: Path) -> None:
    apply_url = "https://jobs.lever.co/acme/role-123/apply"
    browser_dir = tmp_path / "browser-profile"
    base_profile = _load_example_profile()
    profile = replace(
        base_profile,
        identity=replace(base_profile.identity, other_links=("https://blog.alexrivera.dev",)),
    )

    async with open_persistent_browser_context(browser_dir, headless=True) as context:
        page = await context.new_page()

        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_BASIC_LEVER_APPLY_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
            profile=profile,
        )

        result = await LeverSubmitter().submit(request)

        values = await page.evaluate(
            """() => ({
                fullName: document.getElementById('input-name').value,
                email: document.getElementById('input-email').value,
                phone: document.getElementById('input-phone').value,
                location: document.getElementById('input-location').value,
                resumeFile: document.getElementById('resume-upload-input').files[0]?.name || null,
                coverFile: document.getElementById('cover-letter-upload-input').files[0]?.name || null,
                coverText: document.getElementById('cover-letter-text').value,
                linkedin: document.getElementById('url-linkedin').value,
                github: document.getElementById('url-github').value,
                portfolio: document.getElementById('url-portfolio').value,
                otherUrl: document.getElementById('url-other').value,
                submitted: window.__submitted,
            })"""
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert result.final_url == apply_url
    assert result.pre_submit_screenshot_path == request.pre_submit_screenshot_path
    assert request.pre_submit_screenshot_path.is_file()
    assert not request.confirmation_screenshot_path.exists()

    assert values == {
        "fullName": "Alex Rivera",
        "email": "alex.rivera@example.com",
        "phone": "+1-555-0142",
        "location": "San Francisco, CA",
        "resumeFile": "resume.pdf",
        "coverFile": "cover_letter.pdf",
        "coverText": "Dear Acme Hiring Team,\nI look forward to building reliable systems.",
        "linkedin": "https://www.linkedin.com/in/alex-rivera-example",
        "github": "https://github.com/alex-rivera-example",
        "portfolio": "https://alexrivera.example.dev",
        "otherUrl": "https://blog.alexrivera.dev",
        "submitted": False,
    }


async def test_lever_navigates_from_posting_url_to_apply_form(tmp_path: Path) -> None:
    posting_url = "https://jobs.lever.co/acme/role-123"
    apply_url = f"{posting_url}/apply"

    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as context:
        page = await context.new_page()
        await page.route(
            posting_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_LEVER_POSTING_PAGE_HTML,
            ),
        )
        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_BASIC_LEVER_APPLY_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=posting_url,
        )

        result = await LeverSubmitter().submit(request)
        filled_name = await page.evaluate("() => document.getElementById('input-name').value")

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert result.final_url == apply_url
    assert filled_name == "Alex Rivera"


_SCREENING_QA_LEVER_HTML = """<!doctype html>
<html>
  <head><title>Acme Corp - Staff Engineer</title></head>
  <body>
    <form id="application-form" class="application-form" action="https://jobs.lever.co/acme/role-456/thanks" method="post">
      <ul>
        <li class="application-question">
          <label for="resume-upload-input">
            <div class="application-label">Resume/CV <span class="required">✱</span></div>
            <div class="application-field"><input id="resume-upload-input" name="resume" type="file" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-name">
            <div class="application-label">Full name <span class="required">✱</span></div>
            <div class="application-field"><input id="input-name" name="name" type="text" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-email">
            <div class="application-label">Email <span class="required">✱</span></div>
            <div class="application-field"><input id="input-email" name="email" type="email" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-phone">
            <div class="application-label">Phone <span class="required">✱</span></div>
            <div class="application-field"><input id="input-phone" name="phone" type="tel" required /></div>
          </label>
        </li>
      </ul>

      <div class="custom-questions">
        <ul>
          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Are you legally authorized to work in the United States?<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <select id="card_work_auth" name="cards[card-1][field0]" required>
                <option value="">Select...</option>
                <option value="yes">Yes</option>
                <option value="no">No</option>
              </select>
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Will you now or in the future require sponsorship for employment visa status?<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <ul>
                <li><label><input type="radio" name="cards[card-2][field0]" value="Yes" required /> Yes</label></li>
                <li><label><input type="radio" name="cards[card-2][field0]" value="No" required /> No</label></li>
              </ul>
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">What is your notice period?<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <input id="card_notice" name="cards[card-3][field0]" type="text" required />
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Desired compensation expectation<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <input id="card_salary" name="cards[card-4][field0]" type="text" required />
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Are you willing to relocate?<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <select id="card_relocate" name="cards[card-5][field0]" required>
                <option value="">Select...</option>
                <option value="1">Yes</option>
                <option value="0">No</option>
              </select>
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Why do you want to work at Acme Corp?<span class="required">✱</span></div>
            </div>
            <div class="application-field">
              <textarea id="card_why" name="cards[card-6][field0]" required></textarea>
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">Preferred pronouns</div>
            </div>
            <div class="application-field">
              <input id="card_pronouns" name="cards[card-7][field0]" type="text" />
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-field">
              <label for="card_privacy">
                <input id="card_privacy" name="cards[card-8][field0]" type="checkbox" value="1" />
                Confirm you agree to our candidate privacy notice
              </label>
            </div>
          </li>

          <li class="application-question custom-question">
            <div class="application-label">
              <div class="text">How did you hear about us?</div>
            </div>
            <div class="application-field">
              <input id="card_referral" name="cards[card-9][field0]" type="text" />
            </div>
          </li>
        </ul>
      </div>

      <div class="eeo-section">
        <div class="application-question">
          <label for="eeo_gender">
            <div class="application-label">Voluntary Self-Identification - Gender Identity</div>
            <div class="application-field">
              <select id="eeo_gender" name="eeo[gender]">
                <option value="">Select...</option>
                <option value="Male">Male</option>
                <option value="Female">Female</option>
                <option value="Decline">I don't wish to answer</option>
              </select>
            </div>
          </label>
        </div>
      </div>

      <button id="btn-submit" type="submit">Submit application</button>
    </form>
  </body>
</html>
"""


async def test_lever_maps_screening_answers_and_custom_qa_across_card_controls(
    tmp_path: Path,
) -> None:
    from jobbot import CustomQA

    apply_url = "https://jobs.lever.co/acme/role-456/apply"
    base_profile = _load_example_profile()
    profile = replace(
        base_profile,
        custom_qa=base_profile.custom_qa
        + (CustomQA(patterns=("privacy notice",), answer="Yes"),),
    )

    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as context:
        page = await context.new_page()
        await page.route(
            apply_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_SCREENING_QA_LEVER_HTML,
            ),
        )
        request = _make_request(
            tmp_path,
            page=page,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            apply_url=apply_url,
            profile=profile,
        )

        result = await LeverSubmitter().submit(request)
        answers = await page.evaluate(
            """() => ({
                workAuth: document.getElementById('card_work_auth').value,
                sponsorChecked: document.querySelector('input[name="cards[card-2][field0]"]:checked')?.value || null,
                notice: document.getElementById('card_notice').value,
                salary: document.getElementById('card_salary').value,
                relocate: document.getElementById('card_relocate').value,
                why: document.getElementById('card_why').value,
                pronouns: document.getElementById('card_pronouns').value,
                privacyChecked: document.getElementById('card_privacy').checked,
                referral: document.getElementById('card_referral').value,
                eeoGender: document.getElementById('eeo_gender').value,
            })"""
        )

    assert result.status == ATSSubmissionStatus.PRE_SUBMIT_PAUSED
    assert answers == {
        "workAuth": "yes",
        "sponsorChecked": "No",
        "notice": "2 weeks",
        "salary": "185000 USD",
        "relocate": "0",
        "why": (
            "I enjoy building dependable backend systems and practical developer "
            "tools with clear observability."
        ),
        "pronouns": "they/them",
        "privacyChecked": True,
        "referral": "",
        "eeoGender": "Decline",
    }


_UNMAPPED_REQUIRED_LEVER_HTML = """<!doctype html>
<html>
  <body>
    <form id="application-form" class="application-form" action="https://jobs.lever.co/acme/role-789/thanks" method="post">
      <ul>
        <li class="application-question">
          <label for="resume-upload-input">
            <div class="application-label">Resume/CV <span class="required">✱</span></div>
            <div class="application-field"><input id="resume-upload-input" name="resume" type="file" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-name">
            <div class="application-label">Full name <span class="required">✱</span></div>
            <div class="application-field"><input id="input-name" name="name" type="text" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-email">
            <div class="application-label">Email <span class="required">✱</span></div>
            <div class="application-field"><input id="input-email" name="email" type="email" required /></div>
          </label>
        </li>
        <li class="application-question">
          <label for="input-phone">
            <div class="application-label">Phone <span class="required">✱</span></div>
            <div class="application-field"><input id="input-phone" name="phone" type="tel" required /></div>
          </label>
        </li>
        <li class="application-question custom-question">
          <div class="application-label">
            <div class="text">What is your security clearance level?<span class="required">✱</span></div>
          </div>
          <div class="application-field">
            <input id="card_clearance" name="cards[card-clearance][field0]" type="text" />
          </div>
        </li>
        <li class="application-question custom-question">
          <div class="application-label">
            <div class="text">Optional note</div>
          </div>
          <div class="application-field">
            <input id="card_optional" name="cards[card-opt][field0]" type="text" />
          </div>
        </li>
      </ul>
      <button id="btn-submit" type="submit">Submit application</button>
    </form>
  </body>
</html>
"""

_LEVER_CAPTCHA_HTML = """<!doctype html>
<html>
  <body>
    <form id="application-form" class="application-form" action="https://jobs.lever.co/acme/role-790/thanks" method="post">
      <div class="application-question">
        <label for="input-name">Full name ✱</label>
        <input id="input-name" name="name" type="text" required />
      </div>
      <div class="h-captcha" data-sitekey="lever-hcaptcha-sitekey"></div>
      <button id="btn-submit" type="submit">Submit application</button>
    </form>
  </body>
</html>
"""

_LEVER_VERIFICATION_HTML = """<!doctype html>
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


async def test_lever_triggers_human_handoff_for_unmapped_required_card_captcha_and_verification(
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
    unmapped_url = "https://jobs.lever.co/acme/role-789/apply"
    prompts_seen: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="role-789",
            title="Security Engineer",
            company="Acme Corp",
            apply_url=unmapped_url,
            description="Security systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="lever",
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
                        body=_UNMAPPED_REQUIRED_LEVER_HTML,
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
        captcha_url = "https://jobs.lever.co/acme/role-790/apply"
        await page.route(
            captcha_url,
            lambda route: route.fulfill(status=200, content_type="text/html", body=_LEVER_CAPTCHA_HTML),
        )
        captcha_req = _make_request(
            tmp_path / "c1",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=captcha_url,
        )
        captcha_res = await LeverSubmitter().submit(captcha_req)
        assert captcha_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert captcha_res.handoff_reason == "captcha_detected"

        verify_url = "https://jobs.lever.co/acme/role-791/apply"
        await page.route(
            verify_url,
            lambda route: route.fulfill(
                status=200,
                content_type="text/html",
                body=_LEVER_VERIFICATION_HTML,
            ),
        )
        verify_req = _make_request(
            tmp_path / "c2",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await LeverSubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"


_LEVER_CONFIRMATION_HTML = """<!doctype html>
<html>
  <head><title>Application Submitted</title></head>
  <body>
    <main class="main">
      <div class="application-confirmation" data-qa="confirmation">
        <h1>Application submitted!</h1>
        <p>Thank you for applying for Staff Python Engineer at Acme Corp. We have received your application.</p>
      </div>
    </main>
  </body>
</html>
"""

_LEVER_VALIDATION_ERROR_HTML = """<!doctype html>
<html>
  <body>
    <form id="application-form" class="application-form" action="https://jobs.lever.co/acme/role-998/thanks" method="post">
      <div class="application-error">Please complete all required fields before submitting.</div>
      <div class="application-question">
        <label for="input-name">Full name ✱</label>
        <input id="input-name" name="name" type="text" required />
        <span class="error-message">Full name is invalid</span>
      </div>
      <button id="btn-submit" type="submit">Submit application</button>
    </form>
  </body>
</html>
"""


async def test_lever_live_submission_captures_confirmation_and_persists_outcome(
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
    apply_url = "https://jobs.lever.co/acme/role-999/apply"
    thanks_url = "https://jobs.lever.co/acme/role-999/thanks"
    live_form_html = _BASIC_LEVER_APPLY_HTML.replace(
        "https://jobs.lever.co/acme/role-123/thanks",
        thanks_url,
    )

    async with DurableJobQueue(db_path) as queue:
        listing = JobListing(
            job_id="role-999",
            title="Staff Python Engineer",
            company="Acme Corp",
            apply_url=apply_url,
            description="Python asyncio systems.",
            posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            source="lever",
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
                    thanks_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=_LEVER_CONFIRMATION_HTML,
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
    assert outcome.ats_adapter == "lever"
    assert outcome.mode == SubmissionMode.LIVE
    assert outcome.final_url == thanks_url
    assert outcome.confirmation_text is not None
    assert "Application submitted!" in outcome.confirmation_text
    assert outcome.submitted_at is not None
    assert outcome.confirmation_screenshot_path == expected_confirmation_png


async def test_lever_live_submission_handles_validation_error_and_post_submit_verification(
    tmp_path: Path,
) -> None:
    async with open_persistent_browser_context(tmp_path / "browser", headless=True) as ctx:
        page = await ctx.new_page()

        err_url = "https://jobs.lever.co/acme/role-998/apply"
        err_submit_url = "https://jobs.lever.co/acme/role-998/thanks"
        err_form_html = _BASIC_LEVER_APPLY_HTML.replace(
            "https://jobs.lever.co/acme/role-123/thanks",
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
                body=_LEVER_VALIDATION_ERROR_HTML,
            ),
        )
        err_req = _make_request(
            tmp_path / "err",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=err_url,
        )
        err_res = await LeverSubmitter().submit(err_req)
        assert err_res.status == ATSSubmissionStatus.FAILED
        assert err_res.error is not None
        assert "Please complete all required fields" in err_res.error

        verify_url = "https://jobs.lever.co/acme/role-997/apply"
        verify_submit_url = "https://jobs.lever.co/acme/role-997/thanks"
        verify_form_html = _BASIC_LEVER_APPLY_HTML.replace(
            "https://jobs.lever.co/acme/role-123/thanks",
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
                body=_LEVER_VERIFICATION_HTML,
            ),
        )
        verify_req = _make_request(
            tmp_path / "verify",
            page=page,
            mode=SubmissionMode.LIVE,
            apply_url=verify_url,
        )
        verify_res = await LeverSubmitter().submit(verify_req)
        assert verify_res.status == ATSSubmissionStatus.HANDOFF_REQUIRED
        assert verify_res.handoff_reason == "verification_prompt"
