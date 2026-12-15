import asyncio
from datetime import datetime, timezone

from jobbot.models import Application, ApplicationStatus, ApprovalDecision, JobListing, Stage
from jobbot.queue import DurableJobQueue
from jobbot.runtime import PipelineRuntime, StageResult


def _make_listing(job_id: str = "ashby-42", source: str = "ashby") -> JobListing:
    return JobListing(
        job_id=job_id,
        title="Staff Python Engineer",
        company="LocalTech",
        apply_url=f"https://jobs.ashbyhq.com/localtech/{job_id}",
        description="Build local asyncio tools.",
        posted_at=datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc),
        source=source,
    )


async def test_runtime_hands_off_application_across_stages_to_approval_gate(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    seen_stages: list[tuple[Stage, str]] = []

    async def match_stage(app: Application) -> StageResult:
        seen_stages.append((Stage.MATCHING, app.application_id))
        return StageResult(
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.94},
        )

    async def tailor_stage(app: Application) -> StageResult:
        seen_stages.append((Stage.TAILORING, app.application_id))
        assert app.match_assessment is not None
        assert app.match_assessment["fit_score"] == 0.94
        return StageResult(
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload={
                "resume_pdf_path": "out/cv.pdf",
                "cover_letter_pdf_path": "out/cl.pdf",
                "cover_letter_txt_path": "out/cl.txt",
                "package_json_path": "out/pkg.json",
                "provenance_report": {"passed": True},
            },
        )

    async def submit_stage(app: Application) -> StageResult:
        seen_stages.append((Stage.SUBMISSION, app.application_id))
        return StageResult(
            next_status=ApplicationStatus.SUBMITTED,
            payload={
                "ats_adapter": "ashby",
                "mode": "live",
                "final_url": "https://jobs.ashbyhq.com/localtech/ashby-42",
                "confirmation_text": "sub-1",
            },
        )

    async with DurableJobQueue(db_path) as queue:
        enqueued = await queue.enqueue_listing(_make_listing())
        app_id = enqueued.application.application_id

        runtime = PipelineRuntime(
            queue=queue,
            handlers={
                Stage.MATCHING: match_stage,
                Stage.TAILORING: tailor_stage,
                Stage.SUBMISSION: submit_stage,
            },
        )
        await runtime.run_until_idle()
        paused = await queue.get_application(app_id)

    assert seen_stages == [
        (Stage.MATCHING, app_id),
        (Stage.TAILORING, app_id),
    ]
    assert paused.status == ApplicationStatus.AWAITING_APPROVAL
    assert paused.tailored_package is not None
    assert paused.tailored_package["resume_pdf_path"] == "out/cv.pdf"


