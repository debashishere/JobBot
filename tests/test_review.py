"""Tests for the Approval Gate interactive review workflow (`jobbot review`)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess

from typer.testing import CliRunner

from jobbot.cli import app
from jobbot.config import load_config
from jobbot.models import (
    Application,
    ApplicationStatus,
    ApprovalDecision,
    JobListing,
    MatchAssessment,
    ProvenanceReport,
    Stage,
    TailoredPackage,
)
from jobbot.queue import DurableJobQueue
from jobbot.review import (
    ReviewSummary,
    format_review_item,
    open_pdfs_in_preview,
    review_applications,
    review_from_config,
)


def _make_listing(job_id: str = "gh-101") -> JobListing:
    return JobListing(
        job_id=job_id,
        title="Staff Python Engineer",
        company="Acme Corp",
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        description="Build reliable local asyncio systems.",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )


async def _enqueue_awaiting_approval(
    queue: DurableJobQueue,
    artifacts_dir: Path,
    *,
    job_id: str = "gh-101",
    match_assessment: MatchAssessment | None = None,
    provenance_report: ProvenanceReport | None = None,
    trimmed_bullet_ids: tuple[str, ...] = (),
    cover_letter_text: str | None = "Dear Hiring Manager,\n\nI built low-latency Python systems.\n\nSincerely,\nAda",
) -> str:
    app = (await queue.enqueue_listing(_make_listing(job_id))).application
    claimed_match = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
    assert claimed_match is not None
    await queue.complete_stage(
        claimed_match.application_id,
        stage=Stage.MATCHING,
        next_status=ApplicationStatus.PENDING_TAILORING,
        payload=match_assessment
        or MatchAssessment(
            embedding_similarity=0.81,
            top_bullet_ids=("b-1", "b-2"),
            fit_score=0.88,
            matching_highlights=("Built asyncio pipeline", "SQLite durability"),
            missing_must_haves=("Kubernetes operator experience",),
        ),
    )

    claimed_tailor = await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
    assert claimed_tailor is not None
    app_dir = artifacts_dir / app.application_id
    app_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = app_dir / "resume.pdf"
    cover_pdf = app_dir / "cover_letter.pdf"
    cover_txt = app_dir / "cover_letter.txt"
    package_json = app_dir / "package.json"
    resume_pdf.write_bytes(b"%PDF-1.4\n")
    cover_pdf.write_bytes(b"%PDF-1.4\n")
    if cover_letter_text is not None:
        cover_txt.write_text(cover_letter_text, encoding="utf-8")
    package_json.write_text("{}", encoding="utf-8")

    package = TailoredPackage(
        resume_pdf_path=resume_pdf,
        cover_letter_pdf_path=cover_pdf,
        cover_letter_txt_path=cover_txt,
        package_json_path=package_json,
        provenance_report=provenance_report
        or ProvenanceReport(
            passed=True,
            retries=1,
            fallback_bullet_ids=("b-2",),
            violations=("Metric mismatch on b-2",),
            used_fallback=True,
        ),
        kept_bullet_ids=("b-1", "b-2"),
        trimmed_bullet_ids=trimmed_bullet_ids,
    )
    await queue.complete_stage(
        claimed_tailor.application_id,
        stage=Stage.TAILORING,
        next_status=ApplicationStatus.AWAITING_APPROVAL,
        payload=package,
    )
    return app.application_id


async def test_review_applications_exits_cleanly_when_queue_has_no_awaiting_approval(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    outputs: list[str] = []
    prompts: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        # Enqueue a listing still in PENDING_MATCHING so non-approval items are ignored.
        await queue.enqueue_listing(_make_listing("gh-pending"))
        summary = await review_applications(
            queue,
            prompt=lambda text: prompts.append(text) or "q",
            output=outputs.append,
            pdf_opener=lambda paths: None,
        )

    assert summary == ReviewSummary(
        reviewed=0,
        approved=0,
        skipped=0,
        remaining=0,
        quit_early=False,
    )
    assert prompts == []
    assert any("no applications awaiting approval" in line.lower() for line in outputs)


async def test_review_applications_displays_assessment_provenance_trim_and_cover_letter(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    outputs: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        await _enqueue_awaiting_approval(
            queue,
            artifacts_dir,
            trimmed_bullet_ids=("b-9", "b-10"),
            cover_letter_text="Dear Hiring Team,\n\nExcited to bring asyncio expertise.\n\nBest,\nAda",
        )
        await review_applications(
            queue,
            prompt=lambda _: "q",
            output=outputs.append,
            pdf_opener=lambda paths: None,
        )

    rendered = "\n".join(outputs)
    assert "Staff Python Engineer" in rendered
    assert "Acme Corp" in rendered
    assert "https://boards.greenhouse.io/acme/jobs/gh-101" in rendered
    assert "0.88" in rendered
    assert "Built asyncio pipeline" in rendered
    assert "SQLite durability" in rendered
    assert "Kubernetes operator experience" in rendered
    assert "b-2" in rendered
    assert "Metric mismatch on b-2" in rendered
    assert "b-9" in rendered
    assert "b-10" in rendered
    assert "Excited to bring asyncio expertise." in rendered


async def test_review_applications_o_opens_pdfs_without_changing_status(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    opened_batches: list[list[Path]] = []
    responses = iter(["o", "q"])
    outputs: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        app_id = await _enqueue_awaiting_approval(queue, artifacts_dir)
        summary = await review_applications(
            queue,
            prompt=lambda _: next(responses),
            output=outputs.append,
            pdf_opener=lambda paths: opened_batches.append(list(paths)),
        )
        reloaded = await queue.get_application(app_id)

    expected_dir = artifacts_dir / app_id
    assert opened_batches == [[expected_dir / "resume.pdf", expected_dir / "cover_letter.pdf"]]
    assert reloaded.status == ApplicationStatus.AWAITING_APPROVAL
    assert reloaded.approval_decision is None
    assert summary == ReviewSummary(
        reviewed=0,
        approved=0,
        skipped=0,
        remaining=1,
        quit_early=True,
    )


async def test_review_applications_records_approve_skip_and_quit_decisions(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    artifacts_dir = tmp_path / "artifacts"
    responses = iter(["x", "A", "s", "q"])
    outputs: list[str] = []

    async with DurableJobQueue(db_path) as queue:
        app_1 = await _enqueue_awaiting_approval(queue, artifacts_dir, job_id="gh-1")
        app_2 = await _enqueue_awaiting_approval(queue, artifacts_dir, job_id="gh-2")
        app_3 = await _enqueue_awaiting_approval(queue, artifacts_dir, job_id="gh-3")
        summary = await review_applications(
            queue,
            prompt=lambda _: next(responses),
            output=outputs.append,
            pdf_opener=lambda paths: None,
        )

    async with DurableJobQueue(db_path) as reopened:
        reloaded_1 = await reopened.get_application(app_1)
        reloaded_2 = await reopened.get_application(app_2)
        reloaded_3 = await reopened.get_application(app_3)

    assert reloaded_1.status == ApplicationStatus.PENDING_SUBMISSION
    assert reloaded_1.approval_decision == ApprovalDecision.APPROVE
    assert reloaded_2.status == ApplicationStatus.SKIPPED
    assert reloaded_2.approval_decision == ApprovalDecision.SKIP
    assert reloaded_3.status == ApplicationStatus.AWAITING_APPROVAL
    assert reloaded_3.approval_decision is None
    assert summary == ReviewSummary(
        reviewed=2,
        approved=1,
        skipped=1,
        remaining=1,
        quit_early=True,
    )
    assert any("invalid choice" in line.lower() for line in outputs)


def test_jobbot_review_cli_empty_queue_exits_cleanly(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    config_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(repo_root / "jobbot.config.example.json", config_path)
    db_path = tmp_path / "queue.sqlite3"

    async def _init_empty_db() -> None:
        async with DurableJobQueue(db_path):
            pass

    asyncio.run(_init_empty_db())

    result = CliRunner().invoke(
        app,
        ["--config", str(config_path), "--db-path", str(db_path), "review"],
    )

    assert result.exit_code == 0, result.output
    assert "no applications awaiting approval" in result.output.lower()


def test_jobbot_review_cli_interactive_open_approve_skip_quit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    config_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(repo_root / "jobbot.config.example.json", config_path)
    db_path = tmp_path / "queue.sqlite3"
    artifacts_dir = tmp_path / "artifacts"

    async def _seed_queue() -> tuple[str, str, str]:
        async with DurableJobQueue(db_path) as queue:
            a1 = await _enqueue_awaiting_approval(
                queue,
                artifacts_dir,
                job_id="gh-1",
                trimmed_bullet_ids=("b-trim-1",),
                cover_letter_text="Cover letter for role 1.",
            )
            a2 = await _enqueue_awaiting_approval(
                queue,
                artifacts_dir,
                job_id="gh-2",
                cover_letter_text="Cover letter for role 2.",
            )
            a3 = await _enqueue_awaiting_approval(
                queue,
                artifacts_dir,
                job_id="gh-3",
                cover_letter_text="Cover letter for role 3.",
            )
            return a1, a2, a3

    app_1, app_2, app_3 = asyncio.run(_seed_queue())

    recorded_commands: list[list[str]] = []

    def fake_run(cmd: list[str], *, check: bool = False, **kwargs) -> subprocess.CompletedProcess[str]:
        recorded_commands.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("jobbot.review.subprocess.run", fake_run)

    result = CliRunner().invoke(
        app,
        ["--config", str(config_path), "--db-path", str(db_path), "review"],
        input="o\na\ns\nq\n",
    )

    assert result.exit_code == 0, result.output
    assert "Cover letter for role 1." in result.output
    assert "b-trim-1" in result.output
    assert recorded_commands == [
        [
            "open",
            "-a",
            "Preview",
            str(artifacts_dir / app_1 / "resume.pdf"),
            str(artifacts_dir / app_1 / "cover_letter.pdf"),
        ]
    ]

    async def _read_final() -> tuple[ApplicationStatus, ApprovalDecision | None, ApplicationStatus, ApprovalDecision | None, ApplicationStatus, ApprovalDecision | None]:
        async with DurableJobQueue(db_path) as queue:
            r1 = await queue.get_application(app_1)
            r2 = await queue.get_application(app_2)
            r3 = await queue.get_application(app_3)
            return (
                r1.status,
                r1.approval_decision,
                r2.status,
                r2.approval_decision,
                r3.status,
                r3.approval_decision,
            )

    s1, d1, s2, d2, s3, d3 = asyncio.run(_read_final())
    assert (s1, d1) == (ApplicationStatus.PENDING_SUBMISSION, ApprovalDecision.APPROVE)
    assert (s2, d2) == (ApplicationStatus.SKIPPED, ApprovalDecision.SKIP)
    assert (s3, d3) == (ApplicationStatus.AWAITING_APPROVAL, None)


def test_open_pdfs_in_preview_dispatches_cross_platform(tmp_path: Path, monkeypatch) -> None:
    pdf_a = tmp_path / "a.pdf"
    pdf_b = tmp_path / "b.pdf"
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], *, check: bool = False, **kwargs) -> subprocess.CompletedProcess[str]:
        assert check is True
        commands.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("jobbot.review.subprocess.run", fake_run)

    monkeypatch.setattr("jobbot.review.sys.platform", "darwin")
    open_pdfs_in_preview([pdf_a, pdf_b])
    assert commands[-1] == ["open", "-a", "Preview", str(pdf_a), str(pdf_b)]

    commands.clear()
    monkeypatch.setattr("jobbot.review.sys.platform", "linux")
    open_pdfs_in_preview([pdf_a, pdf_b])
    assert commands == [["xdg-open", str(pdf_a)], ["xdg-open", str(pdf_b)]]

    opened_win: list[str] = []
    monkeypatch.setattr("jobbot.review.sys.platform", "win32")
    monkeypatch.setattr("jobbot.review.os.startfile", opened_win.append, raising=False)
    open_pdfs_in_preview([pdf_a, pdf_b])
    assert opened_win == [str(pdf_a), str(pdf_b)]


def test_format_review_item_guards_malformed_payloads() -> None:
    app = Application(
        application_id="app-bad-payload",
        listing=_make_listing("gh-bad"),
        status=ApplicationStatus.AWAITING_APPROVAL,
        match_assessment={"fit_score": "invalid-float"},
        tailored_package={"broken": True},
    )

    rendered = format_review_item(app, index=1, total=1)

    assert "Staff Python Engineer" in rendered
    assert "Match Assessment: invalid payload" in rendered
    assert "Tailored Package: invalid payload" in rendered


async def test_review_from_config_uses_recover_stale_false(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    config_path = tmp_path / "jobbot.config.json"
    shutil.copyfile(repo_root / "jobbot.config.example.json", config_path)
    db_path = tmp_path / "queue.sqlite3"
    config = load_config(config_path, db_path=db_path)

    async with DurableJobQueue(db_path) as queue:
        app_id = (await queue.enqueue_listing(_make_listing("gh-active"))).application.application_id
        await queue.claim_next(Stage.MATCHING, worker_id="active-worker")

    await review_from_config(config, prompt=lambda _: "q", output=lambda _: None)

    recheck = DurableJobQueue(db_path)
    await recheck.open(recover_stale=False)
    try:
        reloaded = await recheck.get_application(app_id)
    finally:
        await recheck.close()

    assert reloaded.status == ApplicationStatus.MATCHING
    assert reloaded.claimed_by == "active-worker"
