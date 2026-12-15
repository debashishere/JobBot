"""Tests for central crash/issue logging and async/error-handling invariants."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import shutil
import sqlite3
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from jobbot import (
    ApplicationStatus,
    DurableJobQueue,
    EmbeddingStore,
    JobListing,
    PipelineRuntime,
    Stage,
    SubmissionMode,
    configure_logging,
    install_asyncio_exception_handler,
    load_config,
    open_headless_chromium,
    open_persistent_browser_context,
    record_crash,
    record_issue,
    redact_secrets,
    resolve_logs_dir,
    shutdown_logging,
)
from jobbot.cli import app
from jobbot.discovery import DiscoveryRunner
from jobbot.evaluation import evaluate_from_config
from jobbot.pipeline import LazyPdfSessionProvider, execute_pipeline_run, run_pipeline_from_config
from jobbot.profile import load_master_profile
from jobbot.submission import ATSSubmitterRegistry, submit_applications


REPO_ROOT = Path(__file__).resolve().parent.parent
cli_runner = CliRunner()


@pytest.fixture(autouse=True)
def _cleanup_central_logging() -> Any:
    yield
    shutdown_logging()


def _read_issues(issues_file: Path) -> list[dict[str, Any]]:
    if not issues_file.is_file():
        return []
    return [
        json.loads(line)
        for line in issues_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_resolve_logs_dir_respects_sandbox_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", cfg_path)
    cfg = load_config(cfg_path)

    assert resolve_logs_dir(cfg) == (tmp_path / ".jobbot" / "logs").resolve()

    sandbox_dir_cfg = cfg.with_overrides(sandbox_dir=tmp_path / "sb")
    assert resolve_logs_dir(sandbox_dir_cfg) == (tmp_path / "sb" / "logs").resolve()

    sandbox_db_cfg = cfg.with_overrides(sandbox_db=tmp_path / "eval.sqlite3")
    assert resolve_logs_dir(sandbox_db_cfg) == (tmp_path / "eval-logs").resolve()

    env_logs = tmp_path / "env-logs"
    monkeypatch.setenv("JOBBOT_LOG_DIR", str(env_logs))
    assert resolve_logs_dir(cfg) == env_logs.resolve()


def test_central_logging_writes_rotating_logs_and_redacts_secrets(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    state = configure_logging(logs_dir, command="run", install_hooks=False)
    # Reconfiguring should replace managed handlers rather than duplicating entries.
    state = configure_logging(logs_dir, command="run", install_hooks=False)

    raw_secret = "Bearer sk-proj-supersecret1234567890"
    assert "[REDACTED" in redact_secrets(raw_secret)

    logger = logging.getLogger("jobbot.test")
    logger.info("Starting run with auth=%s", raw_secret)
    record_issue(
        "Provider failed with x-api-key: secret_abc_123456",
        command="run",
        application_id="app-1",
        stage="matching",
    )
    try:
        raise RuntimeError("Boom with Authorization: Bearer topsecret_token_999")
    except RuntimeError as exc:
        record_crash("Fatal stage failure", command="run", application_id="app-1", exc=exc)

    log_text = state.log_file.read_text(encoding="utf-8")
    assert "Starting run with auth=" in log_text
    assert "supersecret1234567890" not in log_text
    assert "secret_abc_123456" not in log_text
    assert "topsecret_token_999" not in log_text

    issues = _read_issues(state.issues_file)
    assert len(issues) == 2
    assert issues[0]["kind"] == "issue"
    assert issues[0]["application_id"] == "app-1"
    assert issues[0]["stage"] == "matching"
    assert "secret_abc_123456" not in issues[0]["message"]

    assert issues[1]["kind"] == "crash"
    assert issues[1]["exception_type"] == "RuntimeError"
    assert "RuntimeError" in (issues[1]["traceback"] or "")
    assert "topsecret_token_999" not in (issues[1]["traceback"] or "")


async def test_asyncio_exception_handler_logs_background_task_crash(tmp_path: Path) -> None:
    state = configure_logging(tmp_path / "logs", command="ui", install_hooks=False)
    loop = asyncio.get_running_loop()
    install_asyncio_exception_handler(loop)

    async def _boom() -> None:
        raise ValueError("unobserved background failure")

    task = asyncio.create_task(_boom())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert task.done()
    del task
    import gc

    gc.collect()
    await asyncio.sleep(0)

    issues = _read_issues(state.issues_file)
    assert any(
        item["kind"] == "crash"
        and item["logger"] == "jobbot.crash.asyncio"
        and "unobserved background failure" in item["message"]
        for item in issues
    )


def test_cli_logs_config_issues_and_unhandled_crashes_to_sandbox_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_cfg = tmp_path / "missing.config.json"
    sandbox_dir = tmp_path / "sandbox"

    res_missing = cli_runner.invoke(
        app,
        ["--config", str(missing_cfg), "--sandbox-dir", str(sandbox_dir), "status"],
    )
    assert res_missing.exit_code == 2
    issues = _read_issues(sandbox_dir / "logs" / "issues.jsonl")
    assert any(
        item["kind"] == "issue"
        and item["command"] == "status"
        and item["exception_type"] == "ConfigValidationError"
        for item in issues
    )

    cfg_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", cfg_path)

    async def _explode(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("unexpected sqlite explosion")

    monkeypatch.setattr("jobbot.cli.status_from_config", _explode)
    res_crash = cli_runner.invoke(
        app,
        ["--config", str(cfg_path), "--sandbox-dir", str(sandbox_dir), "status"],
    )
    assert res_crash.exit_code == 1
    assert "Unexpected error in `status`" in res_crash.output

    issues_after = _read_issues(sandbox_dir / "logs" / "issues.jsonl")
    assert any(
        item["kind"] == "crash"
        and item["command"] == "status"
        and item["exception_type"] == "RuntimeError"
        and "unexpected sqlite explosion" in item["message"]
        for item in issues_after
    )


async def test_sqlite_stores_close_connection_when_open_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_conns: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    class _TrackedConnection:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def close(self) -> None:
            closed_conns.append(self._inner)
            self._inner.close()

    monkeypatch.setattr(
        "jobbot.queue.sqlite3.connect",
        lambda *a, **kw: _TrackedConnection(real_connect(*a, **kw)),
    )
    monkeypatch.setattr(
        "jobbot.queue._ensure_schema",
        lambda _conn: (_ for _ in ()).throw(RuntimeError("schema init failed")),
    )

    queue = DurableJobQueue(tmp_path / "queue.sqlite3")
    with pytest.raises(RuntimeError, match="schema init failed"):
        await queue.open()
    assert len(closed_conns) == 1

    monkeypatch.setattr(
        "jobbot.embeddings.sqlite3.connect",
        lambda *a, **kw: _TrackedConnection(real_connect(*a, **kw)),
    )
    monkeypatch.setattr(
        "jobbot.embeddings._ensure_schema",
        lambda _conn: (_ for _ in ()).throw(RuntimeError("emb schema failed")),
    )

    store = EmbeddingStore(tmp_path / "emb.sqlite3")
    with pytest.raises(RuntimeError, match="emb schema failed"):
        await store.open()
    assert len(closed_conns) == 2


async def test_browser_teardown_preserves_primary_exception_when_close_fails(
    tmp_path: Path,
) -> None:
    state = configure_logging(tmp_path / "logs", install_hooks=False)

    class _BrokenPage:
        async def set_content(self, _html: str, *, wait_until: str = "load") -> None:
            return None

        async def emulate_media(self, *, media: str | None = None) -> None:
            return None

        async def evaluate(self, _expr: str) -> float:
            return 100.0

        async def pdf(self, **_kwargs: Any) -> bytes:
            return b"%PDF-1.4\n%%EOF\n"

        async def close(self) -> None:
            raise RuntimeError("page.close crashed")

    class _BrokenBrowser:
        async def new_page(self) -> _BrokenPage:
            return _BrokenPage()

        async def close(self) -> None:
            raise RuntimeError("browser.close crashed")

    class _BrokenContext:
        pages: list[Any] = []

        async def new_page(self) -> _BrokenPage:
            return _BrokenPage()

        async def close(self) -> None:
            raise RuntimeError("context.close crashed")

    class _Chromium:
        executable_path = "/usr/bin/chromium"

        async def launch(self, **_kwargs: Any) -> _BrokenBrowser:
            return _BrokenBrowser()

        async def launch_persistent_context(
            self, _dir: str, **_kwargs: Any
        ) -> _BrokenContext:
            return _BrokenContext()

    class _Playwright:
        chromium = _Chromium()

    exited: list[bool] = []

    @asynccontextmanager
    async def _factory():
        try:
            yield _Playwright()
        finally:
            exited.append(True)

    with pytest.raises(ValueError, match="primary render error"):
        async with open_headless_chromium(playwright_factory=_factory) as session:
            async with session.pdf_page_session():
                raise ValueError("primary render error")

    assert exited == [True]

    with pytest.raises(ValueError, match="primary submit error"):
        async with open_persistent_browser_context(
            tmp_path / "bp",
            playwright_factory=_factory,
        ):
            raise ValueError("primary submit error")

    assert exited == [True, True]
    issues = _read_issues(state.issues_file)
    assert any("Failed to close Playwright PDF page" in item["message"] for item in issues)
    assert any("Failed to close headless Chromium browser" in item["message"] for item in issues)
    assert any("Failed to close persistent Chromium context" in item["message"] for item in issues)


async def test_runtime_logs_handler_and_fallback_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = configure_logging(tmp_path / "logs", install_hooks=False)

    async with DurableJobQueue(tmp_path / "q.sqlite3") as queue:
        res = await queue.enqueue_listing(
            JobListing(
                job_id="j1",
                title="Backend Engineer",
                company="Acme",
                apply_url="https://example.com/1",
                description="Python",
                posted_at=datetime.now(timezone.utc),
                source="rss",
            )
        )

        async def _fail_handler(_app: Any) -> Any:
            raise RuntimeError("matching blew up")

        runtime = PipelineRuntime(queue, {Stage.MATCHING: _fail_handler})
        await runtime.run_until_idle()

        app = await queue.get_application(res.application.application_id)
        assert app.status == ApplicationStatus.FAILED
        assert "matching blew up" in (app.error or "")

    issues = _read_issues(state.issues_file)
    assert any(
        item["kind"] == "crash"
        and item["stage"] == "matching"
        and item["application_id"] == res.application.application_id
        and "matching blew up" in item["message"]
        for item in issues
    )

    # Also test complete_stage + fallback fail_stage failure logging (no silent pass)
    async with DurableJobQueue(tmp_path / "q2.sqlite3") as queue2:
        await queue2.enqueue_listing(
            JobListing(
                job_id="j2",
                title="Staff Engineer",
                company="Acme",
                apply_url="https://example.com/2",
                description="Python",
                posted_at=datetime.now(timezone.utc),
                source="rss",
            )
        )

        async def _ok_handler(_app: Any) -> Any:
            from jobbot.runtime import StageResult

            return StageResult(next_status=ApplicationStatus.SKIPPED)

        async def _boom_complete(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("complete_stage db error")

        async def _boom_fail(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("fallback fail_stage db error")

        monkeypatch.setattr(queue2, "complete_stage", _boom_complete)
        monkeypatch.setattr(queue2, "fail_stage", _boom_fail)

        runtime2 = PipelineRuntime(queue2, {Stage.MATCHING: _ok_handler})
        with pytest.raises(RuntimeError, match="complete_stage db error"):
            await runtime2.run_until_idle()

    issues2 = _read_issues(state.issues_file)
    assert any("Fallback fail_stage also failed" in item["message"] for item in issues2)


async def test_submission_continues_when_page_close_fails_and_uses_to_thread_for_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = configure_logging(tmp_path / "logs", install_hooks=False)
    profile = load_master_profile(REPO_ROOT / "master_profile.example.json")

    resume_pdf = tmp_path / "resume.pdf"
    cover_pdf = tmp_path / "cover.pdf"
    cover_txt = tmp_path / "cover.txt"
    pkg_json = tmp_path / "pkg.json"
    for p in (resume_pdf, cover_pdf):
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")
    cover_txt.write_text("Hello", encoding="utf-8")
    pkg_json.write_text("{}", encoding="utf-8")

    from jobbot.models import ApprovalDecision, ProvenanceReport, TailoredPackage

    pkg = TailoredPackage(
        resume_pdf_path=resume_pdf,
        cover_letter_pdf_path=cover_pdf,
        cover_letter_txt_path=cover_txt,
        package_json_path=pkg_json,
        provenance_report=ProvenanceReport(passed=True),
        kept_bullet_ids=("b1",),
        trimmed_bullet_ids=(),
    )

    async with DurableJobQueue(tmp_path / "sub.sqlite3") as queue:
        app1 = (
            await queue.enqueue_listing(
                JobListing(
                    job_id="s1",
                    title="Role 1",
                    company="Acme",
                    apply_url="https://boards.greenhouse.io/acme/jobs/1",
                    description="desc",
                    posted_at=datetime.now(timezone.utc),
                    source="greenhouse",
                )
            )
        ).application
        app2 = (
            await queue.enqueue_listing(
                JobListing(
                    job_id="s2",
                    title="Role 2",
                    company="Beta",
                    apply_url="https://unknown.example.com/jobs/2",
                    description="desc",
                    posted_at=datetime.now(timezone.utc),
                    source="rss",
                )
            )
        ).application

        for app_rec in (app1, app2):
            await queue.claim_next(Stage.MATCHING, "w")
            await queue.complete_stage(app_rec.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING)
            await queue.claim_next(Stage.TAILORING, "w")
            await queue.complete_stage(
                app_rec.application_id,
                Stage.TAILORING,
                ApplicationStatus.AWAITING_APPROVAL,
                payload=pkg,
            )
            await queue.record_approval(app_rec.application_id, ApprovalDecision.APPROVE)

        class _ExplodingPage:
            url = "https://boards.greenhouse.io/acme/jobs/1"

            async def close(self) -> None:
                raise RuntimeError("Target page closed unexpectedly")

        class _FakeContext:
            async def new_page(self) -> _ExplodingPage:
                return _ExplodingPage()

        @asynccontextmanager
        async def _fake_ctx_provider(*_a: Any, **_kw: Any):
            yield _FakeContext()

        class _FailingSubmitter:
            adapter_name = "greenhouse"

            def matches_url(self, apply_url: str) -> bool:
                return "greenhouse.io" in apply_url

            async def submit(self, _request: Any) -> Any:
                raise RuntimeError("page crashed mid-fill")

        summary = await submit_applications(
            queue,
            profile=profile,
            artifacts_dir=tmp_path / "artifacts",
            browser_profile_dir=tmp_path / "bp",
            registry=ATSSubmitterRegistry((_FailingSubmitter(),)),
            mode=SubmissionMode.LIVE,
            browser_context_provider=_fake_ctx_provider,
        )

        # Both items were processed despite page.close() failing on app1!
        assert summary.claimed == 2
        assert summary.failed == 2
        assert summary.unsupported_ats == 1

    issues = _read_issues(state.issues_file)
    assert any("page crashed mid-fill" in item["message"] for item in issues)
    assert any("Failed to close submission page" in item["message"] for item in issues)
    assert any("unsupported_ats" in item["message"] for item in issues)

    # Verify default input prompt is dispatched via asyncio.to_thread
    to_thread_calls: list[Any] = []
    real_to_thread = asyncio.to_thread

    async def _spy_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(fn)
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr("jobbot.submission.asyncio.to_thread", _spy_to_thread)
    monkeypatch.setattr("builtins.input", lambda _msg: "k")

    async with DurableJobQueue(tmp_path / "handoff.sqlite3") as queue3:
        app3 = (
            await queue3.enqueue_listing(
                JobListing(
                    job_id="s3",
                    title="Role 3",
                    company="Gamma",
                    apply_url="https://boards.greenhouse.io/gamma/jobs/3",
                    description="desc",
                    posted_at=datetime.now(timezone.utc),
                    source="greenhouse",
                )
            )
        ).application
        await queue3.claim_next(Stage.MATCHING, "w")
        await queue3.complete_stage(app3.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING)
        await queue3.claim_next(Stage.TAILORING, "w")
        await queue3.complete_stage(
            app3.application_id,
            Stage.TAILORING,
            ApplicationStatus.AWAITING_APPROVAL,
            payload=pkg,
        )
        await queue3.record_approval(app3.application_id, ApprovalDecision.APPROVE)

        class _OkPage:
            url = "https://boards.greenhouse.io/gamma/jobs/3"

            async def close(self) -> None:
                return None

        class _OkContext:
            async def new_page(self) -> _OkPage:
                return _OkPage()

        @asynccontextmanager
        async def _ok_ctx_provider(*_a: Any, **_kw: Any):
            yield _OkContext()

        from jobbot.submission import ATSSubmissionResult, ATSSubmissionStatus

        class _HandoffSubmitter:
            adapter_name = "greenhouse"

            def matches_url(self, apply_url: str) -> bool:
                return True

            async def submit(self, _request: Any) -> ATSSubmissionResult:
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                    final_url="https://boards.greenhouse.io/gamma/jobs/3",
                    handoff_reason="captcha",
                )

        summary3 = await submit_applications(
            queue3,
            profile=profile,
            artifacts_dir=tmp_path / "artifacts3",
            browser_profile_dir=tmp_path / "bp3",
            registry=ATSSubmitterRegistry((_HandoffSubmitter(),)),
            output=lambda _msg: None,
            browser_context_provider=_ok_ctx_provider,
        )
        assert summary3.skipped == 1
        assert len(to_thread_calls) == 1


async def test_discovery_runner_logs_failing_source_to_central_issues(tmp_path: Path) -> None:
    state = configure_logging(tmp_path / "logs", install_hooks=False)

    class _FailingSource:
        source_name = "broken-feed"
        source_type = "rss"

        async def fetch_listings(self) -> list[JobListing]:
            raise httpx.ConnectError("DNS lookup failed")

    async with DurableJobQueue(tmp_path / "disc.sqlite3") as queue:
        report = await DiscoveryRunner(queue, [_FailingSource()]).run()

    assert report.total_errors == 1
    issues = _read_issues(state.issues_file)
    assert any(
        item["kind"] == "crash"
        and item["source"] == "broken-feed"
        and item["stage"] == "discovery"
        and "DNS lookup failed" in item["message"]
        for item in issues
    )


async def test_pipeline_and_eval_clients_enable_follow_redirects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_clients: list[dict[str, Any]] = []
    real_async_client = httpx.AsyncClient

    class _SpyAsyncClient(real_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            created_clients.append(dict(kwargs))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("jobbot.pipeline.httpx.AsyncClient", _SpyAsyncClient)
    monkeypatch.setattr("jobbot.evaluation.httpx.AsyncClient", _SpyAsyncClient)

    cfg_path = tmp_path / "jobbot.config.json"
    raw = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    raw["profile_path"] = str((REPO_ROOT / "master_profile.example.json").resolve())
    cfg_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(cfg_path, sandbox_dir=tmp_path / "sb")

    class _DummyEmbedder:
        model_id = "dummy:1"

        async def embed_text(self, _text: str) -> tuple[float, ...]:
            return (1.0, 0.0)

        async def embed_batch(self, texts: list[str]) -> list[tuple[float, ...]]:
            return [(1.0, 0.0) for _ in texts]

    class _DummyLLM:
        model_id = "dummy:llm"

        async def generate_json(self, *_a: Any, **_kw: Any) -> Any:
            raise AssertionError("not called")

    await run_pipeline_from_config(
        cfg,
        skip_discover=True,
        embedding_provider=_DummyEmbedder(),
        matching_llm_client=_DummyLLM(),
        tailoring_llm_client=_DummyLLM(),
    )
    await evaluate_from_config(
        cfg,
        skip_discover=True,
        embedding_provider=_DummyEmbedder(),
        matching_llm_client=_DummyLLM(),
        tailoring_llm_client=_DummyLLM(),
    )

    assert len(created_clients) == 2
    assert all(kwargs.get("follow_redirects") is True for kwargs in created_clients)
