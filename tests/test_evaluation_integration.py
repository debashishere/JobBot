"""Integration test verifying the documented `--sandbox-db` smoke flow with real Chromium."""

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

from jobbot import ApplicationStatus, DurableJobQueue, SubmissionMode, load_master_profile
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


@contextmanager
def _local_sandbox_server(profile_path: Path) -> Iterator[tuple[str, list[bytes]]]:
    profile = load_master_profile(profile_path)
    bullets = [
        bullet
        for section in (profile.experience, profile.projects, profile.education)
        for entry in section
        for bullet in entry.bullets
    ]
    submitted_payloads: list[bytes] = []
    published_iso = datetime.now(timezone.utc).isoformat()

    class _Handler(BaseHTTPRequestHandler):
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
      <guid>gh-201</guid>
      <title>Senior Backend Engineer</title>
      <company>Acme Corp</company>
      <location>Remote</location>
      <link>{host}/careers?gh_jid=201</link>
      <pubDate>{published_iso}</pubDate>
      <description>Build Python asyncio backend services and SQLite pipelines.</description>
    </item>
    <item>
      <guid>gh-202</guid>
      <title>Backend Engineering Manager</title>
      <company>Acme Corp</company>
      <location>Remote</location>
      <link>{host}/careers?gh_jid=202</link>
      <pubDate>{published_iso}</pubDate>
      <description>Manage backend engineering teams.</description>
    </item>
    <item>
      <guid>gh-203</guid>
      <title>Staff Platform Engineer</title>
      <company>Acme Corp</company>
      <location>Remote</location>
      <link>{host}/careers?gh_jid=203</link>
      <pubDate>{published_iso}</pubDate>
      <description>Third item excluded by --limit 2.</description>
    </item>
  </channel>
</rss>
"""
                self._send(200, "application/rss+xml; charset=utf-8", rss.encode("utf-8"))
                return

            if self.path.startswith("/careers?gh_jid=201"):
                html = _greenhouse_form_html(f"{host}/careers/confirmation?gh_jid=201")
                self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
                return

            self._send(404, "text/plain; charset=utf-8", b"Not Found")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)

            if self.path == "/v1/embeddings":
                req = json.loads(raw_body.decode("utf-8"))
                inputs = req.get("input", [])
                data = [
                    {"object": "embedding", "index": idx, "embedding": [1.0, 0.0, 0.0]}
                    for idx, _ in enumerate(inputs)
                ]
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
                if "DoctorCheck" in combined or "healthcheck" in combined.lower() or "ok" in combined.lower() and "Job Listing" not in combined and "Verified Bullets" not in combined:
                    content_obj: dict[str, object] = {"ok": True}
                elif "Top Retrieved Verified Bullets" in combined:
                    content_obj = {
                        "fit_score": 0.93,
                        "missing_must_haves": [],
                        "matching_highlights": ["Python asyncio worker batching"],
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
                            "I am excited to apply for the Senior Backend Engineer role at Acme Corp.",
                        ],
                        "cover_letter_closing": "Sincerely,",
                    }
                response_payload = {
                    "id": "chatcmpl-sandbox",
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
                self._send(200, "text/html; charset=utf-8", b"<h1>Submitted</h1>")
                return

            self._send(404, "text/plain; charset=utf-8", b"Not Found")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", submitted_payloads
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_real_testing_checklist_covers_sandbox_smoke_flow() -> None:
    doc_path = REPO_ROOT / "docs" / "real-testing.md"
    assert doc_path.is_file(), f"Missing documented checklist: {doc_path}"
    content = doc_path.read_text(encoding="utf-8")

    for required_token in (
        "jobbot doctor",
        "--sandbox-db",
        "jobbot eval",
        "jobbot run",
        "jobbot review",
        "--stop-before-submit",
        "pre_submit.png",
    ):
        assert required_token in content


def test_sandbox_db_smoke_flow_doctor_eval_review_and_stop_before_submit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    profile_path = prod_dir / "master_profile.json"
    profile_path.write_text(
        (REPO_ROOT / "master_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "fake-sandbox-key")

    with _local_sandbox_server(profile_path) as (base_url, submitted_payloads):
        config_data = {
            "workspace_dir": str(prod_dir),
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
        config_path = prod_dir / "jobbot.config.json"
        config_path.write_text(json.dumps(config_data, indent=2), encoding="utf-8")

        sandbox_db = tmp_path / "sandbox-area" / "golden.sqlite3"
        base_args = ["--config", str(config_path), "--sandbox-db", str(sandbox_db)]
        cli = CliRunner()

        # 1. Preflight doctor check
        doctor_res = cli.invoke(
            app,
            [*base_args, "doctor", "--check-providers", "--check-sources"],
        )
        assert doctor_res.exit_code == 0, doctor_res.output

        # 2. Bounded sandbox eval (--limit 2) with real Chromium 1-page PDF rendering
        eval_res = cli.invoke(app, [*base_args, "eval", "--limit", "2"])
        assert eval_res.exit_code == 0, eval_res.output
        assert "Sandbox Evaluation Report" in eval_res.output

        report_file = sandbox_db.parent / "golden-eval_report.json"
        assert report_file.is_file()
        report_json = json.loads(report_file.read_text(encoding="utf-8"))
        assert report_json["pipeline"]["discovery"]["total_enqueued"] == 2
        assert report_json["hard_constraints"]["rejected"] == 1
        assert report_json["hard_constraints"]["breakdown"] == {"excluded_title_keyword": 1}
        assert report_json["pdf_verification"]["pass_rate"] == pytest.approx(1.0)

        # 3. Interactive review approval
        review_res = cli.invoke(app, [*base_args, "review"], input="a\n")
        assert review_res.exit_code == 0, review_res.output
        assert "approved=1" in review_res.output

        # 4. --stop-before-submit dry-run in real Chromium
        submit_res = cli.invoke(
            app,
            [*base_args, "submit", "--stop-before-submit", "--headless"],
        )
        assert submit_res.exit_code == 0, submit_res.output
        assert "pre_submit_paused=1" in submit_res.output
        assert "submitted=0" in submit_res.output
        assert submitted_payloads == []

    # Production directory remains untouched
    assert not (prod_dir / ".jobbot").exists()

    async def _load_apps():
        async with DurableJobQueue(sandbox_db) as queue:
            return await queue.list_applications()

    apps = asyncio.run(_load_apps())
    assert len(apps) == 2
    by_id = {a.listing.job_id: a for a in apps}
    assert by_id["gh-202"].status == ApplicationStatus.SKIPPED
    target_app = by_id["gh-201"]
    assert target_app.status == ApplicationStatus.PENDING_SUBMISSION
    outcome = target_app.get_submission_outcome()
    assert outcome is not None
    assert outcome.mode == SubmissionMode.STOP_BEFORE_SUBMIT
    assert outcome.pre_submit_screenshot_path is not None
    assert outcome.pre_submit_screenshot_path.is_file()
    assert str(outcome.pre_submit_screenshot_path).startswith(
        str((sandbox_db.parent / "golden-artifacts").resolve())
    )
