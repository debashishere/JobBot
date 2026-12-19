"""Real-browser end-to-end verification of `jobbot ui` and the compiled Pipeline Cockpit SPA."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Iterator

import httpx
from playwright.async_api import async_playwright, expect
import pytest

from jobbot import ApplicationStatus, DurableJobQueue, SubmissionMode, load_master_profile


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


_VERIFICATION_PROMPT_HTML = """<!doctype html>
<html>
  <head><title>Verification Required</title></head>
  <body>
    <main class="verification">
      <h1>Verify Your Identity</h1>
      <p>Enter the verification code sent to your email to finalize your application.</p>
      <label for="security_code">Security Code</label>
      <input id="security_code" name="security_code" type="text" />
    </main>
  </body>
</html>
"""


@contextmanager
def _local_fixture_server(profile_path: Path) -> Iterator[tuple[str, list[bytes]]]:
    profile = load_master_profile(profile_path)
    bullets = [
        bullet
        for section in (profile.experience, profile.projects, profile.education)
        for entry in section
        for bullet in entry.bullets
    ]
    submitted_payloads: list[bytes] = []
    published_iso = datetime.now(timezone.utc).isoformat()

    class _FixtureHandler(BaseHTTPRequestHandler):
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
                    "id": "chatcmpl-ui-e2e",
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
                self._send(200, "text/html; charset=utf-8", _VERIFICATION_PROMPT_HTML.encode("utf-8"))
                return

            self._send(404, "text/plain; charset=utf-8", b"Not Found")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", submitted_payloads
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_test_config(tmp_path: Path, base_url: str) -> tuple[Path, Path]:
    profile_path = tmp_path / "master_profile.json"
    shutil.copyfile(REPO_ROOT / "master_profile.example.json", profile_path)

    raw = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    raw["workspace_dir"] = str(tmp_path)
    raw["profile_path"] = str(profile_path)
    raw["db_path"] = ".jobbot/jobbot.sqlite3"
    raw["artifacts_dir"] = ".jobbot/artifacts"
    raw["browser_profile_dir"] = ".jobbot/browser-profile"
    raw["matching"] = {
        "min_embedding_similarity": 0.35,
        "min_fit_score": 0.7,
        "top_k_bullets": 8,
    }
    raw["providers"] = {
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
    }
    raw["sources"] = [
        {
            "type": "rss",
            "feed_url": f"{base_url}/feed.xml",
            "name": "Acme Careers",
            "enabled": True,
        }
    ]
    raw["auto_approve"] = {
        "enabled": False,
        "allowed_ats": [],
        "allowed_companies": [],
        "min_fit_score": 0.85,
    }

    config_path = tmp_path / "jobbot.config.json"
    config_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    return profile_path, config_path


@contextmanager
def _running_jobbot_ui(config_path: Path, sandbox_dir: Path) -> Iterator[str]:
    port = _find_free_port()
    env = os.environ.copy()
    env["OPENAI_API_KEY"] = "fake-local-e2e-key"
    pythonpath_entries = [str(REPO_ROOT / "src")]
    if env.get("PYTHONPATH"):
        pythonpath_entries.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath_entries)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from jobbot.cli import app; app()",
            "--config",
            str(config_path),
            "--sandbox-dir",
            str(sandbox_dir),
            "ui",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate(timeout=2)
                raise RuntimeError(
                    f"`jobbot ui` exited early with {proc.returncode}\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
                )
            try:
                res = httpx.get(f"{base_url}/api/health", timeout=1.0)
                if res.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        else:
            raise TimeoutError(f"Timed out waiting for `jobbot ui` on {base_url}")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


async def test_ui_e2e_browser_cockpit_full_workflow(tmp_path: Path) -> None:
    profile_path = tmp_path / "master_profile.json"
    shutil.copyfile(REPO_ROOT / "master_profile.example.json", profile_path)

    with _local_fixture_server(profile_path) as (fixture_url, submitted_payloads):
        _, config_path = _write_test_config(tmp_path, fixture_url)
        sandbox_dir = tmp_path / "sandbox"

        with _running_jobbot_ui(config_path, sandbox_dir) as ui_url:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    page = await browser.new_page()
                    console_errors: list[str] = []
                    page.on(
                        "pageerror",
                        lambda exc: console_errors.append(str(exc)),
                    )

                    await page.goto(ui_url, wait_until="networkidle")
                    await expect(page.get_by_role("status", name="SSE connection: Live")).to_be_visible(timeout=10000)

                    # Trigger Discover
                    await page.get_by_role("button", name="Discover", exact=True).click()
                    run_strip = page.get_by_role("region", name="Live run progress")
                    await expect(run_strip).to_contain_text(
                        "Discover completed: 2 discovered, 2 enqueued, 0 deduplicated, 0 stale",
                        timeout=15000,
                    )

                    # Enable Skip discover in Run options, then trigger Pipeline
                    await page.get_by_role("button", name="Run options", exact=True).click()
                    options_region = page.get_by_role("region", name="Run options")
                    await options_region.get_by_label("Skip discover").check()
                    await options_region.get_by_role("button", name="Close run options").click()

                    await page.get_by_role("button", name="Pipeline", exact=True).click()
                    await expect(run_strip).to_contain_text("Pipeline completed:", timeout=30000)
                    await expect(run_strip).to_contain_text("1 awaiting approval", timeout=30000)

                    # Needs Review bucket should show Senior Backend Engineer; Skipped should have 1
                    buckets = page.get_by_role("navigation", name="Queue buckets")
                    await expect(buckets.get_by_role("button", name="Needs Review 1")).to_be_visible()
                    await expect(buckets.get_by_role("button", name="Skipped 1")).to_be_visible()

                    await buckets.get_by_role("button", name="Needs Review 1").click()
                    await expect(
                        page.get_by_role("button", name="Senior Backend Engineer Acme Corp")
                    ).to_be_visible()

                    # Slice 2: Inspect Needs Review dossier, Artifacts PDF preview, and Approve
                    pdf_responses: list[tuple[str, int, str]] = []
                    page.on(
                        "response",
                        lambda resp: pdf_responses.append(
                            (
                                resp.url,
                                resp.status,
                                resp.headers.get("content-type", ""),
                            )
                        )
                        if "/artifacts/resume.pdf" in resp.url
                        else None,
                    )

                    await page.get_by_role("button", name="Senior Backend Engineer Acme Corp").click()
                    detail_pane = page.get_by_role("complementary", name="Application detail")
                    await expect(detail_pane.get_by_role("heading", name="Senior Backend Engineer")).to_be_visible()

                    await detail_pane.get_by_role("tab", name="Artifacts").click()
                    resume_frame = detail_pane.locator('iframe[title="resume.pdf preview"]')
                    await expect(resume_frame).to_be_visible()
                    await expect(
                        detail_pane.get_by_role("button", name="cover_letter.pdf")
                    ).to_be_visible()
                    deadline = time.monotonic() + 5.0
                    while not pdf_responses and time.monotonic() < deadline:
                        await asyncio.sleep(0.05)
                    assert pdf_responses, "Expected browser to fetch /artifacts/resume.pdf"
                    assert pdf_responses[0][1] == 200
                    assert "application/pdf" in pdf_responses[0][2]

                    await detail_pane.get_by_role("button", name="Approve").click()
                    await expect(buckets.get_by_role("button", name="Needs Review 0")).to_be_visible()
                    await expect(buckets.get_by_role("button", name="Ready to Submit 1")).to_be_visible()

                    await buckets.get_by_role("button", name="Ready to Submit 1").click()
                    await expect(
                        page.get_by_role("button", name="Senior Backend Engineer Acme Corp")
                    ).to_be_visible()

                    # Slice 3: Submit in stop_before_submit mode -> pre_submit.png
                    await page.get_by_role("button", name="Run options", exact=True).click()
                    options_region = page.get_by_role("region", name="Run options")
                    await options_region.get_by_label("Submit mode").select_option("stop_before_submit")
                    await options_region.get_by_label("Headless browser").check()
                    await options_region.get_by_role("button", name="Close run options").click()

                    await page.get_by_role("button", name="Submit", exact=True).click()
                    await expect(run_strip).to_contain_text(
                        "Submit completed: 0 submitted, 1 pre-submit paused, 0 failed",
                        timeout=30000,
                    )
                    assert submitted_payloads == []
                    await expect(buckets.get_by_role("button", name="Ready to Submit 1")).to_be_visible()

                    await detail_pane.get_by_role("button", name="pre_submit.png").click()
                    pre_submit_img = detail_pane.locator('img[alt="pre_submit.png preview"]')
                    await expect(pre_submit_img).to_be_visible()
                    await expect(pre_submit_img).to_have_js_property("complete", True)
                    natural_width = await pre_submit_img.evaluate("img => img.naturalWidth")
                    assert natural_width > 0

                    # Slice 4: Live Submit -> Human Handoff resolution -> confirmation.png
                    await page.get_by_role("button", name="Run options", exact=True).click()
                    options_region = page.get_by_role("region", name="Run options")
                    await options_region.get_by_label("Submit mode").select_option("live")
                    await options_region.get_by_role("button", name="Close run options").click()

                    await page.get_by_role("button", name="Submit", exact=True).click()
                    live_dialog = page.get_by_role("alertdialog", name="Confirm live submission")
                    await expect(live_dialog).to_be_visible()
                    await live_dialog.get_by_role("button", name="Confirm live submit").click()

                    handoff_banner = page.get_by_role("region", name="Human handoff required")
                    await expect(handoff_banner).to_be_visible(timeout=30000)
                    await expect(handoff_banner).to_contain_text("Senior Backend Engineer — Acme Corp")
                    await expect(handoff_banner).to_contain_text("verification_prompt")

                    await handoff_banner.get_by_role("button", name="Mark Submitted").click()
                    await expect(handoff_banner).to_be_hidden(timeout=15000)
                    await expect(run_strip).to_contain_text(
                        "Submit completed: 1 submitted, 0 pre-submit paused, 0 failed",
                        timeout=15000,
                    )

                    await expect(buckets.get_by_role("button", name="Ready to Submit 0")).to_be_visible()
                    await expect(buckets.get_by_role("button", name="Submitted 1")).to_be_visible()

                    await buckets.get_by_role("button", name="Submitted 1").click()
                    await page.get_by_role("button", name="Senior Backend Engineer Acme Corp").click()
                    await detail_pane.get_by_role("tab", name="Artifacts").click()

                    await expect(detail_pane.get_by_role("button", name="pre_submit.png")).to_be_visible()
                    await detail_pane.get_by_role("button", name="confirmation.png").click()
                    confirm_img = detail_pane.locator('img[alt="confirmation.png preview"]')
                    await expect(confirm_img).to_be_visible()
                    await expect(confirm_img).to_have_js_property("complete", True)
                    confirm_width = await confirm_img.evaluate("img => img.naturalWidth")
                    assert confirm_width > 0

                    assert console_errors == []
                finally:
                    await browser.close()

        assert len(submitted_payloads) == 1
        assert b"Alex" in submitted_payloads[0]
        assert b"Rivera" in submitted_payloads[0]
        assert b"%PDF-" in submitted_payloads[0]

        async with DurableJobQueue(sandbox_dir / "jobbot.sqlite3") as queue:
            apps = await queue.list_applications()

        by_job_id = {app.listing.job_id: app for app in apps}
        assert set(by_job_id) == {"gh-101", "gh-102"}
        assert by_job_id["gh-102"].status == ApplicationStatus.SKIPPED
        submitted_app = by_job_id["gh-101"]
        assert submitted_app.status == ApplicationStatus.SUBMITTED
        outcome = submitted_app.get_submission_outcome()
        assert outcome is not None
        assert outcome.mode == SubmissionMode.LIVE
        assert outcome.pre_submit_screenshot_path is not None
        assert outcome.pre_submit_screenshot_path.is_file()
        assert outcome.confirmation_screenshot_path is not None
        assert outcome.confirmation_screenshot_path.is_file()
