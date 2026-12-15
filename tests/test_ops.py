"""Tests for queue inspection and manual recovery operations (`status`, `show`, `retry`)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import shutil

from typer.testing import CliRunner

from jobbot.cli import app
from jobbot.models import (
    ApplicationStatus,
    ApprovalDecision,
    JobListing,
    MatchAssessment,
    ProvenanceReport,
    Stage,
    SubmissionMode,
    SubmissionOutcome,
    TailoredPackage,
)
from jobbot.ops import (
    format_application_details,
    format_queue_status,
    inspect_queue_status,
    retry_application,
)
from jobbot.queue import DurableJobQueue


REPO_ROOT = Path(__file__).resolve().parent.parent
runner = CliRunner()


def _make_listing(job_id: str = "gh-101", *, title: str = "Backend Engineer", company: str = "Acme Corp") -> JobListing:
    return JobListing(
        job_id=job_id,
        title=title,
        company=company,
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        description="Build reliable Python asyncio systems.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
        location="Remote",
        work_mode="remote",
        salary_min=170000,
        salary_max=210000,
        currency="USD",
    )


async def test_inspect_queue_status_counts_all_statuses_and_filters_applications(tmp_path) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        failed_app = (
            await queue.enqueue_listing(_make_listing("gh-fail", title="Platform Engineer"))
        ).application
        submitted_app = (
            await queue.enqueue_listing(_make_listing("gh-sub", title="Staff Engineer"))
        ).application
        await queue.enqueue_listing(_make_listing("gh-pend-1", title="Systems Engineer"))
        await queue.enqueue_listing(_make_listing("gh-pend-2", title="Infra Engineer"))

        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.fail_stage(failed_app.application_id, Stage.MATCHING, error="Provider 503")

        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(Stage.TAILORING, worker_id="t-1")
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
        )
        await queue.record_approval(submitted_app.application_id, ApprovalDecision.APPROVE)
        await queue.claim_next(Stage.SUBMISSION, worker_id="s-1")
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.SUBMISSION,
            next_status=ApplicationStatus.SUBMITTED,
        )

        unfiltered = await inspect_queue_status(queue)
        filtered = await inspect_queue_status(queue, status=ApplicationStatus.FAILED)

    assert unfiltered.total == 4
    assert unfiltered.filtered_status is None
    assert unfiltered.applications == ()
    assert unfiltered.counts == {
        ApplicationStatus.PENDING_MATCHING: 2,
        ApplicationStatus.MATCHING: 0,
        ApplicationStatus.PENDING_TAILORING: 0,
        ApplicationStatus.TAILORING: 0,
        ApplicationStatus.AWAITING_APPROVAL: 0,
        ApplicationStatus.PENDING_SUBMISSION: 0,
        ApplicationStatus.SUBMISSION: 0,
        ApplicationStatus.SUBMITTED: 1,
        ApplicationStatus.SKIPPED: 0,
        ApplicationStatus.FAILED: 1,
    }

    assert filtered.total == 4
    assert filtered.filtered_status == ApplicationStatus.FAILED
    assert [app.application_id for app in filtered.applications] == [failed_app.application_id]

    summary_text = format_queue_status(unfiltered)
    assert "total: 4" in summary_text.lower()
    assert "pending_matching: 2" in summary_text
    assert "failed: 1" in summary_text
    assert "submitted: 1" in summary_text

    filtered_text = format_queue_status(filtered)
    assert failed_app.application_id in filtered_text
    assert "Platform Engineer" in filtered_text
    assert "Provider 503" in filtered_text


def test_cli_status_prints_counts_filters_and_preserves_stale_claims(tmp_path: Path) -> None:
    config_file = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    db_path = tmp_path / "queue.sqlite3"

    async def _seed() -> tuple[str, str]:
        async with DurableJobQueue(db_path) as queue:
            stale_match = (
                await queue.enqueue_listing(_make_listing("gh-m", title="Matching Role"))
            ).application
            failed_app = (
                await queue.enqueue_listing(_make_listing("gh-f", title="Failed Role"))
            ).application
            await queue.claim_next(Stage.MATCHING, worker_id="crashed-matcher")
            await queue.claim_next(Stage.MATCHING, worker_id="m-2")
            await queue.fail_stage(failed_app.application_id, Stage.MATCHING, error="Rate limit")
            return stale_match.application_id, failed_app.application_id

    stale_match_id, failed_id = asyncio.run(_seed())

    all_res = runner.invoke(
        app,
        ["--config", str(config_file), "--db-path", str(db_path), "status"],
    )
    assert all_res.exit_code == 0, all_res.output
    assert "Queue status (total: 2)" in all_res.output
    assert "matching: 1" in all_res.output
    assert "failed: 1" in all_res.output

    # Read-only status must not have altered stale MATCHING claim
    async def _check_stale() -> ApplicationStatus:
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            return (await q.get_application(stale_match_id)).status
        finally:
            await q.close()

    assert asyncio.run(_check_stale()) == ApplicationStatus.MATCHING

    filtered_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "status",
            "--status",
            "FAILED",
        ],
    )
    assert filtered_res.exit_code == 0, filtered_res.output
    assert failed_id in filtered_res.output
    assert "Failed Role" in filtered_res.output
    assert "Rate limit" in filtered_res.output

    bad_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "status",
            "--status",
            "not_a_status",
        ],
    )
    assert bad_res.exit_code != 0
    assert "invalid status" in bad_res.output.lower()


def test_show_renders_full_application_details_and_handles_missing_id(tmp_path: Path) -> None:
    config_file = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    db_path = tmp_path / "queue.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    async def _seed() -> str:
        async with DurableJobQueue(db_path) as queue:
            listing = _make_listing("gh-show", title="Principal Engineer", company="Orbital Labs")
            app_record = (await queue.enqueue_listing(listing)).application
            app_id = app_record.application_id

            await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
            await queue.complete_stage(
                app_id,
                stage=Stage.MATCHING,
                next_status=ApplicationStatus.PENDING_TAILORING,
                payload=MatchAssessment(
                    embedding_similarity=0.84,
                    top_bullet_ids=("b-1", "b-2"),
                    fit_score=0.92,
                    matching_highlights=("asyncio pipelines", "SQLite durability"),
                    missing_must_haves=("Rust",),
                ),
            )

            await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
            app_dir = artifacts_dir / app_id
            app_dir.mkdir(parents=True, exist_ok=True)
            package = TailoredPackage(
                resume_pdf_path=app_dir / "resume.pdf",
                cover_letter_pdf_path=app_dir / "cover_letter.pdf",
                cover_letter_txt_path=app_dir / "cover_letter.txt",
                package_json_path=app_dir / "package.json",
                provenance_report=ProvenanceReport(passed=True, retries=0, used_fallback=False),
                kept_bullet_ids=("b-1",),
                trimmed_bullet_ids=("b-2",),
            )
            await queue.complete_stage(
                app_id,
                stage=Stage.TAILORING,
                next_status=ApplicationStatus.AWAITING_APPROVAL,
                payload=package,
            )
            await queue.record_approval(app_id, ApprovalDecision.APPROVE)

            await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1")
            await queue.complete_stage(
                app_id,
                stage=Stage.SUBMISSION,
                next_status=ApplicationStatus.PENDING_SUBMISSION,
                payload=SubmissionOutcome(
                    ats_adapter="greenhouse",
                    mode=SubmissionMode.STOP_BEFORE_SUBMIT,
                    final_url="https://boards.greenhouse.io/orbital/jobs/gh-show",
                    pre_submit_screenshot_path=app_dir / "pre_submit.png",
                ),
                detail="stop_before_submit",
            )
            await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-2")
            await queue.fail_stage(app_id, Stage.SUBMISSION, error="Captcha timeout")
            return app_id

    app_id = asyncio.run(_seed())

    async def _load():
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            return await q.get_application(app_id)
        finally:
            await q.close()

    loaded = asyncio.run(_load())
    rendered = format_application_details(loaded)

    cli_res = runner.invoke(
        app,
        ["--config", str(config_file), "--db-path", str(db_path), "show", app_id],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert cli_res.output.strip() == rendered.strip()

    for expected in (
        app_id,
        "Principal Engineer",
        "Orbital Labs",
        "https://boards.greenhouse.io/acme/jobs/gh-show",
        "Remote",
        "remote",
        "170000",
        "210000",
        "USD",
        "failed",
        "0.92",
        "asyncio pipelines",
        "Rust",
        str(artifacts_dir / app_id / "resume.pdf"),
        str(artifacts_dir / app_id / "cover_letter.pdf"),
        str(artifacts_dir / app_id / "cover_letter.txt"),
        str(artifacts_dir / app_id / "package.json"),
        "greenhouse",
        "stop_before_submit",
        str(artifacts_dir / app_id / "pre_submit.png"),
        "Captcha timeout",
        "Audit Timeline",
        "approve",
        "submitter-2",
    ):
        assert expected in cli_res.output

    missing_res = runner.invoke(
        app,
        ["--config", str(config_file), "--db-path", str(db_path), "show", "nonexistent-id"],
    )
    assert missing_res.exit_code != 0
    assert "not found" in missing_res.output.lower()


def test_retry_failed_application_requeues_without_prompting(tmp_path: Path) -> None:
    config_file = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    db_path = tmp_path / "queue.sqlite3"

    async def _seed_two_failed() -> tuple[str, str]:
        async with DurableJobQueue(db_path) as queue:
            a1 = (await queue.enqueue_listing(_make_listing("gh-f1", title="Failed One"))).application
            a2 = (await queue.enqueue_listing(_make_listing("gh-f2", title="Failed Two"))).application
            await queue.claim_next(Stage.MATCHING, worker_id="m-1")
            await queue.fail_stage(a1.application_id, Stage.MATCHING, error="Timeout 1")
            await queue.claim_next(Stage.MATCHING, worker_id="m-1")
            await queue.complete_stage(
                a2.application_id,
                stage=Stage.MATCHING,
                next_status=ApplicationStatus.PENDING_TAILORING,
            )
            await queue.claim_next(Stage.TAILORING, worker_id="t-1")
            await queue.fail_stage(a2.application_id, Stage.TAILORING, error="Timeout 2")
            return a1.application_id, a2.application_id

    app1_id, app2_id = asyncio.run(_seed_two_failed())

    def _never_prompt(_msg: str) -> str:
        raise AssertionError("Confirmation prompt should not be called for FAILED retries")

    async def _retry_one():
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            return await retry_application(
                q,
                app1_id,
                ApplicationStatus.PENDING_MATCHING,
                detail="Direct retry",
                prompt=_never_prompt,
                output=lambda _msg: None,
            )
        finally:
            await q.close()

    res1 = asyncio.run(_retry_one())
    assert res1.requeued is True
    assert res1.cancelled is False
    assert res1.previous_status == ApplicationStatus.FAILED
    assert res1.application is not None
    assert res1.application.status == ApplicationStatus.PENDING_MATCHING
    assert res1.application.error is None
    assert res1.application.audit_history[-1].detail == "Direct retry"

    cli_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "retry",
            app2_id,
            "--to",
            "pending_tailoring",
            "--detail",
            "Fixed provider key",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert app2_id in cli_res.output
    assert "pending_tailoring" in cli_res.output

    async def _load_app2():
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            return await q.get_application(app2_id)
        finally:
            await q.close()

    reloaded2 = asyncio.run(_load_app2())
    assert reloaded2.status == ApplicationStatus.PENDING_TAILORING
    assert reloaded2.error is None
    assert reloaded2.claimed_by is None
    assert reloaded2.audit_history[-1].detail == "Fixed provider key"


def test_retry_submission_requires_explicit_confirmation_or_yes_flag(tmp_path: Path) -> None:
    config_file = tmp_path / "jobbot.config.json"
    shutil.copyfile(REPO_ROOT / "jobbot.config.example.json", config_file)
    db_path = tmp_path / "queue.sqlite3"

    async def _seed_two_submission() -> tuple[str, str]:
        async with DurableJobQueue(db_path) as queue:
            ids: list[str] = []
            for idx in (1, 2):
                app_rec = (
                    await queue.enqueue_listing(
                        _make_listing(f"gh-sub-{idx}", title=f"Sub Role {idx}")
                    )
                ).application
                app_id = app_rec.application_id
                await queue.claim_next(Stage.MATCHING, worker_id="m-1")
                await queue.complete_stage(
                    app_id, stage=Stage.MATCHING, next_status=ApplicationStatus.PENDING_TAILORING
                )
                await queue.claim_next(Stage.TAILORING, worker_id="t-1")
                await queue.complete_stage(
                    app_id, stage=Stage.TAILORING, next_status=ApplicationStatus.AWAITING_APPROVAL
                )
                await queue.record_approval(app_id, ApprovalDecision.APPROVE)
                await queue.claim_next(Stage.SUBMISSION, worker_id=f"crashed-sub-{idx}")
                ids.append(app_id)
            return ids[0], ids[1]

    sub1_id, sub2_id = asyncio.run(_seed_two_submission())

    # 1. Declining confirmation via CLI ("n") leaves row untouched in SUBMISSION
    decline_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "retry",
            sub1_id,
            "--to",
            "pending_submission",
        ],
        input="n\n",
    )
    assert decline_res.exit_code != 0
    assert "double-submission" in decline_res.output.lower()
    assert "cancelled" in decline_res.output.lower()

    async def _load(app_id: str):
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            return await q.get_application(app_id)
        finally:
            await q.close()

    still_sub1 = asyncio.run(_load(sub1_id))
    assert still_sub1.status == ApplicationStatus.SUBMISSION
    assert still_sub1.claimed_by == "crashed-sub-1"

    # 2. EOF during confirmation cancels safely without mutating SUBMISSION
    async def _eof_retry():
        q = DurableJobQueue(db_path)
        await q.open(recover_stale=False)
        try:
            def _raise_eof(_msg: str) -> str:
                raise EOFError

            return await retry_application(
                q,
                sub1_id,
                ApplicationStatus.PENDING_SUBMISSION,
                prompt=_raise_eof,
                output=lambda _msg: None,
            )
        finally:
            await q.close()

    eof_res = asyncio.run(_eof_retry())
    assert eof_res.requeued is False
    assert eof_res.cancelled is True
    assert asyncio.run(_load(sub1_id)).status == ApplicationStatus.SUBMISSION

    # 3. Confirming with "y" requeues sub1
    confirm_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "retry",
            sub1_id,
            "--to",
            "pending_submission",
            "--detail",
            "Confirmed not submitted",
        ],
        input="y\n",
    )
    assert confirm_res.exit_code == 0, confirm_res.output
    requeued1 = asyncio.run(_load(sub1_id))
    assert requeued1.status == ApplicationStatus.PENDING_SUBMISSION
    assert requeued1.claimed_by is None
    assert requeued1.audit_history[-1].detail == "Confirmed not submitted"

    # 4. --yes bypasses confirmation prompt for sub2
    yes_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "retry",
            sub2_id,
            "--to",
            "pending_submission",
            "--yes",
            "--detail",
            "Operator verified ATS",
        ],
    )
    assert yes_res.exit_code == 0, yes_res.output
    requeued2 = asyncio.run(_load(sub2_id))
    assert requeued2.status == ApplicationStatus.PENDING_SUBMISSION
    assert requeued2.claimed_by is None
    assert requeued2.audit_history[-1].detail == "Operator verified ATS"

    # 5. Disallowed target status exits non-zero cleanly
    bad_target_res = runner.invoke(
        app,
        [
            "--config",
            str(config_file),
            "--db-path",
            str(db_path),
            "retry",
            sub2_id,
            "--to",
            "submitted",
            "--yes",
        ],
    )
    assert bad_target_res.exit_code != 0
    assert "retry error" in bad_target_res.output.lower()




