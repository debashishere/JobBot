"""Tests for typed, JSON-round-trippable stage payload contracts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobbot import (
    Application,
    ApplicationStatus,
    ApprovalDecision,
    DurableJobQueue,
    JobListing,
    MatchAssessment,
    PipelineRuntime,
    ProvenanceReport,
    Stage,
    StageResult,
    SubmissionMode,
    SubmissionOutcome,
    TailoredPackage,
)


def test_match_assessment_round_trips_losslessly_through_json_dict():
    passing = MatchAssessment(
        hard_constraint_rejections=(),
        embedding_similarity=0.84,
        top_bullet_ids=("exp-1", "proj-2"),
        fit_score=0.91,
        missing_must_haves=("Go",),
        matching_highlights=("asyncio", "SQLite"),
        skipped_reason=None,
    )
    rejected = MatchAssessment(
        hard_constraint_rejections=("work_mode: onsite not in (remote, hybrid)",),
        embedding_similarity=None,
        top_bullet_ids=(),
        fit_score=None,
        missing_must_haves=(),
        matching_highlights=(),
        skipped_reason="hard_constraints",
    )

    reloaded_passing = MatchAssessment.from_dict(json.loads(json.dumps(passing.to_dict())))
    reloaded_rejected = MatchAssessment.from_dict(json.loads(json.dumps(rejected.to_dict())))

    assert reloaded_passing == passing
    assert reloaded_rejected == rejected

    with pytest.raises(ValueError):
        MatchAssessment.from_dict({"fit_score": "not-a-float"})


def test_tailored_package_and_provenance_report_round_trip_losslessly():
    report = ProvenanceReport(
        passed=False,
        violations=("unknown bullet_id 'hallucinated-9'",),
        fallback_bullet_ids=("exp-1",),
        retries=1,
        used_fallback=True,
    )
    package = TailoredPackage(
        resume_pdf_path=Path("artifacts/app-1/resume.pdf"),
        cover_letter_pdf_path=Path("artifacts/app-1/cover_letter.pdf"),
        cover_letter_txt_path=Path("artifacts/app-1/cover_letter.txt"),
        package_json_path=Path("artifacts/app-1/package.json"),
        provenance_report=report,
        kept_bullet_ids=("exp-1", "exp-2"),
        trimmed_bullet_ids=("proj-3",),
        auto_approved=False,
        auto_approved_reason=None,
    )

    encoded = json.dumps(package.to_dict())
    reloaded = TailoredPackage.from_dict(json.loads(encoded))

    assert reloaded == package
    assert isinstance(reloaded.resume_pdf_path, Path)
    assert isinstance(reloaded.provenance_report, ProvenanceReport)

    with pytest.raises(ValueError):
        TailoredPackage.from_dict({"resume_pdf_path": "only-one-field"})


def test_submission_outcome_round_trips_live_and_stop_before_submit_modes():
    live = SubmissionOutcome(
        ats_adapter="greenhouse",
        mode=SubmissionMode.LIVE,
        final_url="https://boards.greenhouse.io/acme/jobs/123/confirmation",
        confirmation_text="Thank you for applying!",
        submitted_at=datetime(2026, 12, 14, 18, 30, tzinfo=timezone.utc),
        confirmation_screenshot_path=Path("artifacts/app-1/confirmation.png"),
        pre_submit_screenshot_path=None,
    )
    dry_run = SubmissionOutcome(
        ats_adapter="lever",
        mode=SubmissionMode.STOP_BEFORE_SUBMIT,
        final_url="https://jobs.lever.co/acme/456/apply",
        confirmation_text=None,
        submitted_at=None,
        confirmation_screenshot_path=None,
        pre_submit_screenshot_path=Path("artifacts/app-2/pre_submit.png"),
    )

    reloaded_live = SubmissionOutcome.from_dict(json.loads(json.dumps(live.to_dict())))
    reloaded_dry = SubmissionOutcome.from_dict(json.loads(json.dumps(dry_run.to_dict())))

    assert reloaded_live == live
    assert reloaded_dry == dry_run

    with pytest.raises(ValueError):
        SubmissionOutcome.from_dict(
            {
                "ats_adapter": "greenhouse",
                "mode": "unknown_mode",
                "final_url": "https://example.com",
            }
        )


async def test_typed_contracts_persist_across_queue_and_runtime_and_reject_stage_mismatch(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    listing = JobListing(
        job_id="gh-777",
        title="Principal Python Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/777",
        description="Build async systems.",
        posted_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    expected_match = MatchAssessment(
        hard_constraint_rejections=(),
        embedding_similarity=0.88,
        top_bullet_ids=("b-1", "b-2"),
        fit_score=0.93,
        missing_must_haves=(),
        matching_highlights=("asyncio", "SQLite"),
        skipped_reason=None,
    )
    expected_package = TailoredPackage(
        resume_pdf_path=tmp_path / "artifacts" / "resume.pdf",
        cover_letter_pdf_path=tmp_path / "artifacts" / "cover_letter.pdf",
        cover_letter_txt_path=tmp_path / "artifacts" / "cover_letter.txt",
        package_json_path=tmp_path / "artifacts" / "package.json",
        provenance_report=ProvenanceReport(passed=True),
        kept_bullet_ids=("b-1", "b-2"),
        trimmed_bullet_ids=(),
        auto_approved=False,
    )
    expected_outcome = SubmissionOutcome(
        ats_adapter="greenhouse",
        mode=SubmissionMode.LIVE,
        final_url="https://boards.greenhouse.io/acme/jobs/777/confirmation",
        confirmation_text="Application received.",
        submitted_at=datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc),
        confirmation_screenshot_path=tmp_path / "artifacts" / "confirmation.png",
    )

    async def match_handler(app: Application) -> StageResult:
        assert app.get_match_assessment() is None
        return StageResult(next_status=ApplicationStatus.PENDING_TAILORING, payload=expected_match)

    async def tailor_handler(app: Application) -> StageResult:
        assert app.get_match_assessment() == expected_match
        return StageResult(next_status=ApplicationStatus.AWAITING_APPROVAL, payload=expected_package)

    async with DurableJobQueue(db_path) as queue:
        app_id = (await queue.enqueue_listing(listing)).application.application_id
        runtime = PipelineRuntime(
            queue=queue,
            handlers={
                Stage.MATCHING: match_handler,
                Stage.TAILORING: tailor_handler,
            },
        )
        await runtime.run_until_idle()

        await queue.record_approval(app_id, ApprovalDecision.APPROVE)
        claimed = await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1")
        assert claimed is not None

        with pytest.raises(TypeError):
            await queue.complete_stage(
                app_id,
                stage=Stage.SUBMISSION,
                next_status=ApplicationStatus.SUBMITTED,
                payload=expected_match,  # type: ignore[arg-type]
            )

        await queue.complete_stage(
            app_id,
            stage=Stage.SUBMISSION,
            next_status=ApplicationStatus.SUBMITTED,
            payload=expected_outcome,
        )

    async with DurableJobQueue(db_path) as reopened:
        final = await reopened.get_application(app_id)

    assert final.get_match_assessment() == expected_match
    assert final.get_tailored_package() == expected_package
    assert final.get_submission_outcome() == expected_outcome
    assert isinstance(final.match_assessment, dict)
    assert isinstance(final.tailored_package, dict)
    assert isinstance(final.submission_outcome, dict)


async def test_serialize_stage_payload_and_complete_stage_reject_malformed_dict_payloads(tmp_path):
    from jobbot.models import serialize_stage_payload

    with pytest.raises(ValueError):
        serialize_stage_payload(Stage.TAILORING, {"cv_pdf": "partial-invalid.pdf"})

    with pytest.raises(ValueError):
        serialize_stage_payload(Stage.MATCHING, {"fit_score": "bad-float"})

    db_path = tmp_path / "jobbot.sqlite3"
    listing = JobListing(
        job_id="gh-bad-dict",
        title="Python Engineer",
        company="Acme",
        apply_url="https://boards.greenhouse.io/acme/jobs/1",
        description="Build tools.",
        posted_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    async with DurableJobQueue(db_path) as queue:
        app = (await queue.enqueue_listing(listing)).application
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.complete_stage(
            app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(Stage.TAILORING, worker_id="t-1")
        with pytest.raises(ValueError):
            await queue.complete_stage(
                app.application_id,
                stage=Stage.TAILORING,
                next_status=ApplicationStatus.AWAITING_APPROVAL,
                payload={"cv_pdf": "missing-required-fields.pdf"},
            )
        reloaded = await queue.get_application(app.application_id)

    assert reloaded.status == ApplicationStatus.TAILORING
    assert reloaded.tailored_package is None



