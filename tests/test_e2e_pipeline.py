"""Real local end-to-end integration test across discovery, matching, tailoring, review, and submission."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Iterator

import pytest
from typer.testing import CliRunner

from jobbot import (
    ApplicationStatus,
    ApprovalDecision,
    DurableJobQueue,
    Stage,
    SubmissionMode,
    load_master_profile,
)
from jobbot.cli import app


pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parent.parent


def _greenhouse_form_html(confirmation_url: str) -> str:
    return f"""<!doctype html>
<html>
  <head><title>Apply for Senior Backend Engineer at Acme Corp</title></head>
  <body>
    <main>
      <h1>Senior Backend Engineer</h1>
      <form id="application_form" action="{confirmation_url}" method="post" enctype="multipart/form-data">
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
          <label for="location">Location</label>
          <input id="location" name="job_application[location]" type="text" />
        </div>
        <div class="field">
          <label for="resume">Resume/CV <span class="asterisk">*</span></label>
          <input id="resume" name="job_application[resume]" type="file" required />
        </div>
        <div class="field">
          <label for="cover_letter">Cover Letter</label>
          <input id="cover_letter" name="job_application[cover_letter]" type="file" />
        </div>
        <div class="field">
          <label for="q_work_auth">Are you legally authorized to work in the United States? <span class="asterisk">*</span></label>
          <select id="q_work_auth" name="job_application[work_auth]" required>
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
          <input id="q_notice" name="job_application[notice]" type="text" required />
        </div>
        <div class="field">
          <label for="q_salary">Desired compensation expectation <span class="asterisk">*</span></label>
          <input id="q_salary" name="job_application[salary]" type="text" required />
        </div>
        <div class="field">
          <label for="q_why">Why do you want to work at Acme Corp? <span class="asterisk">*</span></label>
          <textarea id="q_why" name="job_application[why]" required></textarea>
        </div>
        <button id="submit_app" type="submit">Submit Application</button>
      </form>
    </main>
  </body>
</html>
"""


_CONFIRMATION_HTML = """<!doctype html>
<html>
  <head><title>Application Confirmation</title></head>
  <body>
    <main class="confirmation">
      <h1>Application Received</h1>
      <p>Thank you for applying to Acme Corp. Your application has been submitted.</p>
    </main>
  </body>
