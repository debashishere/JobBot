"""Tests for `jobbot doctor` environment, queue, browser, provider, and source preflight."""

from __future__ import annotations

from contextlib import asynccontextmanager
import json
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from jobbot.browser import ChromiumNotInstalledError
import httpx

from jobbot.config import load_config
from jobbot.doctor import (
    CheckStatus,
    DoctorCheck,
    DoctorReport,
    doctor_from_config_path,
    format_doctor_report,
    run_doctor,
)
from jobbot.embeddings import PROFILE_BULLET_KIND, EmbeddingStore
from jobbot.models import ApplicationStatus, JobListing, Stage
from jobbot.queue import DurableJobQueue


REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_workspace(
    tmp_path: Path,
    *,
    profile_payload: dict[str, object] | None = None,
) -> tuple[Path, Path]:
    config_path = tmp_path / "jobbot.config.json"
    profile_path = tmp_path / "master_profile.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_path)
    if profile_payload is None:
        shutil.copyfile(REPO_ROOT / "master_profile.example.json", profile_path)
    else:
        profile_path.write_text(json.dumps(profile_payload), encoding="utf-8")

    raw_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    raw_cfg["profile_path"] = "master_profile.json"
    config_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    return config_path, profile_path


def _make_fake_playwright_factory(
    *,
    events: list[str] | None = None,
    launch_error: Exception | None = None,
):
    recorded = events if events is not None else []

    class _FakeBrowser:
        async def new_page(self) -> Any:
            raise AssertionError("doctor chromium check does not need to open a page")

        async def close(self) -> None:
            recorded.append("browser.close")

    class _FakeChromium:
        executable_path = "/usr/bin/chromium"

        async def launch(self, **kwargs: object) -> _FakeBrowser:
            recorded.append(f"chromium.launch:headless={kwargs.get('headless')}")
            if launch_error is not None:
                raise launch_error
            return _FakeBrowser()

        async def launch_persistent_context(self, user_data_dir: str, **kwargs: object) -> Any:
            raise AssertionError("doctor should not launch persistent context")

    class _FakePlaywright:
        chromium = _FakeChromium()

    @asynccontextmanager
    async def _factory():
        recorded.append("playwright.enter")
        try:
            yield _FakePlaywright()
        finally:
            recorded.append("playwright.exit")

    return _factory


async def test_doctor_validates_config_and_master_profile_with_checklist_formatting(
    tmp_path: Path,
) -> None:
    fake_pw = _make_fake_playwright_factory()
    missing_cfg = tmp_path / "missing.config.json"
    missing_report = await doctor_from_config_path(missing_cfg, playwright_factory=fake_pw)
    assert isinstance(missing_report, DoctorReport)
    assert missing_report.has_failures is True
    assert missing_report.exit_code == 1
    cfg_check = missing_report.get("config")
    assert isinstance(cfg_check, DoctorCheck)
    assert cfg_check.status is CheckStatus.FAIL
    assert cfg_check.remediation is not None
    assert "jobbot.config" in cfg_check.remediation.lower() or "--config" in cfg_check.remediation

    rendered_missing = format_doctor_report(missing_report)
    assert "[FAIL] config:" in rendered_missing
    assert "Remediation:" in rendered_missing

    config_path, profile_path = _write_workspace(tmp_path)
    profile_path.write_text(json.dumps({"identity": {}}), encoding="utf-8")
    bad_profile_report = await doctor_from_config_path(config_path, playwright_factory=fake_pw)
    assert bad_profile_report.has_failures is True
    assert bad_profile_report.exit_code == 1
    assert bad_profile_report.get("config").status is CheckStatus.PASS  # type: ignore[union-attr]
    profile_check = bad_profile_report.get("master_profile")
    assert profile_check is not None
    assert profile_check.status is CheckStatus.FAIL
    assert profile_check.remediation is not None

    config_path, _ = _write_workspace(tmp_path)
    valid_report = await doctor_from_config_path(config_path, playwright_factory=fake_pw)
    assert valid_report.has_failures is False
    assert valid_report.exit_code == 0
    assert valid_report.get("config").status is CheckStatus.PASS  # type: ignore[union-attr]
    assert valid_report.get("master_profile").status is CheckStatus.PASS  # type: ignore[union-attr]
    rendered_valid = format_doctor_report(valid_report)
    assert "[PASS] config:" in rendered_valid
    assert "[PASS] master_profile:" in rendered_valid
    assert "Summary:" in rendered_valid