async def test_runtime_start_stop_resumes_after_approval_decision(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    awaiting_event = asyncio.Event()
    submitted_event = asyncio.Event()

    async def match_stage(app: Application) -> StageResult:
        return StageResult(next_status=ApplicationStatus.PENDING_TAILORING)

    async def tailor_stage(app: Application) -> StageResult:
        awaiting_event.set()
        return StageResult(next_status=ApplicationStatus.AWAITING_APPROVAL)

    async def submit_stage(app: Application) -> StageResult:
        submitted_event.set()
        return StageResult(
            next_status=ApplicationStatus.SUBMITTED,
            payload={
                "ats_adapter": "ashby",
                "mode": "live",
                "final_url": "https://jobs.ashbyhq.com/localtech/ashby-99",
                "confirmation_text": "conf-99",
            },
        )

    async with DurableJobQueue(db_path) as queue:
        app_id = (await queue.enqueue_listing(_make_listing(job_id="ashby-99"))).application.application_id
        runtime = PipelineRuntime(
            queue=queue,
            handlers={
                Stage.MATCHING: match_stage,
                Stage.TAILORING: tailor_stage,
                Stage.SUBMISSION: submit_stage,
            },
        )
        await runtime.start()
        try:
            await asyncio.wait_for(awaiting_event.wait(), timeout=2.0)
            # Yield briefly so tailor stage completes its DB transition before approval
            for _ in range(50):
                current = await queue.get_application(app_id)
                if current.status == ApplicationStatus.AWAITING_APPROVAL:
                    break
                await asyncio.sleep(0.01)

            assert not submitted_event.is_set()
            await queue.record_approval(app_id, ApprovalDecision.APPROVE)
            await asyncio.wait_for(submitted_event.wait(), timeout=2.0)

            for _ in range(50):
                final = await queue.get_application(app_id)
                if final.status == ApplicationStatus.SUBMITTED:
                    break
                await asyncio.sleep(0.01)
        finally:
            await runtime.stop()

    assert final.status == ApplicationStatus.SUBMITTED
    assert final.submission_outcome is not None
    assert final.submission_outcome["confirmation_text"] == "conf-99"


async def test_runtime_respects_max_claims_and_drains_downstream_stage(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    seen_stages: list[tuple[Stage, str]] = []

    async def match_stage(app: Application) -> StageResult:
        seen_stages.append((Stage.MATCHING, app.listing.job_id))
        return StageResult(
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.91},
        )

    async def tailor_stage(app: Application) -> StageResult:
        seen_stages.append((Stage.TAILORING, app.listing.job_id))
        return StageResult(
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload={
                "resume_pdf_path": f"{app.listing.job_id}.pdf",
                "cover_letter_pdf_path": f"{app.listing.job_id}-cl.pdf",
                "cover_letter_txt_path": f"{app.listing.job_id}-cl.txt",
                "package_json_path": f"{app.listing.job_id}.json",
                "provenance_report": {"passed": True},
            },
        )

    async with DurableJobQueue(db_path) as queue:
        first_id = (await queue.enqueue_listing(_make_listing(job_id="ashby-1"))).application.application_id
        second_id = (await queue.enqueue_listing(_make_listing(job_id="ashby-2"))).application.application_id
        third_id = (await queue.enqueue_listing(_make_listing(job_id="ashby-3"))).application.application_id

        runtime = PipelineRuntime(
            queue=queue,
            handlers={
                Stage.MATCHING: match_stage,
                Stage.TAILORING: tailor_stage,
            },
            max_claims={Stage.MATCHING: 1, Stage.TAILORING: 1},
        )
        await runtime.run_until_idle()

        first = await queue.get_application(first_id)
        second = await queue.get_application(second_id)
        third = await queue.get_application(third_id)

    assert seen_stages == [
        (Stage.MATCHING, "ashby-1"),
        (Stage.TAILORING, "ashby-1"),
    ]
    assert first.status == ApplicationStatus.AWAITING_APPROVAL
    assert second.status == ApplicationStatus.PENDING_MATCHING
    assert third.status == ApplicationStatus.PENDING_MATCHING

    import pytest

    async with DurableJobQueue(db_path) as queue:
        with pytest.raises(ValueError, match="max_claims"):
            PipelineRuntime(
                queue=queue,
                handlers={Stage.MATCHING: match_stage},
                max_claims={Stage.MATCHING: -1},
            )


async def test_runtime_run_until_idle_surfaces_worker_complete_stage_error_without_hanging(
    tmp_path,
) -> None:
    import pytest

    db_path = tmp_path / "jobbot.sqlite3"

    async def bad_match_stage(app: Application) -> StageResult:
        # Invalid transition: Stage.MATCHING cannot transition to SUBMITTED
        # (and before queue enforces it, invalid enum or failing complete_stage via queue)
        return StageResult(next_status=ApplicationStatus.PENDING_TAILORING)

    async with DurableJobQueue(db_path) as queue:
        app_id = (await queue.enqueue_listing(_make_listing(job_id="err-1"))).application.application_id

        original_complete = queue.complete_stage

        async def failing_complete_stage(*args, **kwargs):
            raise RuntimeError("boom during complete_stage")

        queue.complete_stage = failing_complete_stage  # type: ignore[method-assign]
        try:
            runtime = PipelineRuntime(
                queue=queue,
                handlers={Stage.MATCHING: bad_match_stage},
                poll_interval=0.01,
            )
            with pytest.raises(RuntimeError, match="boom during complete_stage"):
                await asyncio.wait_for(runtime.run_until_idle(), timeout=1.0)
        finally:
            queue.complete_stage = original_complete  # type: ignore[method-assign]

        stuck_check = await queue.get_application(app_id)

    assert stuck_check.status == ApplicationStatus.FAILED
    assert "boom during complete_stage" in (stuck_check.error or "")


async def test_runtime_resets_max_claims_on_subsequent_runs(tmp_path) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    processed: list[str] = []

    async def match_stage(app: Application) -> StageResult:
        processed.append(app.listing.job_id)
        return StageResult(next_status=ApplicationStatus.SKIPPED)

    async with DurableJobQueue(db_path) as queue:
        await queue.enqueue_listing(_make_listing(job_id="job-1"))
        await queue.enqueue_listing(_make_listing(job_id="job-2"))

        runtime = PipelineRuntime(
            queue=queue,
            handlers={Stage.MATCHING: match_stage},
            max_claims={Stage.MATCHING: 1},
        )
        await runtime.run_until_idle()
        await runtime.run_until_idle()

    assert processed == ["job-1", "job-2"]


async def test_runtime_idle_polling_backs_off_without_hammering_queue(tmp_path) -> None:
    db_path = tmp_path / "jobbot.sqlite3"
    claim_calls = 0

    async def match_stage(app: Application) -> StageResult:
        return StageResult(next_status=ApplicationStatus.SKIPPED)

    async with DurableJobQueue(db_path) as queue:
        original_claim_next = queue.claim_next

        async def counting_claim_next(*args, **kwargs):
            nonlocal claim_calls
            claim_calls += 1
            return await original_claim_next(*args, **kwargs)

        queue.claim_next = counting_claim_next  # type: ignore[method-assign]
        try:
            runtime = PipelineRuntime(
                queue=queue,
                handlers={Stage.MATCHING: match_stage},
                poll_interval=0.01,
            )
            await runtime.start()
            await asyncio.sleep(0.2)
            await runtime.stop()
        finally:
            queue.claim_next = original_claim_next  # type: ignore[method-assign]

    # Without backoff at 0.01s, 0.2s would make ~20+ claim_next calls; with backoff it is <= 8.
    assert claim_calls <= 8