</html>
"""


@contextmanager
def _local_e2e_server(profile_path: Path) -> Iterator[tuple[str, list[bytes]]]:
    profile = load_master_profile(profile_path)
    bullets = [
        bullet
        for section in (profile.experience, profile.projects, profile.education)
        for entry in section
        for bullet in entry.bullets
    ]
    submitted_payloads: list[bytes] = []
    published_iso = datetime.now(timezone.utc).isoformat()

    class _E2EHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            host = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/feed.xml":
                rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Acme Careers</title>
    <item>
      <guid>gh-101</guid>
      <title>Senior Backend Engineer</title>
      <company>Acme Corp</company>
      <location>Remote</location>
      <link>{host}/careers?gh_jid=101</link>
      <pubDate>{published_iso}</pubDate>
      <description>Build Python asyncio backend services and SQLite pipelines.</description>
    </item>
    <item>
      <guid>gh-102</guid>
      <title>Backend Engineering Manager</title>
      <company>Acme Corp</company>
      <location>Remote</location>
      <link>{host}/careers?gh_jid=102</link>
      <pubDate>{published_iso}</pubDate>
      <description>Manage backend engineering teams.</description>
    </item>
  </channel>
</rss>
"""
                self._send(200, "application/rss+xml; charset=utf-8", rss.encode("utf-8"))
                return

            if self.path.startswith("/careers?gh_jid=101"):
                html = _greenhouse_form_html(f"{host}/careers/confirmation?gh_jid=101")
                self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
                return

            self._send(404, "text/plain; charset=utf-8", b"Not Found")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)

            if self.path == "/v1/embeddings":
                req = json.loads(raw_body.decode("utf-8"))
                inputs = req.get("input", [])
                data = []
                for idx, text in enumerate(inputs):
                    lowered = str(text).lower()
                    vec = (
                        [1.0, 0.0, 0.0]
                        if any(tok in lowered for tok in ("python", "asyncio", "sqlite", "backend", "playwright"))
                        else [0.0, 1.0, 0.0]
                    )
                    data.append({"object": "embedding", "index": idx, "embedding": vec})
                self._send(
                    200,
                    "application/json",
                    json.dumps({"object": "list", "data": data}).encode("utf-8"),
                )
                return

            if self.path == "/v1/chat/completions":
                req = json.loads(raw_body.decode("utf-8"))
                messages = req.get("messages", [])
                combined = "\n".join(str(m.get("content", "")) for m in messages)
                if "Top Retrieved Verified Bullets" in combined:
                    content_obj = {
                        "fit_score": 0.93,
                        "missing_must_haves": [],
                        "matching_highlights": [
                            "Python asyncio worker batching",
                            "SQLite durable queue crash recovery",
                        ],
                    }
                else:
                    content_obj = {
                        "summary": "Backend engineer focused on Python asyncio services and SQLite pipelines.",
                        "selected_bullets": [
                            {"bullet_id": b.bullet_id, "text": b.text}
                            for b in bullets
                        ],
                        "cover_letter_salutation": "Dear Acme Hiring Team,",
                        "cover_letter_paragraphs": [
                            "I am excited to apply for the Senior Backend Engineer role at Acme Corp, bringing hands-on experience with Python asyncio services and local SQLite pipelines.",
                        ],
                        "cover_letter_closing": "Sincerely,",
                    }
                response_payload = {
                    "id": "chatcmpl-e2e",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(content_obj),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                }
                self._send(200, "application/json", json.dumps(response_payload).encode("utf-8"))
                return

            if self.path.startswith("/careers/confirmation"):
                submitted_payloads.append(raw_body)
                self._send(200, "text/html; charset=utf-8", _CONFIRMATION_HTML.encode("utf-8"))
                return

            self._send(404, "text/plain; charset=utf-8", b"Not Found")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _E2EHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", submitted_payloads
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_e2e_discovery_to_confirmed_greenhouse_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_path = tmp_path / "master_profile.json"
    profile_path.write_text(
        (REPO_ROOT / "master_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "fake-local-e2e-key")

    with _local_e2e_server(profile_path) as (base_url, submitted_payloads):
        config_data = {
            "workspace_dir": str(tmp_path),
            "profile_path": str(profile_path),
            "db_path": ".jobbot/jobbot.sqlite3",
            "artifacts_dir": ".jobbot/artifacts",
            "browser_profile_dir": ".jobbot/browser-profile",
            "max_age_days": 14,
            "matching": {
                "min_embedding_similarity": 0.35,
                "min_fit_score": 0.7,
                "top_k_bullets": 8,
            },
            "providers": {
                "embedding": {
                    "provider": "openai",
                    "model": "text-embedding-3-small",
                    "base_url": f"{base_url}/v1",
                    "api_key_env": "OPENAI_API_KEY",
                    "dimensions": 3,
                },
                "matching": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "base_url": f"{base_url}/v1",
                    "api_key_env": "OPENAI_API_KEY",
                },
                "tailoring": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "base_url": f"{base_url}/v1",
                    "api_key_env": "OPENAI_API_KEY",
                },
            },
            "sources": [
                {
                    "type": "rss",
                    "feed_url": f"{base_url}/feed.xml",
                    "name": "Acme Careers",
                    "enabled": True,
                }
            ],
            "auto_approve": {
                "enabled": False,
                "allowed_ats": [],
                "allowed_companies": [],
                "min_fit_score": 0.85,
            },
        }
        config_path = tmp_path / "jobbot.config.json"
        config_path.write_text(json.dumps(config_data, indent=2), encoding="utf-8")
        sandbox_dir = tmp_path / "sandbox"
        cli = CliRunner()
        base_args = ["--config", str(config_path), "--sandbox-dir", str(sandbox_dir)]

        # 1. Unified `jobbot run` (discovery -> embeddings sync -> matching -> tailoring PDFs)
        run_result = cli.invoke(app, [*base_args, "run"])
        assert run_result.exit_code == 0, run_result.output
        assert "enqueued=2" in run_result.output
        assert "Awaiting jobbot review: 1" in run_result.output

        # 2. Human-in-the-loop `jobbot review` approval
        review_result = cli.invoke(app, [*base_args, "review"], input="a\n")
        assert review_result.exit_code == 0, review_result.output
        assert "Approved: Senior Backend Engineer -> PENDING_SUBMISSION" in review_result.output
        assert "approved=1" in review_result.output

        # 3. `jobbot submit --stop-before-submit` safety check against real Chromium + local HTML
        dry_submit_result = cli.invoke(
            app,
            [*base_args, "submit", "--stop-before-submit", "--headless"],
        )
        assert dry_submit_result.exit_code == 0, dry_submit_result.output
        assert "pre_submit_paused=1" in dry_submit_result.output
        assert "submitted=0" in dry_submit_result.output
        assert submitted_payloads == []

        # 4. Confirmed `jobbot submit` against real Chromium + local POST confirmation endpoint
        live_submit_result = cli.invoke(app, [*base_args, "submit", "--headless"])
        assert live_submit_result.exit_code == 0, live_submit_result.output
        assert "submitted=1" in live_submit_result.output
        assert "failed=0" in live_submit_result.output
        assert len(submitted_payloads) == 1
        assert b"Alex" in submitted_payloads[0]
        assert b"Rivera" in submitted_payloads[0]
        assert b"%PDF-" in submitted_payloads[0]

    async def _inspect_db():
        async with DurableJobQueue(sandbox_dir / "jobbot.sqlite3") as queue:
            apps = await queue.list_applications()
            return apps

    apps = asyncio.run(_inspect_db())
    by_job_id = {application.listing.job_id: application for application in apps}
    assert set(by_job_id) == {"gh-101", "gh-102"}

    rejected = by_job_id["gh-102"]
    assert rejected.status == ApplicationStatus.SKIPPED
    rejected_assessment = rejected.get_match_assessment()
    assert rejected_assessment is not None
    assert rejected_assessment.skipped_reason == "hard_constraints"

    submitted = by_job_id["gh-101"]
    assert submitted.status == ApplicationStatus.SUBMITTED
    assert submitted.approval_decision == ApprovalDecision.APPROVE
    assert submitted.get_match_assessment() is not None
    assert submitted.get_match_assessment().fit_score == pytest.approx(0.93)

    package = submitted.get_tailored_package()
    assert package is not None
    assert package.provenance_report.passed is True
    assert package.provenance_report.used_fallback is False
    assert package.resume_pdf_path.is_file()
    assert package.resume_pdf_path.read_bytes().startswith(b"%PDF-")
    assert package.cover_letter_pdf_path.is_file()
    assert package.cover_letter_pdf_path.read_bytes().startswith(b"%PDF-")
    assert package.cover_letter_txt_path.is_file()
    assert package.package_json_path.is_file()

    outcome = submitted.get_submission_outcome()
    assert outcome is not None
    assert outcome.mode == SubmissionMode.LIVE
    assert outcome.ats_adapter == "greenhouse"
    assert outcome.confirmation_screenshot_path is not None
    assert outcome.confirmation_screenshot_path.is_file()
    assert (sandbox_dir / "artifacts" / submitted.application_id / "pre_submit.png").is_file()

    expected_transitions = [
        (None, ApplicationStatus.PENDING_MATCHING),
        (Stage.MATCHING, ApplicationStatus.MATCHING),
        (Stage.MATCHING, ApplicationStatus.PENDING_TAILORING),
        (Stage.TAILORING, ApplicationStatus.TAILORING),
        (Stage.TAILORING, ApplicationStatus.AWAITING_APPROVAL),
        (None, ApplicationStatus.PENDING_SUBMISSION),
        (Stage.SUBMISSION, ApplicationStatus.SUBMISSION),
        (Stage.SUBMISSION, ApplicationStatus.PENDING_SUBMISSION),
        (Stage.SUBMISSION, ApplicationStatus.SUBMISSION),
        (Stage.SUBMISSION, ApplicationStatus.SUBMITTED),
    ]
    actual_transitions = [(ev.stage, ev.status) for ev in submitted.audit_history]
    assert actual_transitions == expected_transitions