async def test_doctor_checks_sqlite_queue_and_embedding_consistency_without_mutation(
    tmp_path: Path,
) -> None:
    # 1. Non-existent DB emits WARN without creating a file on disk.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_cfg_path, _ = _write_workspace(fresh_dir)
    fresh_cfg = load_config(fresh_cfg_path)
    assert not fresh_cfg.db_path.exists()

    fresh_report = await run_doctor(fresh_cfg, playwright_factory=_make_fake_playwright_factory())
    assert fresh_report.exit_code == 0
    assert not fresh_cfg.db_path.exists()
    assert fresh_report.get("sqlite_queue") is not None
    assert fresh_report.get("sqlite_queue").status is CheckStatus.WARN  # type: ignore[union-attr]
    assert fresh_report.get("embedding_store") is not None
    assert fresh_report.get("embedding_store").status is CheckStatus.WARN  # type: ignore[union-attr]

    # 2. Valid DB with active claim and matching embedding dimensions passes without mutating claims.
    valid_dir = tmp_path / "valid"
    valid_dir.mkdir()
    valid_cfg_path, _ = _write_workspace(valid_dir)
    raw_cfg = json.loads(valid_cfg_path.read_text(encoding="utf-8"))
    raw_cfg["providers"]["embedding"]["dimensions"] = 4
    valid_cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    valid_cfg = load_config(valid_cfg_path)

    async with DurableJobQueue(valid_cfg.db_path) as queue:
        listing = JobListing(
            job_id="gh-1",
            title="Backend Engineer",
            company="Acme",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
            description="Python systems",
            posted_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
            source="greenhouse",
        )
        app = (await queue.enqueue_listing(listing)).application
        await queue.claim_next(Stage.MATCHING, worker_id="stale-worker")

    async with EmbeddingStore(valid_cfg.db_path) as store:
        await store.upsert(
            PROFILE_BULLET_KIND,
            "b-1",
            [1.0, 0.0, 0.0, 0.0],
            model_id="ollama:nomic-embed-text@4",
            content_hash="abc",
        )

    valid_report = await run_doctor(valid_cfg, playwright_factory=_make_fake_playwright_factory())
    assert valid_report.exit_code == 0
    assert valid_report.get("sqlite_queue").status is CheckStatus.PASS  # type: ignore[union-attr]
    emb_check = valid_report.get("embedding_store")
    assert emb_check is not None
    assert emb_check.status is CheckStatus.PASS
    assert "4" in emb_check.summary

    # Verify stale MATCHING claim was NOT mutated by read-only doctor check.
    conn = sqlite3.connect(valid_cfg.db_path)
    status_row = conn.execute(
        "SELECT status, claimed_by FROM applications WHERE application_id = ?",
        (app.application_id,),
    ).fetchone()
    conn.close()
    assert status_row == (ApplicationStatus.MATCHING.value, "stale-worker")

    # 3. Queue-only DB (no embeddings table yet) emits PASS for queue and WARN for embeddings.
    queue_only_dir = tmp_path / "queue_only"
    queue_only_dir.mkdir()
    queue_only_cfg_path, _ = _write_workspace(queue_only_dir)
    queue_only_cfg = load_config(queue_only_cfg_path)
    async with DurableJobQueue(queue_only_cfg.db_path):
        pass
    queue_only_report = await run_doctor(queue_only_cfg, playwright_factory=_make_fake_playwright_factory())
    assert queue_only_report.exit_code == 0
    assert queue_only_report.get("sqlite_queue").status is CheckStatus.PASS  # type: ignore[union-attr]
    assert queue_only_report.get("embedding_store").status is CheckStatus.WARN  # type: ignore[union-attr]

    # 4. Mixed stored dimensions in EmbeddingStore fails with remediation.
    conn = sqlite3.connect(valid_cfg.db_path)
    conn.execute(
        """
        INSERT INTO embeddings (kind, item_id, dimensions, vector, model_id, content_hash)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (PROFILE_BULLET_KIND, "b-bad", 8, b"\x00" * (8 * 4), "ollama:nomic-embed-text@4", "bad"),
    )
    conn.commit()
    conn.close()
    mismatch_report = await run_doctor(valid_cfg, playwright_factory=_make_fake_playwright_factory())
    assert mismatch_report.exit_code == 1
    assert mismatch_report.get("embedding_store").status is CheckStatus.FAIL  # type: ignore[union-attr]
    assert mismatch_report.get("embedding_store").remediation is not None  # type: ignore[union-attr]

    # 5. Stale model_id in EmbeddingStore emits WARN when config points to a different model.
    stale_dir = tmp_path / "stale_model"
    stale_dir.mkdir()
    stale_cfg_path, _ = _write_workspace(stale_dir)
    stale_cfg = load_config(stale_cfg_path)
    async with DurableJobQueue(stale_cfg.db_path):
        pass
    async with EmbeddingStore(stale_cfg.db_path) as store:
        await store.upsert(
            PROFILE_BULLET_KIND,
            "b-1",
            [1.0, 0.0, 0.0, 0.0],
            model_id="ollama:old-model@4",
            content_hash="abc",
        )
    switched_report = await run_doctor(stale_cfg, playwright_factory=_make_fake_playwright_factory())
    assert switched_report.exit_code == 0
    assert switched_report.get("embedding_store").status is CheckStatus.WARN  # type: ignore[union-attr]

    # 6. Corrupt SQLite DB fails both queue and embedding checks cleanly.
    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    corrupt_cfg_path, _ = _write_workspace(corrupt_dir)
    corrupt_cfg = load_config(corrupt_cfg_path)
    corrupt_cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_cfg.db_path.write_text("not a sqlite database", encoding="utf-8")
    corrupt_report = await run_doctor(corrupt_cfg, playwright_factory=_make_fake_playwright_factory())
    assert corrupt_report.exit_code == 1
    assert corrupt_report.get("sqlite_queue").status is CheckStatus.FAIL  # type: ignore[union-attr]
    assert corrupt_report.get("embedding_store").status is CheckStatus.FAIL  # type: ignore[union-attr]

    # 7. Legacy DB missing audit_events.created_at warns before migration and passes after open().
    legacy_dir = tmp_path / "legacy_audit_schema"
    legacy_dir.mkdir()
    legacy_cfg_path, _ = _write_workspace(legacy_dir)
    legacy_cfg = load_config(legacy_cfg_path)
    legacy_cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(legacy_cfg.db_path)
    conn.executescript(
        """
        CREATE TABLE applications (
            application_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            job_id TEXT NOT NULL,
            title TEXT NOT NULL,
            company TEXT NOT NULL,
            apply_url TEXT NOT NULL,
            description TEXT NOT NULL,
            posted_at TEXT NOT NULL,
            location TEXT,
            work_mode TEXT,
            salary_min INTEGER,
            salary_max INTEGER,
            currency TEXT,
            canonical_key TEXT,
            status TEXT NOT NULL,
            claimed_by TEXT,
            match_assessment TEXT,
            tailored_package TEXT,
            approval_decision TEXT,
            submission_outcome TEXT,
            error TEXT,
            UNIQUE(source, job_id)
        );
        CREATE TABLE audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            stage TEXT,
            status TEXT NOT NULL,
            detail TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    pre_migration_report = await run_doctor(
        legacy_cfg, playwright_factory=_make_fake_playwright_factory()
    )
    assert pre_migration_report.exit_code == 0
    pre_check = pre_migration_report.get("sqlite_queue")
    assert pre_check is not None
    assert pre_check.status is CheckStatus.WARN
    assert "created_at" in pre_check.summary

    async with DurableJobQueue(legacy_cfg.db_path):
        pass
    post_migration_report = await run_doctor(
        legacy_cfg, playwright_factory=_make_fake_playwright_factory()
    )
    assert post_migration_report.exit_code == 0
    assert post_migration_report.get("sqlite_queue").status is CheckStatus.PASS  # type: ignore[union-attr]


async def test_doctor_verifies_chromium_launch_and_reports_remediation_on_failure(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    config_path, _ = _write_workspace(tmp_path)
    cfg = load_config(config_path)

    ok_report = await run_doctor(
        cfg,
        playwright_factory=_make_fake_playwright_factory(events=events),
    )
    assert ok_report.exit_code == 0
    chromium_ok = ok_report.get("chromium")
    assert chromium_ok is not None
    assert chromium_ok.status is CheckStatus.PASS
    assert chromium_ok.latency_ms is not None
    assert events == [
        "playwright.enter",
        "chromium.launch:headless=True",
        "browser.close",
        "playwright.exit",
    ]

    failing_report = await run_doctor(
        cfg,
        playwright_factory=_make_fake_playwright_factory(
            launch_error=ChromiumNotInstalledError("Playwright Chromium missing")
        ),
    )
    assert failing_report.exit_code == 1
    chromium_fail = failing_report.get("chromium")
    assert chromium_fail is not None
    assert chromium_fail.status is CheckStatus.FAIL
    assert chromium_fail.remediation is not None
    assert "playwright install chromium" in chromium_fail.remediation

    # Even when config is missing, doctor_from_config_path still checks Chromium.
    missing_cfg_report = await doctor_from_config_path(
        tmp_path / "does-not-exist.json",
        playwright_factory=_make_fake_playwright_factory(),
    )
    assert missing_cfg_report.exit_code == 1
    assert missing_cfg_report.get("config").status is CheckStatus.FAIL  # type: ignore[union-attr]
    assert missing_cfg_report.get("chromium").status is CheckStatus.PASS  # type: ignore[union-attr]


async def test_doctor_check_providers_probes_embedding_and_llm_json_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    config_path, _ = _write_workspace(tmp_path)
    raw_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    raw_cfg["providers"]["embedding"]["dimensions"] = 4
    config_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    cfg = load_config(config_path)

    async with DurableJobQueue(cfg.db_path):
        pass
    async with EmbeddingStore(cfg.db_path) as store:
        await store.upsert(
            PROFILE_BULLET_KIND,
            "b-1",
            [1.0, 0.0, 0.0, 0.0],
            model_id="ollama:nomic-embed-text@4",
            content_hash="abc",
        )

    seen_urls: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.5, 0.5, 0.5, 0.5]]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"ok": true}'}}]},
            )
        if request.url.path == "/v1/messages":
            return httpx.Response(
                200,
                json={
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "structured_output",
                            "input": {"ok": True},
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        ok_report = await run_doctor(
            cfg,
            check_providers=True,
            http_client=client,
            playwright_factory=_make_fake_playwright_factory(),
        )

    assert ok_report.exit_code == 0
    assert seen_urls == [
        "http://localhost:11434/api/embed",
        "https://api.openai.com/v1/chat/completions",
        "https://api.anthropic.com/v1/messages",
    ]
    emb_probe = ok_report.get("provider:embedding")
    match_probe = ok_report.get("provider:matching")
    tailor_probe = ok_report.get("provider:tailoring")
    assert emb_probe is not None and emb_probe.status is CheckStatus.PASS
    assert emb_probe.latency_ms is not None
    assert "4" in emb_probe.summary
    assert match_probe is not None and match_probe.status is CheckStatus.PASS
    assert match_probe.latency_ms is not None
    assert "json" in match_probe.summary.lower()
    assert tailor_probe is not None and tailor_probe.status is CheckStatus.PASS
    assert tailor_probe.latency_ms is not None

    # Dimension mismatch between probe output (3 dims) and configured/stored (4 dims) fails.
    def bad_dim_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.5, 0.5, 0.5]]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "not json"}}]},
            )
        return httpx.Response(500, text="Server error")

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_dim_handler)) as bad_client:
        bad_report = await run_doctor(
            cfg,
            check_providers=True,
            http_client=bad_client,
            playwright_factory=_make_fake_playwright_factory(),
        )

    assert bad_report.exit_code == 1
    bad_emb = bad_report.get("provider:embedding")
    bad_match = bad_report.get("provider:matching")
    bad_tailor = bad_report.get("provider:tailoring")
    assert bad_emb is not None and bad_emb.status is CheckStatus.FAIL
    assert bad_emb.remediation is not None
    assert bad_match is not None and bad_match.status is CheckStatus.FAIL
    assert bad_match.remediation is not None
    assert bad_tailor is not None and bad_tailor.status is CheckStatus.FAIL
    assert bad_tailor.remediation is not None
    assert "ANTHROPIC_API_KEY" in bad_tailor.summary or "ANTHROPIC_API_KEY" in bad_tailor.remediation


