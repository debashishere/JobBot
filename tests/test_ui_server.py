"""Tests for the local loopback FastAPI backend (`ui_server.py` and `jobbot ui`)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from typer.testing import CliRunner

from jobbot import (
    ApplicationStatus,
    ApprovalDecision,
    DurableJobQueue,
    JobListing,
    ProvenanceReport,
    Stage,
    SubmissionMode,
    TailoredPackage,
    create_ui_app,
    is_loopback_host,
    load_config,
    shutdown_logging,
)
from jobbot.cli import app
from jobbot.submission import ATSSubmissionResult, ATSSubmissionStatus, ATSSubmitterRegistry


REPO_ROOT = Path(__file__).resolve().parent.parent
cli_runner = CliRunner()


@pytest.fixture(autouse=True)
def _cleanup_logging() -> Any:
    yield
    shutdown_logging()


def _make_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, base_url: str = "http://127.0.0.1:9999"):
    profile_path = tmp_path / "master_profile.json"
    shutil.copyfile(REPO_ROOT / "master_profile.example.json", profile_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-value-123456")

    raw = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    raw["workspace_dir"] = str(tmp_path)
    raw["profile_path"] = str(profile_path)
    raw["providers"]["embedding"] = {
        "provider": "openai",
        "model": "text-embedding-3-small",
        "base_url": f"{base_url}/v1",
        "api_key_env": "OPENAI_API_KEY",
        "dimensions": 3,
    }
    raw["providers"]["matching"] = {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "base_url": f"{base_url}/v1",
        "api_key_env": "OPENAI_API_KEY",
    }
    raw["providers"]["tailoring"] = {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "base_url": f"{base_url}/v1",
        "api_key_env": "OPENAI_API_KEY",
    }
    raw["sources"] = [
        {
            "type": "rss",
            "feed_url": f"{base_url}/feed.xml",
            "name": "Local Mock RSS",
            "enabled": True,
        }
    ]
    cfg_path = tmp_path / "jobbot.config.json"
    cfg_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    return cfg_path, load_config(cfg_path, sandbox_dir=tmp_path / "sandbox")


def test_is_loopback_host_and_cli_rejects_non_loopback(tmp_path: Path) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("0.0.0.0") is False
    assert is_loopback_host("192.168.1.50") is False

    cfg_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", cfg_path)
    res = cli_runner.invoke(
        app,
        ["--config", str(cfg_path), "ui", "--host", "0.0.0.0"],
    )
    assert res.exit_code == 2
    assert "loopback" in res.output.lower()


def test_config_health_queue_applications_artifacts_approval_and_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, config = _make_config(tmp_path, monkeypatch)

    async def _seed() -> tuple[str, str, str]:
        async with DurableJobQueue(config.db_path) as queue:
            a1 = (
                await queue.enqueue_listing(
                    JobListing(
                        job_id="job-1",
                        title="Senior Backend Engineer",
                        company="Acme Corp",
                        apply_url="https://boards.greenhouse.io/acme/jobs/1",
                        description="Python asyncio backend",
                        posted_at=datetime.now(timezone.utc),
                        source="greenhouse",
                        location="Remote",
                        work_mode="remote",
                    )
                )
            ).application
            a2 = (
                await queue.enqueue_listing(
                    JobListing(
                        job_id="job-2",
                        title="Platform Engineer",
                        company="Northwind",
                        apply_url="https://jobs.lever.co/northwind/2",
                        description="Distributed systems",
                        posted_at=datetime.now(timezone.utc),
                        source="lever",
                    )
                )
            ).application
            a3 = (
                await queue.enqueue_listing(
                    JobListing(
                        job_id="job-3",
                        title="Infra Engineer",
                        company="Beta",
                        apply_url="https://jobs.ashbyhq.com/beta/3",
                        description="SQLite & Python",
                        posted_at=datetime.now(timezone.utc),
                        source="ashby",
                    )
                )
            ).application

            app1_dir = config.artifacts_dir / a1.application_id
            app1_dir.mkdir(parents=True, exist_ok=True)
            resume_pdf = app1_dir / "resume.pdf"
            cover_pdf = app1_dir / "cover_letter.pdf"
            cover_txt = app1_dir / "cover_letter.txt"
            pkg_json = app1_dir / "package.json"
            resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            cover_txt.write_text("Cover letter body", encoding="utf-8")
            pkg_json.write_text('{"ok": true}', encoding="utf-8")

            pkg = TailoredPackage(
                resume_pdf_path=resume_pdf,
                cover_letter_pdf_path=cover_pdf,
                cover_letter_txt_path=cover_txt,
                package_json_path=pkg_json,
                provenance_report=ProvenanceReport(passed=True),
                kept_bullet_ids=("b1",),
                trimmed_bullet_ids=(),
            )
            await queue.claim_next(Stage.MATCHING, "w")
            await queue.complete_stage(a1.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING)
            await queue.claim_next(Stage.TAILORING, "w")
            await queue.complete_stage(
                a1.application_id,
                Stage.TAILORING,
                ApplicationStatus.AWAITING_APPROVAL,
                payload=pkg,
            )

            await queue.claim_next(Stage.MATCHING, "w")
            await queue.fail_stage(a2.application_id, Stage.MATCHING, error="boom")

            await queue.claim_next(Stage.MATCHING, "w")
            await queue.complete_stage(a3.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING)
            await queue.claim_next(Stage.TAILORING, "w")
            await queue.complete_stage(
                a3.application_id,
                Stage.TAILORING,
                ApplicationStatus.PENDING_SUBMISSION,
                payload=pkg,
            )
            # Stale SUBMISSION claim (must NOT be auto-recovered on server startup per ADR 0005)
            await queue.claim_next(Stage.SUBMISSION, "w")
            return a1.application_id, a2.application_id, a3.application_id

    app1_id, app2_id, app3_id = asyncio.run(_seed())
    ui_app = create_ui_app(config)

    with TestClient(ui_app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "active_run": None, "pending_handoff": None}

        cfg_res = client.get("/api/config")
        assert cfg_res.status_code == 200
        cfg_json = cfg_res.json()
        assert cfg_json["providers"]["matching"]["api_key_env"] == "OPENAI_API_KEY"
        assert "sk-test-secret-value-123456" not in json.dumps(cfg_json)

        q_status = client.get("/api/queue/status")
        assert q_status.status_code == 200
        assert q_status.json()["total"] == 3
        assert q_status.json()["counts"]["awaiting_approval"] == 1
        assert q_status.json()["counts"]["failed"] == 1
        assert q_status.json()["counts"]["submission"] == 1

        list_res = client.get("/api/applications", params={"q": "Acme", "limit": 10, "offset": 0})
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1
        assert list_res.json()["items"][0]["application_id"] == app1_id

        detail_res = client.get(f"/api/applications/{app1_id}")
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert detail["available_artifacts"] == [
            "resume.pdf",
            "cover_letter.pdf",
            "cover_letter.txt",
            "package.json",
        ]
        assert detail["tailored_package"]["resume_pdf_url"].endswith("/artifacts/resume.pdf")

        pdf_res = client.get(f"/api/applications/{app1_id}/artifacts/resume.pdf")
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert "inline" in pdf_res.headers.get("content-disposition", "")
        assert pdf_res.content.startswith(b"%PDF-")

        bad_art = client.get(f"/api/applications/{app1_id}/artifacts/secret.txt")
        assert bad_art.status_code == 404
        assert bad_art.json()["error"]["code"] == "artifact_not_found"

        approve_res = client.post(
            f"/api/applications/{app1_id}/approval",
            json={"decision": "approve"},
        )
        assert approve_res.status_code == 200
        assert approve_res.json()["status"] == "pending_submission"

        retry_failed = client.post(
            f"/api/applications/{app2_id}/retry",
            json={"target_status": "pending_matching", "detail": "Retry failed match"},
        )
        assert retry_failed.status_code == 200
        assert retry_failed.json()["status"] == "pending_matching"

        # ADR 0005: SUBMISSION requeue requires explicit confirmation
        retry_sub_no_confirm = client.post(
            f"/api/applications/{app3_id}/retry",
            json={"target_status": "pending_submission"},
        )
        assert retry_sub_no_confirm.status_code == 409
        assert retry_sub_no_confirm.json()["error"]["code"] == "submission_requeue_confirmation_required"

        retry_sub_confirmed = client.post(
            f"/api/applications/{app3_id}/retry",
            json={"target_status": "pending_submission", "confirm_submission_requeue": True},
        )
        assert retry_sub_confirmed.status_code == 200
        assert retry_sub_confirmed.json()["status"] == "pending_submission"

        missing_app = client.get("/api/applications/does-not-exist")
        assert missing_app.status_code == 404
        assert missing_app.json()["error"]["code"] == "application_not_found"


async def test_runs_discover_pipeline_lock_sse_and_handoff_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published_iso = datetime.now(timezone.utc).isoformat()

    async def _mock_transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed.xml":
            rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Local</title>
<item>
  <guid>job-101</guid>
  <title>Senior Backend Engineer</title>
  <company>Acme Corp</company>
  <location>Remote</location>
  <link>https://boards.greenhouse.io/acme/jobs/101</link>
  <pubDate>{published_iso}</pubDate>
  <description>Python asyncio backend</description>
</item>
</channel></rss>"""
            return httpx.Response(200, text=rss)
        if request.url.path == "/v1/embeddings":
            req_json = json.loads(request.content.decode("utf-8"))
            data = [
                {"object": "embedding", "index": i, "embedding": [1.0, 0.0, 0.0]}
                for i, _ in enumerate(req_json["input"])
            ]
            return httpx.Response(200, json={"object": "list", "data": data})
        if request.url.path == "/v1/chat/completions":
            req_json = json.loads(request.content.decode("utf-8"))
            combined = "\n".join(str(m.get("content", "")) for m in req_json["messages"])
            if "Top Retrieved Verified Bullets" in combined:
                content_obj = {
                    "fit_score": 0.92,
                    "missing_must_haves": [],
                    "matching_highlights": ["Python asyncio"],
                }
            else:
                content_obj = {
                    "summary": "Backend engineer",
                    "selected_bullets": [{"bullet_id": "exp-eds-1", "text": "Built async backend services"}],
                    "cover_letter_salutation": "Dear Hiring Team,",
                    "cover_letter_paragraphs": ["Excited to apply."],
                    "cover_letter_closing": "Sincerely,",
                }
            return httpx.Response(
                200,
                json={"choices": [{"index": 0, "message": {"content": json.dumps(content_obj)}}]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_mock_transport_handler)
    _, config = _make_config(tmp_path, monkeypatch, base_url="http://mock-local")

    class _FakePage:
        url = "https://boards.greenhouse.io/acme/jobs/101"

        async def screenshot(self, *, path: Path, full_page: bool = True) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"PNG")

        async def close(self) -> None:
            return None

    class _FakeContext:
        async def new_page(self) -> _FakePage:
            return _FakePage()

    @asynccontextmanager
    async def _fake_browser_ctx(*_a: Any, **_kw: Any):
        yield _FakeContext()

    class _HandoffSubmitter:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: Any) -> ATSSubmissionResult:
            assert request.handoff is not None
            decision = await request.handoff(
                reason="captcha",
                missing_fields=(),
                current_url=request.page.url,
            )
            if decision.value == "submitted":
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.SUBMITTED,
                    final_url="https://boards.greenhouse.io/acme/jobs/101/confirmation",
                    confirmation_text="Application Received",
                )
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.FAILED,
                final_url=request.page.url,
                error="handoff failed",
            )

    ui_app = create_ui_app(
        config,
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
        submit_registry=ATSSubmitterRegistry((_HandoffSubmitter(),)),
        browser_context_provider=_fake_browser_ctx,
    )

    async with ui_app.router.lifespan_context(ui_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ui_app),
            base_url="http://127.0.0.1:8765",
        ) as client:
            hub = ui_app.state.sse_hub
            observed_events: list[tuple[str, dict[str, Any]]] = []

            async with hub.subscribe() as sub_q:
                disc_res = await client.post("/api/runs/discover", json={})
                assert disc_res.status_code == 202
                run_id = disc_res.json()["run_id"]

                # Wait for discover run to finish via SSE queue
                while True:
                    ev_name, payload = await asyncio.wait_for(sub_q.get(), timeout=5.0)
                    observed_events.append((ev_name, payload))
                    if ev_name == "run_finished" and payload["run_id"] == run_id:
                        break

                event_names = [name for name, _ in observed_events]
                assert "run_started" in event_names
                assert "discovery_source_completed" in event_names
                assert "application_updated" in event_names
                assert "run_finished" in event_names

                apps_res = await client.get("/api/applications")
                app_id = apps_res.json()["items"][0]["application_id"]

                # Move manually to PENDING_SUBMISSION for handoff API test
                queue = ui_app.state.queue
                app_dir = config.artifacts_dir / app_id
                app_dir.mkdir(parents=True, exist_ok=True)
                for p in (app_dir / "resume.pdf", app_dir / "cover_letter.pdf"):
                    p.write_bytes(b"%PDF-1.4\n%%EOF\n")
                (app_dir / "cover_letter.txt").write_text("hi", encoding="utf-8")
                (app_dir / "package.json").write_text("{}", encoding="utf-8")
                pkg = TailoredPackage(
                    resume_pdf_path=app_dir / "resume.pdf",
                    cover_letter_pdf_path=app_dir / "cover_letter.pdf",
                    cover_letter_txt_path=app_dir / "cover_letter.txt",
                    package_json_path=app_dir / "package.json",
                    provenance_report=ProvenanceReport(passed=True),
                    kept_bullet_ids=("exp-eds-1",),
                    trimmed_bullet_ids=(),
                )
                await queue.claim_next(Stage.MATCHING, "w")
                await queue.complete_stage(app_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING)
                await queue.claim_next(Stage.TAILORING, "w")
                await queue.complete_stage(
                    app_id,
                    Stage.TAILORING,
                    ApplicationStatus.AWAITING_APPROVAL,
                    payload=pkg,
                )
                await queue.record_approval(app_id, ApprovalDecision.APPROVE)

                # Start submit run and verify 409 lock while active + handoff resolution
                submit_res = await client.post(
                    "/api/runs/submit",
                    json={"mode": "live", "headless": True},
                )
                assert submit_res.status_code == 202

                while True:
                    ev_name, payload = await asyncio.wait_for(sub_q.get(), timeout=5.0)
                    if ev_name == "handoff_required":
                        break

                overlap_res = await client.post("/api/runs/discover", json={})
                assert overlap_res.status_code == 409
                assert overlap_res.json()["error"]["code"] == "run_in_progress"

                bad_handoff = await client.post(
                    "/api/runs/current/handoff",
                    json={"application_id": "wrong-id", "decision": "submitted"},
                )
                assert bad_handoff.status_code == 409

                resolve_res = await client.post(
                    "/api/runs/current/handoff",
                    json={"application_id": app_id, "decision": "submitted"},
                )
                assert resolve_res.status_code == 200

                while True:
                    ev_name, payload = await asyncio.wait_for(sub_q.get(), timeout=5.0)
                    if ev_name == "run_finished" and payload["kind"] == "submit":
                        assert payload["status"] == "completed"
                        assert payload["summary"]["submitted"] == 1
                        break


def test_ui_serves_bundled_static_spa_alongside_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, config = _make_config(tmp_path, monkeypatch)
    ui_app = create_ui_app(config)

    with TestClient(ui_app) as client:
        root_res = client.get("/")
        assert root_res.status_code == 200
        assert "text/html" in root_res.headers.get("content-type", "")
        assert '<div id="root"></div>' in root_res.text
        assert "Pipeline Cockpit" in root_res.text

        asset_paths = re.findall(r'(?:src|href)="(/assets/[^"]+)"', root_res.text)
        assert asset_paths, "Expected built JS/CSS asset references in bundled index.html"
        for asset_path in asset_paths:
            asset_res = client.get(asset_path)
            assert asset_res.status_code == 200, f"Missing built static asset: {asset_path}"

        queue_res = client.get("/api/queue/status")
        assert queue_res.status_code == 200
        assert queue_res.json()["total"] == 0
