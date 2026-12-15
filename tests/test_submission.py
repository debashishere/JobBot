"""Tests for Stage.SUBMISSION runtime, ATSSubmitter protocol, and safety modes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import asyncio
import json
import shutil
from typing import Any

from typer.testing import CliRunner

from jobbot.cli import app
from jobbot.models import (
    ApplicationStatus,
    ApprovalDecision,
    AuditEvent,
    JobListing,
    ProvenanceReport,
    Stage,
    SubmissionMode,
    SubmissionOutcome,
    TailoredPackage,
)
from jobbot.profile import MasterProfile, load_master_profile
from jobbot.queue import DurableJobQueue
from jobbot.submission import (
    ATSSubmissionResult,
    ATSSubmissionStatus,
    ATSSubmitter,
    ATSSubmitterRegistry,
    HandoffDecision,
    HumanHandoffController,
    SubmissionRequest,
    SubmissionRunSummary,
    submit_applications,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_example_profile() -> MasterProfile:
    return load_master_profile(REPO_ROOT / "master_profile.example.json")


async def _enqueue_pending_submission(
    queue: DurableJobQueue,
    artifacts_dir: Path,
    *,
    job_id: str = "job-1",
    source: str = "rss",
    apply_url: str = "https://careers.unknown-portal.example/jobs/123",
    create_artifacts: bool = True,
) -> str:
    listing = JobListing(
        job_id=job_id,
        title="Staff Python Engineer",
        company="Acme Corp",
        apply_url=apply_url,
        description="Build reliable local asyncio services.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source=source,
    )
    app = (await queue.enqueue_listing(listing)).application
    await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
    await queue.complete_stage(
        app.application_id,
        stage=Stage.MATCHING,
        next_status=ApplicationStatus.PENDING_TAILORING,
    )
    await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")

    app_dir = artifacts_dir / app.application_id
    app_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = app_dir / "resume.pdf"
    cover_pdf = app_dir / "cover_letter.pdf"
    cover_txt = app_dir / "cover_letter.txt"
    package_json = app_dir / "package.json"
    if create_artifacts:
        resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        cover_txt.write_text("Dear Hiring Team,", encoding="utf-8")
        package_json.write_text("{}", encoding="utf-8")

    package = TailoredPackage(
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
        payload=package,
    )
    await queue.record_approval(app.application_id, ApprovalDecision.APPROVE)
    return app.application_id


async def test_unsupported_ats_url_fails_cleanly_with_apply_url_and_skips_browser(tmp_path: Path) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    unsupported_url = "https://careers.unknown-portal.example/apply/987"
    browser_launched = False

    @asynccontextmanager
    async def _browser_should_not_launch(*args: Any, **kwargs: Any):
        nonlocal browser_launched
        browser_launched = True
        yield None  # pragma: no cover

    class _GreenhouseOnlyStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: Any) -> Any:
            raise AssertionError("Should not be called for unsupported URL")

    registry = ATSSubmitterRegistry()
    stub = _GreenhouseOnlyStub()
    assert isinstance(stub, ATSSubmitter)
    registry.register(stub)

    assert registry.resolve("https://boards.greenhouse.io/acme/jobs/1") is stub
    assert registry.resolve(unsupported_url) is None

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            apply_url=unsupported_url,
        )
        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=registry,
            browser_context_provider=_browser_should_not_launch,
        )
        failed = await queue.get_application(app_id)

    assert browser_launched is False
    assert summary == SubmissionRunSummary(
        claimed=1,
        submitted=0,
        pre_submit_paused=0,
        skipped=0,
        failed=1,
        unsupported_ats=1,
    )
    assert failed.status == ApplicationStatus.FAILED
    assert failed.claimed_by is None
    assert failed.error is not None
    assert "unsupported_ats" in failed.error
    assert unsupported_url in failed.error
    assert failed.audit_history[-1] == AuditEvent(
        stage=Stage.SUBMISSION,
        status=ApplicationStatus.FAILED,
        detail=failed.error,
    )


class _FakeSubmissionPage:
    def __init__(self, events: list[str], initial_url: str = "about:blank") -> None:
        self._events = events
        self.url = initial_url
        self.screenshots: list[Path] = []

    async def screenshot(self, *, path: str | Path, full_page: bool = False) -> bytes:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = f"PNG:{self.url}:full_page={full_page}".encode("utf-8")
        target.write_bytes(payload)
        self.screenshots.append(target)
        self._events.append(f"page.screenshot:{target.name}")
        return payload

    async def close(self) -> None:
        self._events.append("page.close")


class _FakeSubmissionContext:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.pages: list[_FakeSubmissionPage] = []

    async def new_page(self) -> _FakeSubmissionPage:
        page = _FakeSubmissionPage(self._events)
        self.pages.append(page)
        self._events.append("context.new_page")
        return page

    async def close(self) -> None:
        self._events.append("context.close")


def _make_fake_browser_provider(events: list[str], launch_calls: list[tuple[Path | str, bool]]) -> Any:
    @asynccontextmanager
    async def _provider(user_data_dir: Path | str, *, headless: bool = False, **kwargs: Any):
        launch_calls.append((Path(user_data_dir), headless))
        events.append(f"browser.enter:headless={headless}")
        ctx = _FakeSubmissionContext(events)
        try:
            yield ctx
        finally:
            await ctx.close()
            events.append("browser.exit")

    return _provider


async def test_live_submission_uses_headed_persistent_context_and_persists_confirmation_outcome(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []
    seen_requests: list[SubmissionRequest] = []
    submitted_ts = datetime(2026, 12, 15, 0, 15, tzinfo=timezone.utc)

    class _GreenhouseLiveStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            seen_requests.append(request)
            request.page.url = f"{request.application.listing.apply_url}/confirmation"
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.SUBMITTED,
                final_url=request.page.url,
                confirmation_text="Application received!",
                submitted_at=submitted_ts,
            )

    registry = ATSSubmitterRegistry((_GreenhouseLiveStub(),))

    async with DurableJobQueue(db_path) as queue:
        app_1 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-1",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
        )
        app_2 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-2",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/2",
        )

        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=registry,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        final_1 = await queue.get_application(app_1)
        final_2 = await queue.get_application(app_2)

    assert launch_calls == [(browser_profile_dir, False)]
    assert len(seen_requests) == 2
    assert all(req.mode == SubmissionMode.LIVE for req in seen_requests)
    assert events == [
        "browser.enter:headless=False",
        "context.new_page",
        "page.screenshot:confirmation.png",
        "page.close",
        "context.new_page",
        "page.screenshot:confirmation.png",
        "page.close",
        "context.close",
        "browser.exit",
    ]
    assert summary == SubmissionRunSummary(
        claimed=2,
        submitted=2,
        pre_submit_paused=0,
        skipped=0,
        failed=0,
        unsupported_ats=0,
    )

    for app_id, final_app, job_num in ((app_1, final_1, "1"), (app_2, final_2, "2")):
        expected_png = artifacts_dir / app_id / "confirmation.png"
        assert expected_png.is_file()
        assert final_app.status == ApplicationStatus.SUBMITTED
        assert final_app.claimed_by is None
        assert final_app.get_submission_outcome() == SubmissionOutcome(
            ats_adapter="greenhouse",
            mode=SubmissionMode.LIVE,
            final_url=f"https://boards.greenhouse.io/acme/jobs/{job_num}/confirmation",
            confirmation_text="Application received!",
            submitted_at=submitted_ts,
            confirmation_screenshot_path=expected_png,
            pre_submit_screenshot_path=None,
        )
        assert final_app.audit_history[-1].stage == Stage.SUBMISSION
        assert final_app.audit_history[-1].status == ApplicationStatus.SUBMITTED


async def test_stop_before_submit_captures_pre_submit_screenshot_logs_state_and_never_marks_submitted(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []
    logs: list[str] = []
    seen_modes: list[SubmissionMode] = []

    class _DryRunStub:
        adapter_name = "lever"

        def matches_url(self, apply_url: str) -> bool:
            return "lever.co" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            seen_modes.append(request.mode)
            request.page.url = f"{request.application.listing.apply_url}?filled=1"
            if request.mode == SubmissionMode.STOP_BEFORE_SUBMIT:
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
                    final_url=request.page.url,
                )
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.SUBMITTED,
                final_url=f"{request.application.listing.apply_url}/thanks",
                confirmation_text="Submitted!",
            )

    registry = ATSSubmitterRegistry((_DryRunStub(),))

    async with DurableJobQueue(db_path) as queue:
        app_1 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="lever-1",
            source="lever",
            apply_url="https://jobs.lever.co/acme/1",
        )
        app_2 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="lever-2",
            source="lever",
            apply_url="https://jobs.lever.co/acme/2",
        )

        dry_summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=registry,
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            output=logs.append,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        paused_1 = await queue.get_application(app_1)
        paused_2 = await queue.get_application(app_2)

    assert seen_modes == [SubmissionMode.STOP_BEFORE_SUBMIT, SubmissionMode.STOP_BEFORE_SUBMIT]
    assert dry_summary == SubmissionRunSummary(
        claimed=2,
        submitted=0,
        pre_submit_paused=2,
        skipped=0,
        failed=0,
        unsupported_ats=0,
    )
    rendered_logs = "\n".join(logs)
    assert "pre_submit.png" in rendered_logs
    assert "https://jobs.lever.co/acme/1?filled=1" in rendered_logs
    assert "https://jobs.lever.co/acme/2?filled=1" in rendered_logs

    for app_id, paused_app, job_num in ((app_1, paused_1, "1"), (app_2, paused_2, "2")):
        pre_png = artifacts_dir / app_id / "pre_submit.png"
        conf_png = artifacts_dir / app_id / "confirmation.png"
        assert pre_png.is_file()
        assert not conf_png.exists()
        assert paused_app.status == ApplicationStatus.PENDING_SUBMISSION
        assert paused_app.claimed_by is None
        assert paused_app.get_submission_outcome() == SubmissionOutcome(
            ats_adapter="lever",
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            final_url=f"https://jobs.lever.co/acme/{job_num}?filled=1",
            confirmation_text=None,
            submitted_at=None,
            confirmation_screenshot_path=None,
            pre_submit_screenshot_path=pre_png,
        )
        assert paused_app.audit_history[-1] == AuditEvent(
            stage=Stage.SUBMISSION,
            status=ApplicationStatus.PENDING_SUBMISSION,
            detail="stop_before_submit",
        )

    # Confirm the paused applications remain runnable by a subsequent live submission.
    async with DurableJobQueue(db_path) as queue:
        live_summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=registry,
            mode=SubmissionMode.LIVE,
            output=logs.append,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        submitted_1 = await queue.get_application(app_1)
        submitted_2 = await queue.get_application(app_2)

    assert live_summary.submitted == 2
    assert submitted_1.status == ApplicationStatus.SUBMITTED
    assert submitted_2.status == ApplicationStatus.SUBMITTED


async def test_human_handoff_controller_handles_submitted_skip_fail_reprompt_and_eof(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []
    outputs: list[str] = []

    def _prompt_iter():
        yield "bad-choice"
        yield "s"
        yield "k"
        yield "f"
        raise EOFError()

    prompts = _prompt_iter()

    class _HandoffStub:
        adapter_name = "ashby"

        def matches_url(self, apply_url: str) -> bool:
            return "ashbyhq.com" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            if request.application.listing.job_id == "ashby-1":
                request.page.url = "https://jobs.ashbyhq.com/acme/1/submitted"
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                    final_url="https://jobs.ashbyhq.com/acme/1/application",
                    handoff_reason="unmapped_required_fields",
                    missing_fields=("Work Authorization Details", "Start Date"),
                )
            if request.application.listing.job_id == "ashby-2":
                assert request.handoff is not None
                decision = await request.handoff(
                    reason="captcha_detected",
                    current_url="https://jobs.ashbyhq.com/acme/2/application",
                )
                assert decision == HandoffDecision.SKIP
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.SKIPPED,
                    final_url="https://jobs.ashbyhq.com/acme/2/application",
                    handoff_reason="captcha_detected",
                )
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                final_url=request.application.listing.apply_url,
                handoff_reason="verification_prompt",
            )

    controller = HumanHandoffController(
        prompt=lambda _: next(prompts),
        output=outputs.append,
    )
    registry = ATSSubmitterRegistry((_HandoffStub(),))

    async with DurableJobQueue(db_path) as queue:
        app_1 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="ashby-1",
            source="ashby",
            apply_url="https://jobs.ashbyhq.com/acme/1",
        )
        app_2 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="ashby-2",
            source="ashby",
            apply_url="https://jobs.ashbyhq.com/acme/2",
        )
        app_3 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="ashby-3",
            source="ashby",
            apply_url="https://jobs.ashbyhq.com/acme/3",
        )
        app_4 = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="ashby-4",
            source="ashby",
            apply_url="https://jobs.ashbyhq.com/acme/4",
        )

        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=registry,
            handoff_controller=controller,
            output=outputs.append,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )

        res_1 = await queue.get_application(app_1)
        res_2 = await queue.get_application(app_2)
        res_3 = await queue.get_application(app_3)
        res_4 = await queue.get_application(app_4)

    rendered = "\n".join(outputs)
    assert "unmapped_required_fields" in rendered
    assert "Work Authorization Details" in rendered
    assert "Start Date" in rendered
    assert "captcha_detected" in rendered
    assert "invalid choice" in rendered.lower()

    assert summary == SubmissionRunSummary(
        claimed=4,
        submitted=1,
        pre_submit_paused=0,
        skipped=1,
        failed=2,
        unsupported_ats=0,
    )

    assert res_1.status == ApplicationStatus.SUBMITTED
    assert (artifacts_dir / app_1 / "confirmation.png").is_file()
    outcome_1 = res_1.get_submission_outcome()
    assert outcome_1 is not None
    assert outcome_1.ats_adapter == "ashby"
    assert outcome_1.final_url == "https://jobs.ashbyhq.com/acme/1/submitted"
    assert outcome_1.confirmation_screenshot_path == artifacts_dir / app_1 / "confirmation.png"

    assert res_2.status == ApplicationStatus.SKIPPED
    assert res_2.audit_history[-1].status == ApplicationStatus.SKIPPED

    assert res_3.status == ApplicationStatus.FAILED
    assert res_3.error is not None and "verification_prompt" in res_3.error

    assert res_4.status == ApplicationStatus.FAILED
    assert res_4.error is not None and "verification_prompt" in res_4.error


async def test_handoff_submitted_choice_never_marks_submitted_in_stop_before_submit_mode(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []
    outputs: list[str] = []

    class _HandoffStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            request.page.url = "https://boards.greenhouse.io/acme/jobs/55"
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                final_url=request.page.url,
                handoff_reason="captcha_detected",
            )

    controller = HumanHandoffController(
        prompt=lambda _: "s",
        output=outputs.append,
    )

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-55",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/55",
        )
        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_HandoffStub(),)),
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            handoff_controller=controller,
            output=outputs.append,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        final_app = await queue.get_application(app_id)

    assert summary.submitted == 0
    assert summary.pre_submit_paused == 1
    assert final_app.status == ApplicationStatus.PENDING_SUBMISSION
    assert (artifacts_dir / app_id / "pre_submit.png").is_file()
    assert not (artifacts_dir / app_id / "confirmation.png").exists()


async def test_crashed_submission_rows_are_never_requeued_and_errors_are_isolated(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []

    class _MixedOutcomeStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            if request.application.listing.job_id == "gh-crash-adapter":
                raise RuntimeError("navigation timeout")
            request.page.url = f"{request.application.listing.apply_url}/confirmation"
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.SUBMITTED,
                final_url=request.page.url,
                confirmation_text="Done",
            )

    # Simulate a prior process crashing while holding a SUBMISSION claim.
    async with DurableJobQueue(db_path) as queue:
        crashed_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-crashed-earlier",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/0",
        )
        claimed = await queue.claim_next(Stage.SUBMISSION, worker_id="crashed-worker")
        assert claimed is not None and claimed.application_id == crashed_id

        missing_pdf_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-missing-pdf",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
            create_artifacts=False,
        )
        adapter_err_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-crash-adapter",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/2",
        )
        healthy_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-healthy",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/3",
        )

    # Reopen queue with startup recovery enabled (default); crashed SUBMISSION must stay untouched.
    async with DurableJobQueue(db_path) as reopened:
        summary = await submit_applications(
            reopened,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_MixedOutcomeStub(),)),
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        crashed_after = await reopened.get_application(crashed_id)
        missing_after = await reopened.get_application(missing_pdf_id)
        err_after = await reopened.get_application(adapter_err_id)
        healthy_after = await reopened.get_application(healthy_id)

    assert summary == SubmissionRunSummary(
        claimed=3,
        submitted=1,
        pre_submit_paused=0,
        skipped=0,
        failed=2,
        unsupported_ats=0,
    )
    assert crashed_after.status == ApplicationStatus.SUBMISSION
    assert crashed_after.claimed_by == "crashed-worker"

    assert missing_after.status == ApplicationStatus.FAILED
    assert missing_after.error is not None and "Missing tailored PDF" in missing_after.error

    assert err_after.status == ApplicationStatus.FAILED
    assert err_after.error == "navigation timeout"

    assert healthy_after.status == ApplicationStatus.SUBMITTED
    assert events[-2:] == ["context.close", "browser.exit"]


def test_jobbot_submit_cli_supports_stop_before_submit_limit_and_sandbox_overrides(
    tmp_path: Path,
    monkeypatch,
) -> None:
    profile_path = tmp_path / "master_profile.json"
    shutil.copyfile(REPO_ROOT / "master_profile.example.json", profile_path)

    raw_config = json.loads((REPO_ROOT / "jobbot.config.example.json").read_text(encoding="utf-8"))
    raw_config["workspace_dir"] = str(tmp_path)
    raw_config["profile_path"] = str(profile_path)
    config_path = tmp_path / "jobbot.config.json"
    config_path.write_text(json.dumps(raw_config), encoding="utf-8")

    sandbox_dir = tmp_path / "sandbox"
    db_path = sandbox_dir / "jobbot.sqlite3"
    artifacts_dir = sandbox_dir / "artifacts"
    browser_profile_dir = sandbox_dir / "browser-profile"

    async def _seed_queue() -> tuple[str, str]:
        async with DurableJobQueue(db_path) as queue:
            a1 = await _enqueue_pending_submission(
                queue,
                artifacts_dir,
                job_id="gh-cli-1",
                source="greenhouse",
                apply_url="https://boards.greenhouse.io/acme/jobs/cli-1",
            )
            a2 = await _enqueue_pending_submission(
                queue,
                artifacts_dir,
                job_id="gh-cli-2",
                source="greenhouse",
                apply_url="https://boards.greenhouse.io/acme/jobs/cli-2",
            )
            return a1, a2

    app_1, app_2 = asyncio.run(_seed_queue())

    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []

    class _CliGreenhouseStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            request.page.url = f"{request.application.listing.apply_url}?preview=1"
            if request.mode == SubmissionMode.STOP_BEFORE_SUBMIT:
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
                    final_url=request.page.url,
                )
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.SUBMITTED,
                final_url=f"{request.application.listing.apply_url}/thanks",
                confirmation_text="Done",
            )

    monkeypatch.setattr(
        "jobbot.submission.build_default_submitter_registry",
        lambda: ATSSubmitterRegistry((_CliGreenhouseStub(),)),
    )
    monkeypatch.setattr(
        "jobbot.submission.open_persistent_browser_context",
        _make_fake_browser_provider(events, launch_calls),
    )

    result = CliRunner().invoke(
        app,
        [
            "--config",
            str(config_path),
            "--sandbox-dir",
            str(sandbox_dir),
            "submit",
            "--stop-before-submit",
            "--limit",
            "1",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "pre_submit_paused=1" in result.output
    assert "submitted=0" in result.output
    assert launch_calls == [(browser_profile_dir.resolve(), False)]
    assert (artifacts_dir / app_1 / "pre_submit.png").is_file()
    assert not (artifacts_dir / app_2 / "pre_submit.png").exists()

    async def _read_apps():
        async with DurableJobQueue(db_path) as queue:
            return await queue.get_application(app_1), await queue.get_application(app_2)

    final_1, final_2 = asyncio.run(_read_apps())
    assert final_1.status == ApplicationStatus.PENDING_SUBMISSION
    outcome_1 = final_1.get_submission_outcome()
    assert outcome_1 is not None and outcome_1.mode == SubmissionMode.STOP_BEFORE_SUBMIT
    assert final_2.status == ApplicationStatus.PENDING_SUBMISSION
    assert final_2.get_submission_outcome() is None


async def test_submit_applications_routes_request_and_status_handoffs_to_async_handoff_handler(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []
    prompt_calls: list[str] = []
    handoff_calls: list[tuple[str, str, tuple[str, ...], str | None, SubmissionMode]] = []

    class _DualHandoffStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            job_id = request.application.listing.job_id
            if job_id == "gh-req-submit":
                assert request.handoff is not None
                request.page.url = "https://boards.greenhouse.io/acme/jobs/1/verify"
                decision = await request.handoff(
                    reason="unmapped_required_fields",
                    missing_fields=("Work Authorization",),
                )
                assert decision == HandoffDecision.SUBMITTED
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.SUBMITTED,
                    final_url="https://boards.greenhouse.io/acme/jobs/1/thanks",
                    confirmation_text="Submitted via async handoff",
                )
            if job_id == "gh-status-skip":
                request.page.url = "https://boards.greenhouse.io/acme/jobs/2/captcha"
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                    final_url=request.page.url,
                    handoff_reason="captcha_detected",
                    missing_fields=("g-recaptcha",),
                )
            request.page.url = "https://boards.greenhouse.io/acme/jobs/3/otp"
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.HANDOFF_REQUIRED,
                final_url=request.page.url,
                handoff_reason="verification_prompt",
            )

    async def _async_handoff_handler(
        application,
        *,
        reason: str,
        missing_fields=(),
        current_url: str | None = None,
        mode: SubmissionMode = SubmissionMode.LIVE,
    ) -> HandoffDecision:
        await asyncio.sleep(0)
        handoff_calls.append(
            (application.listing.job_id, reason, tuple(missing_fields), current_url, mode)
        )
        if application.listing.job_id == "gh-req-submit":
            return HandoffDecision.SUBMITTED
        if application.listing.job_id == "gh-status-skip":
            return HandoffDecision.SKIP
        return HandoffDecision.FAIL

    async with DurableJobQueue(db_path) as queue:
        id_submit = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-req-submit",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
        )
        id_skip = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-status-skip",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/2",
        )
        id_fail = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-status-fail",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/3",
        )

        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_DualHandoffStub(),)),
            handoff_handler=_async_handoff_handler,
            prompt=lambda msg: prompt_calls.append(msg) or "f",
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        app_submit = await queue.get_application(id_submit)
        app_skip = await queue.get_application(id_skip)
        app_fail = await queue.get_application(id_fail)

    assert prompt_calls == []
    assert handoff_calls == [
        (
            "gh-req-submit",
            "unmapped_required_fields",
            ("Work Authorization",),
            "https://boards.greenhouse.io/acme/jobs/1/verify",
            SubmissionMode.LIVE,
        ),
        (
            "gh-status-skip",
            "captcha_detected",
            ("g-recaptcha",),
            "https://boards.greenhouse.io/acme/jobs/2/captcha",
            SubmissionMode.LIVE,
        ),
        (
            "gh-status-fail",
            "verification_prompt",
            (),
            "https://boards.greenhouse.io/acme/jobs/3/otp",
            SubmissionMode.LIVE,
        ),
    ]
    assert summary == SubmissionRunSummary(
        claimed=3,
        submitted=1,
        pre_submit_paused=0,
        skipped=1,
        failed=1,
        unsupported_ats=0,
    )
    assert app_submit.status == ApplicationStatus.SUBMITTED
    assert app_skip.status == ApplicationStatus.SKIPPED
    assert app_fail.status == ApplicationStatus.FAILED
    assert app_fail.error == "handoff_failed: verification_prompt"


async def test_live_submission_preserves_prior_pre_submit_screenshot_path_after_stop_before_submit(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    events: list[str] = []
    launch_calls: list[tuple[Path | str, bool]] = []

    class _TwoPhaseStub:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            if request.mode == SubmissionMode.STOP_BEFORE_SUBMIT:
                request.page.url = "https://boards.greenhouse.io/acme/jobs/77"
                return ATSSubmissionResult(
                    status=ATSSubmissionStatus.PRE_SUBMIT_PAUSED,
                    final_url=request.page.url,
                )
            request.page.url = "https://boards.greenhouse.io/acme/jobs/77/confirmation"
            return ATSSubmissionResult(
                status=ATSSubmissionStatus.SUBMITTED,
                final_url=request.page.url,
                confirmation_text="Application Received",
                pre_submit_screenshot_path=None,
            )

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-77",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/77",
        )
        dry_summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_TwoPhaseStub(),)),
            mode=SubmissionMode.STOP_BEFORE_SUBMIT,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        live_summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_TwoPhaseStub(),)),
            mode=SubmissionMode.LIVE,
            browser_context_provider=_make_fake_browser_provider(events, launch_calls),
        )
        final_app = await queue.get_application(app_id)

    assert dry_summary.pre_submit_paused == 1
    assert live_summary.submitted == 1
    assert final_app.status == ApplicationStatus.SUBMITTED
    outcome = final_app.get_submission_outcome()
    assert outcome is not None
    assert outcome.mode == SubmissionMode.LIVE
    assert outcome.pre_submit_screenshot_path == artifacts_dir / app_id / "pre_submit.png"
    assert outcome.confirmation_screenshot_path == artifacts_dir / app_id / "confirmation.png"
    assert outcome.pre_submit_screenshot_path.is_file()
    assert outcome.confirmation_screenshot_path.is_file()


async def test_submit_applications_fails_stage_instead_of_stranding_on_browser_launch_error(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"

    class _AnySubmitter:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            raise AssertionError("submit should not run when browser launch fails")

    @asynccontextmanager
    async def _failing_browser_provider(*args: Any, **kwargs: Any):
        raise RuntimeError("Chromium failed to launch")
        yield  # pragma: no cover

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-launch-fail",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/1",
        )
        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_AnySubmitter(),)),
            browser_context_provider=_failing_browser_provider,
        )
        final_app = await queue.get_application(app_id)

    assert summary.claimed == 1
    assert summary.failed == 1
    assert final_app.status == ApplicationStatus.FAILED
    assert "Chromium failed to launch" in (final_app.error or "")


async def test_submit_applications_fails_new_page_error_without_stranding(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"

    class _AnySubmitter:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            raise AssertionError("submit should not run when new_page fails")

    class _FailingPageContext:
        async def new_page(self) -> Any:
            raise RuntimeError("new_page failed")

    @asynccontextmanager
    async def _browser_provider(*args: Any, **kwargs: Any):
        yield _FailingPageContext()

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-page-fail",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/2",
        )
        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_AnySubmitter(),)),
            browser_context_provider=_browser_provider,
        )
        final_app = await queue.get_application(app_id)

    assert summary.claimed == 1
    assert summary.failed == 1
    assert final_app.status == ApplicationStatus.FAILED
    assert "new_page failed" in (final_app.error or "")


async def test_submit_applications_rejects_unapproved_application(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    browser_profile_dir = tmp_path / "browser-profile"
    browser_launched = False

    class _AnySubmitter:
        adapter_name = "greenhouse"

        def matches_url(self, apply_url: str) -> bool:
            return "greenhouse.io" in apply_url

        async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
            raise AssertionError("submit must not run for unapproved application")

    @asynccontextmanager
    async def _browser_provider(*args: Any, **kwargs: Any):
        nonlocal browser_launched
        browser_launched = True
        yield None  # pragma: no cover

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_pending_submission(
            queue,
            artifacts_dir,
            job_id="gh-unapproved",
            source="greenhouse",
            apply_url="https://boards.greenhouse.io/acme/jobs/3",
        )
        # Force approval_decision=NULL via sqlite connection to simulate unapproved PENDING_SUBMISSION
        queue._conn.execute(  # type: ignore[union-attr]
            "UPDATE applications SET approval_decision = NULL WHERE application_id = ?",
            (app_id,),
        )
        queue._conn.commit()  # type: ignore[union-attr]

        summary = await submit_applications(
            queue,
            profile=_load_example_profile(),
            artifacts_dir=artifacts_dir,
            browser_profile_dir=browser_profile_dir,
            registry=ATSSubmitterRegistry((_AnySubmitter(),)),
            browser_context_provider=_browser_provider,
        )
        final_app = await queue.get_application(app_id)

    assert browser_launched is False
    assert summary.claimed == 1
    assert summary.failed == 1
    assert final_app.status == ApplicationStatus.FAILED
    assert "not approved" in (final_app.error or "").lower()


def test_handoff_prompt_has_correct_skip_shortcut() -> None:
    prompts: list[str] = []
    controller = HumanHandoffController(
        prompt=lambda msg: prompts.append(msg) or "k",
        output=lambda _: None,
    )
    listing = JobListing(
        job_id="j1",
        title="Engineer",
        company="Acme",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        description="desc",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    from jobbot.models import Application

    app_record = Application(
        application_id="app-1",
        listing=listing,
        status=ApplicationStatus.SUBMISSION,
    )
    decision = controller.request_intervention(app_record, reason="captcha")
    assert decision == HandoffDecision.SKIP
    assert " / [k]ip / " not in prompts[0]
    assert "s[k]ip" in prompts[0]