async def test_doctor_check_sources_performs_readonly_get_probes_without_queue_mutation(
    tmp_path: Path,
) -> None:
    config_path, _ = _write_workspace(tmp_path)
    raw_cfg = json.loads(config_path.read_text(encoding="utf-8"))
    raw_cfg["sources"].append(
        {
            "type": "greenhouse",
            "board_token": "disabled-co",
            "name": "Disabled Board",
            "enabled": False,
        }
    )
    config_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    cfg = load_config(config_path)

    async with DurableJobQueue(cfg.db_path) as queue:
        await queue.enqueue_listing(
            JobListing(
                job_id="existing-1",
                title="Existing Role",
                company="Existing Co",
                apply_url="https://boards.greenhouse.io/existing/jobs/1",
                description="Already queued",
                posted_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
                source="greenhouse",
            )
        )

    methods_and_hosts: list[tuple[str, str]] = []

    def source_handler(request: httpx.Request) -> httpx.Response:
        methods_and_hosts.append((request.method, request.url.host))
        if request.url.host == "boards-api.greenhouse.io":
            assert "disabled-co" not in request.url.path
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Backend Engineer",
                            "absolute_url": "https://boards.greenhouse.io/example/jobs/101",
                            "updated_at": "2026-12-12T10:00:00Z",
                            "location": {"name": "Remote"},
                            "content": "<p>Python</p>",
                        },
                        {
                            "id": 102,
                            "title": "Systems Engineer",
                            "absolute_url": "https://boards.greenhouse.io/example/jobs/102",
                            "updated_at": "2026-12-12T10:00:00Z",
                            "location": {"name": "Remote"},
                            "content": "<p>SQLite</p>",
                        },
                    ]
                },
            )
        if request.url.host == "api.lever.co":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "lv-1",
                        "text": "Staff Engineer",
                        "applyUrl": "https://jobs.lever.co/example/lv-1/apply",
                        "createdAt": 1796860800000,
                    }
                ],
            )
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(200, json={"jobs": []})
        if request.url.host == "jobs.example.com":
            return httpx.Response(
                200,
                text="""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Example RSS</title>
    <item>
      <title>Platform Engineer</title>
      <link>https://jobs.example.com/roles/1</link>
      <pubDate>Fri, 12 Dec 2026 10:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>""",
            )
        raise AssertionError(f"Unexpected host: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(source_handler)) as client:
        ok_report = await run_doctor(
            cfg,
            check_sources=True,
            http_client=client,
            playwright_factory=_make_fake_playwright_factory(),
        )

    assert ok_report.exit_code == 0
    assert all(method == "GET" for method, _ in methods_and_hosts)
    assert len(methods_and_hosts) == 4
    gh_check = ok_report.get("source:Example Greenhouse")
    lv_check = ok_report.get("source:Example Lever")
    ab_check = ok_report.get("source:Example Ashby")
    rss_check = ok_report.get("source:Example RSS")
    assert gh_check is not None and gh_check.status is CheckStatus.PASS
    assert "200" in gh_check.summary and "2 postings" in gh_check.summary
    assert lv_check is not None and lv_check.status is CheckStatus.PASS
    assert "200" in lv_check.summary and "1 posting" in lv_check.summary
    assert ab_check is not None and ab_check.status is CheckStatus.PASS
    assert "200" in ab_check.summary and "0 postings" in ab_check.summary
    assert rss_check is not None and rss_check.status is CheckStatus.PASS
    assert "200" in rss_check.summary and "1 posting" in rss_check.summary
    assert ok_report.get("source:Disabled Board") is None

    # Verify DurableJobQueue was not mutated by --check-sources.
    conn = sqlite3.connect(cfg.db_path)
    app_count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    conn.close()
    assert app_count == 1

    # Verify per-source 404/invalid payload isolation produces FAIL with HTTP status and remediation.
    def failing_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(404, json={"error": "not found"})
        if request.url.host == "api.lever.co":
            return httpx.Response(200, json={"unexpected": "object"})
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(503, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as bad_client:
        err_report = await run_doctor(
            cfg,
            check_sources=True,
            http_client=bad_client,
            playwright_factory=_make_fake_playwright_factory(),
        )

    assert err_report.exit_code == 1
    bad_gh = err_report.get("source:Example Greenhouse")
    bad_lv = err_report.get("source:Example Lever")
    good_ab = err_report.get("source:Example Ashby")
    assert bad_gh is not None and bad_gh.status is CheckStatus.FAIL
    assert "404" in bad_gh.summary
    assert bad_gh.remediation is not None
    assert bad_lv is not None and bad_lv.status is CheckStatus.FAIL
    assert good_ab is not None and good_ab.status is CheckStatus.PASS

    # Zero enabled sources emits WARN without failing.
    no_src_dir = tmp_path / "no_sources"
    no_src_dir.mkdir()
    no_src_cfg_path, _ = _write_workspace(no_src_dir)
    raw_no_src = json.loads(no_src_cfg_path.read_text(encoding="utf-8"))
    raw_no_src["sources"] = []
    no_src_cfg_path.write_text(json.dumps(raw_no_src), encoding="utf-8")
    no_src_report = await run_doctor(
        load_config(no_src_cfg_path),
        check_sources=True,
        playwright_factory=_make_fake_playwright_factory(),
    )
    assert no_src_report.exit_code == 0
    assert no_src_report.get("sources") is not None
    assert no_src_report.get("sources").status is CheckStatus.WARN  # type: ignore[union-attr]


async def test_run_doctor_check_sources_handles_jobspy_present_and_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path, _ = _write_workspace(tmp_path)
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["sources"] = [{"type": "jobspy", "search_term": "Python Engineer"}]
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(config_path)

    monkeypatch.setitem(
        sys.modules,
        "jobspy",
        SimpleNamespace(
            scrape_jobs=lambda **kwargs: [
                {
                    "id": "j-1",
                    "site": "indeed",
                    "title": "Python Engineer",
                    "company": "Acme",
                    "job_url": "https://www.indeed.com/viewjob?jk=j-1",
                }
            ]
        ),
    )
    ok_report = await run_doctor(
        cfg,
        check_sources=True,
        playwright_factory=_make_fake_playwright_factory(),
    )
    assert ok_report.exit_code == 0
    jobspy_check = ok_report.get("source:jobspy:indeed,linkedin")
    assert jobspy_check is not None
    assert jobspy_check.status is CheckStatus.PASS
    assert "1 posting" in jobspy_check.summary

    import builtins

    real_import = builtins.__import__

    def _missing_jobspy_import(name: str, *args: Any, **kwargs: Any):
        if name == "jobspy" or name.startswith("jobspy."):
            raise ModuleNotFoundError("No module named 'jobspy'", name="jobspy")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "jobspy", raising=False)
    monkeypatch.setattr(builtins, "__import__", _missing_jobspy_import)
    fail_report = await run_doctor(
        cfg,
        check_sources=True,
        playwright_factory=_make_fake_playwright_factory(),
    )
    assert fail_report.exit_code == 1
    fail_check = fail_report.get("source:jobspy:indeed,linkedin")
    assert fail_check is not None
    assert fail_check.status is CheckStatus.FAIL
    assert fail_check.remediation is not None and "[jobspy]" in fail_check.remediation


def test_jobbot_doctor_cli_honors_flags_and_exits_nonzero_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    import jobbot
    from jobbot.cli import app

    assert hasattr(jobbot, "doctor_from_config_path")
    assert hasattr(jobbot, "run_doctor")
    assert hasattr(jobbot, "format_doctor_report")
    assert hasattr(jobbot, "probe_source")

    config_path, _ = _write_workspace(tmp_path)
    sandbox_dir = tmp_path / "sandbox"

    monkeypatch.setattr(
        "jobbot.browser._default_playwright_factory",
        _make_fake_playwright_factory(),
    )

    runner = CliRunner()
    ok_result = runner.invoke(
        app,
        [
            "--config",
            str(config_path),
            "--sandbox-dir",
            str(sandbox_dir),
            "doctor",
        ],
    )
    assert ok_result.exit_code == 0, ok_result.output
    assert "[PASS] config:" in ok_result.output
    assert "[PASS] master_profile:" in ok_result.output
    assert "[PASS] chromium:" in ok_result.output
    assert "[WARN] sqlite_queue:" in ok_result.output

    # Verify --check-providers and --check-sources flags are accepted and wired through CLI.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    def cli_http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3, 0.4]]})
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})
        if request.url.path == "/v1/messages":
            return httpx.Response(
                200,
                json={"content": [{"type": "tool_use", "name": "structured_output", "input": {"ok": True}}]},
            )
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, json={"jobs": []})
        if request.url.host == "api.lever.co":
            return httpx.Response(200, json=[])
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(200, json={"jobs": []})
        if request.url.host == "jobs.example.com":
            return httpx.Response(200, text='<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>')
        raise AssertionError(f"Unexpected request: {request.url}")

    real_async_client = httpx.AsyncClient

    def _patched_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.setdefault("transport", httpx.MockTransport(cli_http_handler))
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("jobbot.doctor.httpx.AsyncClient", _patched_async_client)

    live_result = runner.invoke(
        app,
        [
            "--config",
            str(config_path),
            "--sandbox-dir",
            str(sandbox_dir),
            "doctor",
            "--check-providers",
            "--check-sources",
        ],
    )
    assert live_result.exit_code == 0, live_result.output
    assert "[PASS] provider:embedding:" in live_result.output
    assert "[PASS] provider:matching:" in live_result.output
    assert "[PASS] provider:tailoring:" in live_result.output
    assert "[PASS] source:Example Greenhouse:" in live_result.output

    # Missing config fails and exits non-zero.
    fail_result = runner.invoke(
        app,
        ["--config", str(tmp_path / "missing.json"), "doctor"],
    )
    assert fail_result.exit_code == 1
    assert "[FAIL] config:" in fail_result.output


@pytest.mark.integration
def test_jobbot_doctor_cli_verifies_real_chromium_launch(tmp_path: Path) -> None:
    from typer.testing import CliRunner
    from jobbot.cli import app

    config_path, _ = _write_workspace(tmp_path)
    result = CliRunner().invoke(app, ["--config", str(config_path), "doctor"])
    assert result.exit_code == 0, result.output
    assert "[PASS] chromium:" in result.output


async def test_doctor_inspects_uncheckpointed_wal_database_in_readonly_directory(
    tmp_path: Path,
) -> None:
    import os
    import subprocess
    import sys

    wal_dir = tmp_path / "wal_readonly"
    wal_dir.mkdir()
    config_path, _ = _write_workspace(wal_dir)
    cfg = load_config(config_path)

    async with DurableJobQueue(cfg.db_path):
        pass

    # Spawn a subprocess that writes to the WAL DB and exits immediately without checkpointing.
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import asyncio, os\n"
                "from datetime import datetime, timezone\n"
                "from jobbot.models import JobListing\n"
                "from jobbot.queue import DurableJobQueue\n"
                "async def main():\n"
                f"    q = DurableJobQueue({str(cfg.db_path)!r})\n"
                "    await q.open()\n"
                "    await q.enqueue_listing(JobListing("
                "job_id='wal-1', title='Engineer', company='Acme', "
                "apply_url='https://boards.greenhouse.io/acme/jobs/1', "
                "description='Python', posted_at=datetime(2026,12,15,tzinfo=timezone.utc), "
                "source='greenhouse'))\n"
                "    os._exit(0)\n"
                "asyncio.run(main())"
            ),
        ],
        check=True,
    )

    shm_path = Path(f"{cfg.db_path}-shm")
    if shm_path.exists():
        shm_path.unlink()
    wal_path = Path(f"{cfg.db_path}-wal")
    assert wal_path.exists() and wal_path.stat().st_size > 0

    db_parent = cfg.db_path.parent
    os.chmod(db_parent, 0o555)
    try:
        report = await run_doctor(cfg, playwright_factory=_make_fake_playwright_factory())
    finally:
        os.chmod(db_parent, 0o755)

    queue_check = report.get("sqlite_queue")
    assert queue_check is not None
    assert queue_check.status is CheckStatus.PASS
    assert "1 applications" in queue_check.summary

