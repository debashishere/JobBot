import asyncio
from datetime import datetime, timezone

from jobbot.models import ApplicationStatus, ApprovalDecision, JobListing, Stage
from jobbot.queue import DurableJobQueue


def _make_listing(
    job_id: str = "gh-123",
    source: str = "greenhouse",
    *,
    title: str = "Backend Engineer",
    company: str = "Acme Corp",
) -> JobListing:
    return JobListing(
        job_id=job_id,
        title=title,
        company=company,
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        description="Build local Python asyncio systems.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source=source,
    )


async def test_enqueue_listing_deduplicates_and_creates_retrievable_application(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    listing = _make_listing()

    async with DurableJobQueue(db_path) as queue:
        first = await queue.enqueue_listing(listing)
        duplicate = await queue.enqueue_listing(listing)
        retrieved = await queue.get_application(first.application.application_id)

    assert first.created is True
    assert duplicate.created is False
    assert duplicate.application.application_id == first.application.application_id
    assert retrieved.listing == listing
    assert retrieved.status == ApplicationStatus.PENDING_MATCHING


async def test_concurrent_claim_next_never_double_claims(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        await queue.enqueue_listing(_make_listing(job_id="gh-1"))
        await queue.enqueue_listing(_make_listing(job_id="gh-2"))

        claims = await asyncio.gather(
            queue.claim_next(Stage.MATCHING, worker_id="matcher-1"),
            queue.claim_next(Stage.MATCHING, worker_id="matcher-2"),
            queue.claim_next(Stage.MATCHING, worker_id="matcher-3"),
            queue.claim_next(Stage.MATCHING, worker_id="matcher-4"),
        )

    claimed_apps = [app for app in claims if app is not None]
    assert len(claimed_apps) == 2
    assert {app.listing.job_id for app in claimed_apps} == {"gh-1", "gh-2"}
    assert all(app.status == ApplicationStatus.MATCHING for app in claimed_apps)
    assert all(app.claimed_by in {"matcher-1", "matcher-2", "matcher-3", "matcher-4"} for app in claimed_apps)


async def test_complete_and_fail_stage_persist_across_reconnect(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        matched_res = await queue.enqueue_listing(_make_listing(job_id="gh-10"))
        failed_res = await queue.enqueue_listing(_make_listing(job_id="gh-11"))

        claimed_ok = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert claimed_ok is not None
        await queue.complete_stage(
            claimed_ok.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.91, "missing_must_haves": [], "matching_highlights": ["asyncio"]},
        )

        claimed_err = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert claimed_err is not None
        await queue.fail_stage(
            claimed_err.application_id,
            stage=Stage.MATCHING,
            error="LLM timeout",
        )

    async with DurableJobQueue(db_path) as reopened:
        reloaded_ok = await reopened.get_application(matched_res.application.application_id)
        reloaded_err = await reopened.get_application(failed_res.application.application_id)

    assert reloaded_ok.status == ApplicationStatus.PENDING_TAILORING
    assert reloaded_ok.claimed_by is None
    assert reloaded_ok.match_assessment == {
        "hard_constraint_rejections": [],
        "embedding_similarity": None,
        "top_bullet_ids": [],
        "fit_score": 0.91,
        "missing_must_haves": [],
        "matching_highlights": ["asyncio"],
        "skipped_reason": None,
    }
    assert [e.status for e in reloaded_ok.audit_history] == [
        ApplicationStatus.PENDING_MATCHING,
        ApplicationStatus.MATCHING,
        ApplicationStatus.PENDING_TAILORING,
    ]

    assert reloaded_err.status == ApplicationStatus.FAILED
    assert reloaded_err.error == "LLM timeout"
    assert reloaded_err.audit_history[-1].detail == "LLM timeout"


async def test_approval_gate_blocks_submission_until_approved_or_skipped(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app_approve = (await queue.enqueue_listing(_make_listing(job_id="gh-approve"))).application
        app_skip = (await queue.enqueue_listing(_make_listing(job_id="gh-skip"))).application

        for app_id in (app_approve.application_id, app_skip.application_id):
            await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
            await queue.complete_stage(
                app_id,
                stage=Stage.MATCHING,
                next_status=ApplicationStatus.PENDING_TAILORING,
            )
            await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
            await queue.complete_stage(
                app_id,
                stage=Stage.TAILORING,
                next_status=ApplicationStatus.AWAITING_APPROVAL,
                payload={
                    "resume_pdf_path": f"{app_id}.pdf",
                    "cover_letter_pdf_path": f"{app_id}-cl.pdf",
                    "cover_letter_txt_path": f"{app_id}-cl.txt",
                    "package_json_path": f"{app_id}.json",
                    "provenance_report": {"passed": True},
                },
            )

        assert await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1") is None

        approved = await queue.record_approval(app_approve.application_id, ApprovalDecision.APPROVE)
        skipped = await queue.record_approval(app_skip.application_id, ApprovalDecision.SKIP)
        claimed_for_submit = await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1")
        none_remaining = await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1")

    assert approved.status == ApplicationStatus.PENDING_SUBMISSION
    assert approved.approval_decision == ApprovalDecision.APPROVE
    assert skipped.status == ApplicationStatus.SKIPPED
    assert skipped.approval_decision == ApprovalDecision.SKIP
    assert claimed_for_submit is not None
    assert claimed_for_submit.application_id == app_approve.application_id
    assert none_remaining is None


async def test_enqueue_listing_persists_optional_metadata_losslessly(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    bare_listing = _make_listing(job_id="gh-bare")
    assert bare_listing.location is None
    assert bare_listing.work_mode is None
    assert bare_listing.salary_min is None
    assert bare_listing.salary_max is None
    assert bare_listing.currency is None

    rich_listing = JobListing(
        job_id="gh-rich",
        title="Staff Python Engineer",
        company="Acme Corp",
        apply_url="https://boards.greenhouse.io/acme/jobs/456",
        description="Build local asyncio systems.",
        posted_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
        source="greenhouse",
        location="San Francisco, CA",
        work_mode="hybrid",
        salary_min=190000,
        salary_max=235000,
        currency="USD",
    )

    async with DurableJobQueue(db_path) as queue:
        bare_app = (await queue.enqueue_listing(bare_listing)).application
        rich_app = (await queue.enqueue_listing(rich_listing)).application

    async with DurableJobQueue(db_path) as reopened:
        reloaded_bare = await reopened.get_application(bare_app.application_id)
        reloaded_rich = await reopened.get_application(rich_app.application_id)

    assert reloaded_bare.listing == bare_listing
    assert reloaded_rich.listing == rich_listing
    assert reloaded_rich.listing.location == "San Francisco, CA"
    assert reloaded_rich.listing.work_mode == "hybrid"
    assert reloaded_rich.listing.salary_min == 190000
    assert reloaded_rich.listing.salary_max == 235000
    assert reloaded_rich.listing.currency == "USD"


async def test_enqueue_listing_deduplicates_across_sources_by_normalized_apply_url(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    gh_listing = JobListing(
        job_id="gh-123",
        title="Backend Engineer",
        company="Acme Corp",
        apply_url="https://www.boards.greenhouse.io/acme/jobs/123/?gh_src=abc&utm_source=board#apply",
        description="Build local Python asyncio systems.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="greenhouse",
    )
    rss_listing = JobListing(
        job_id="rss-999",
        title="Backend Engineer (Python)",
        company="Acme",
        apply_url="http://boards.greenhouse.io/acme/jobs/123?ref=rss",
        description="Same role syndicated via RSS feed.",
        posted_at=datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc),
        source="rss",
    )

    assert gh_listing.canonical_key == "url:boards.greenhouse.io/acme/jobs/123"
    assert rss_listing.canonical_key == gh_listing.canonical_key

    async with DurableJobQueue(db_path) as queue:
        first = await queue.enqueue_listing(gh_listing)
        second = await queue.enqueue_listing(rss_listing)

    assert first.created is True
    assert second.created is False
    assert second.application.application_id == first.application.application_id
    assert second.application.listing.source == "greenhouse"


async def test_enqueue_listing_deduplicates_by_normalized_company_and_title_fallback(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    listing_a = JobListing(
        job_id="rss-1",
        title="Senior   Backend-Engineer!",
        company="  Acme, Corp. ",
        apply_url="",
        description="Python backend role.",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        source="rss",
    )
    listing_b = JobListing(
        job_id="jobspy-42",
        title="senior backend engineer",
        company="acme corp",
        apply_url="   ",
        description="Same role without apply URL.",
        posted_at=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc),
        source="jobspy",
    )

    assert listing_a.canonical_key == "role:acme corp::senior backend engineer"
    assert listing_b.canonical_key == listing_a.canonical_key

    async with DurableJobQueue(db_path) as queue:
        first = await queue.enqueue_listing(listing_a)
        second = await queue.enqueue_listing(listing_b)

    assert first.created is True
    assert second.created is False
    assert second.application.application_id == first.application.application_id


async def test_list_applications_filters_by_status_in_deterministic_order(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app_1 = (await queue.enqueue_listing(_make_listing(job_id="gh-1"))).application
        app_2 = (await queue.enqueue_listing(_make_listing(job_id="gh-2"))).application
        app_3 = (await queue.enqueue_listing(_make_listing(job_id="gh-3"))).application
        app_4 = (await queue.enqueue_listing(_make_listing(job_id="gh-4"))).application

        # Advance app_1 -> AWAITING_APPROVAL, app_2 -> SKIPPED, app_3 -> AWAITING_APPROVAL; leave app_4 PENDING_MATCHING
        for app_id, next_final in (
            (app_1.application_id, ApplicationStatus.AWAITING_APPROVAL),
            (app_2.application_id, ApplicationStatus.SKIPPED),
            (app_3.application_id, ApplicationStatus.AWAITING_APPROVAL),
        ):
            claimed = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
            assert claimed is not None and claimed.application_id == app_id
            if next_final == ApplicationStatus.SKIPPED:
                await queue.complete_stage(app_id, stage=Stage.MATCHING, next_status=ApplicationStatus.SKIPPED)
            else:
                await queue.complete_stage(
                    app_id, stage=Stage.MATCHING, next_status=ApplicationStatus.PENDING_TAILORING
                )
                await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
                await queue.complete_stage(
                    app_id, stage=Stage.TAILORING, next_status=ApplicationStatus.AWAITING_APPROVAL
                )

        all_apps = await queue.list_applications()
        awaiting = await queue.list_applications(ApplicationStatus.AWAITING_APPROVAL)
        multi = await queue.list_applications([ApplicationStatus.SKIPPED, ApplicationStatus.PENDING_MATCHING])
        empty = await queue.list_applications([])
        limited = await queue.list_applications(limit=2)

    assert [a.listing.job_id for a in all_apps] == ["gh-1", "gh-2", "gh-3", "gh-4"]
    assert [a.listing.job_id for a in awaiting] == ["gh-1", "gh-3"]
    assert [a.listing.job_id for a in multi] == ["gh-2", "gh-4"]
    assert empty == []
    assert [a.listing.job_id for a in limited] == ["gh-1", "gh-2"]


async def test_startup_crash_recovery_requeues_matching_and_tailoring_but_never_submission(tmp_path):
    from jobbot.models import AuditEvent

    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        submit_app = (await queue.enqueue_listing(_make_listing(job_id="gh-submit"))).application
        tailor_app = (await queue.enqueue_listing(_make_listing(job_id="gh-tailor"))).application
        match_app = (await queue.enqueue_listing(_make_listing(job_id="gh-match"))).application

        # Advance submit_app -> SUBMISSION and tailor_app -> TAILORING; leave match_app -> MATCHING
        for app_id in (submit_app.application_id, tailor_app.application_id):
            claimed = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
            assert claimed is not None and claimed.application_id == app_id
            await queue.complete_stage(
                app_id, stage=Stage.MATCHING, next_status=ApplicationStatus.PENDING_TAILORING
            )

        claimed_submit = await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
        assert claimed_submit is not None and claimed_submit.application_id == submit_app.application_id
        await queue.complete_stage(
            submit_app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
        )
        await queue.record_approval(submit_app.application_id, ApprovalDecision.APPROVE)

        # Now leave one active in each of MATCHING, TAILORING, SUBMISSION before closing (crash)
        c_match = await queue.claim_next(Stage.MATCHING, worker_id="matcher-crashed")
        c_tailor = await queue.claim_next(Stage.TAILORING, worker_id="tailor-crashed")
        c_submit = await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-crashed")
        assert c_match is not None and c_match.application_id == match_app.application_id
        assert c_tailor is not None and c_tailor.application_id == tailor_app.application_id
        assert c_submit is not None and c_submit.application_id == submit_app.application_id

    # Reopen with automatic startup recovery disabled -> explicit recover_stale_claims() works
    reopened_manual = DurableJobQueue(db_path)
    await reopened_manual.open(recover_stale=False)
    try:
        before_recovery = await reopened_manual.get_application(match_app.application_id)
        assert before_recovery.status == ApplicationStatus.MATCHING
        recovered = await reopened_manual.recover_stale_claims()
    finally:
        await reopened_manual.close()

    assert [app.application_id for app in recovered] == [
        tailor_app.application_id,
        match_app.application_id,
    ]

    # Re-claim MATCHING & TAILORING, crash again, and verify default open() recovers automatically
    async with DurableJobQueue(db_path) as queue2:
        assert (await queue2.claim_next(Stage.MATCHING, worker_id="matcher-2")) is not None
        assert (await queue2.claim_next(Stage.TAILORING, worker_id="tailor-2")) is not None

    async with DurableJobQueue(db_path) as reopened_auto:
        final_match = await reopened_auto.get_application(match_app.application_id)
        final_tailor = await reopened_auto.get_application(tailor_app.application_id)
        final_submit = await reopened_auto.get_application(submit_app.application_id)

    assert final_match.status == ApplicationStatus.PENDING_MATCHING
    assert final_match.claimed_by is None
    assert final_match.audit_history[-1] == AuditEvent(
        stage=Stage.MATCHING,
        status=ApplicationStatus.PENDING_MATCHING,
        detail="Recovered stale claim on startup",
    )

    assert final_tailor.status == ApplicationStatus.PENDING_TAILORING
    assert final_tailor.claimed_by is None
    assert final_tailor.audit_history[-1] == AuditEvent(
        stage=Stage.TAILORING,
        status=ApplicationStatus.PENDING_TAILORING,
        detail="Recovered stale claim on startup",
    )

    assert final_submit.status == ApplicationStatus.SUBMISSION
    assert final_submit.claimed_by == "submitter-crashed"
    assert final_submit.audit_history[-1] == AuditEvent(
        stage=Stage.SUBMISSION,
        status=ApplicationStatus.SUBMISSION,
        detail="submitter-crashed",
    )


async def test_open_migrates_legacy_sqlite_database_without_data_loss(tmp_path):
    import sqlite3

    db_path = tmp_path / "legacy_jobbot.sqlite3"
    conn = sqlite3.connect(db_path)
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
    conn.execute(
        """
        INSERT INTO applications (
            application_id, source, job_id, title, company,
            apply_url, description, posted_at, status, match_assessment
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "legacy-app-1",
            "greenhouse",
            "gh-legacy",
            "Platform Engineer",
            "Legacy Corp",
            "https://boards.greenhouse.io/legacy/jobs/77",
            "Maintain local queues.",
            "2026-12-01T12:00:00+00:00",
            "pending_tailoring",
            '{"fit_score": 0.88}',
        ),
    )
    conn.execute(
        """
        INSERT INTO audit_events (application_id, stage, status, detail)
        VALUES (?, ?, ?, ?)
        """,
        ("legacy-app-1", "matching", "pending_tailoring", None),
    )
    conn.commit()
    conn.close()

    async with DurableJobQueue(db_path) as queue:
        migrated = await queue.get_application("legacy-app-1")
        dedup_res = await queue.enqueue_listing(
            JobListing(
                job_id="rss-77",
                title="Platform Engineer",
                company="Legacy Corp",
                apply_url="https://www.boards.greenhouse.io/legacy/jobs/77/?utm_source=rss",
                description="Syndicated posting.",
                posted_at=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
                source="rss",
            )
        )
        new_res = await queue.enqueue_listing(
            JobListing(
                job_id="ashby-88",
                title="Staff Engineer",
                company="NewCo",
                apply_url="https://jobs.ashbyhq.com/newco/88",
                description="New role.",
                posted_at=datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc),
                source="ashby",
                location="Remote",
                work_mode="remote",
                salary_min=180000,
                salary_max=220000,
                currency="USD",
            )
        )

    assert migrated.listing.title == "Platform Engineer"
    assert migrated.listing.location is None
    assert migrated.listing.canonical_key == "url:boards.greenhouse.io/legacy/jobs/77"
    assert migrated.match_assessment == {"fit_score": 0.88}
    assert len(migrated.audit_history) == 1
    assert dedup_res.created is False
    assert dedup_res.application.application_id == "legacy-app-1"
    assert new_res.created is True
    assert new_res.application.listing.location == "Remote"


async def test_requeue_application_recovers_failed_and_stale_submission_preserving_payloads(tmp_path):
    from jobbot.models import AuditEvent

    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        failed_app = (await queue.enqueue_listing(_make_listing(job_id="gh-fail"))).application
        stale_sub_app = (await queue.enqueue_listing(_make_listing(job_id="gh-sub"))).application

        # Advance failed_app through MATCHING -> PENDING_TAILORING, then fail TAILORING
        c1 = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert c1 is not None and c1.application_id == failed_app.application_id
        await queue.complete_stage(
            failed_app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.9},
        )
        c1_tailor = await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
        assert c1_tailor is not None
        await queue.fail_stage(
            failed_app.application_id,
            stage=Stage.TAILORING,
            error="Transient LLM timeout",
        )

        # Advance stale_sub_app to active SUBMISSION and leave claimed on close (crash)
        c2 = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert c2 is not None and c2.application_id == stale_sub_app.application_id
        await queue.complete_stage(
            stale_sub_app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.95},
        )
        c2_tailor = await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
        assert c2_tailor is not None
        await queue.complete_stage(
            stale_sub_app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload={
                "resume_pdf_path": "resume.pdf",
                "cover_letter_pdf_path": "cover.pdf",
                "cover_letter_txt_path": "cover.txt",
                "package_json_path": "package.json",
                "provenance_report": {"passed": True},
            },
        )
        await queue.record_approval(stale_sub_app.application_id, ApprovalDecision.APPROVE)
        c2_sub = await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-crashed")
        assert c2_sub is not None

    # Reopen with default startup recovery: neither FAILED nor SUBMISSION is auto-requeued (ADR 0005)
    async with DurableJobQueue(db_path) as reopened:
        before_fail = await reopened.get_application(failed_app.application_id)
        before_sub = await reopened.get_application(stale_sub_app.application_id)
        assert before_fail.status == ApplicationStatus.FAILED
        assert before_sub.status == ApplicationStatus.SUBMISSION
        assert before_sub.claimed_by == "submitter-crashed"

        requeued_fail = await reopened.requeue_application(
            failed_app.application_id,
            ApplicationStatus.PENDING_TAILORING,
            "Retry after provider recovery",
        )
        requeued_sub = await reopened.requeue_application(
            stale_sub_app.application_id,
            ApplicationStatus.PENDING_SUBMISSION,
            "Verified no ATS submission occurred",
        )

    async with DurableJobQueue(db_path) as final_queue:
        persisted_fail = await final_queue.get_application(failed_app.application_id)
        persisted_sub = await final_queue.get_application(stale_sub_app.application_id)

    assert requeued_fail == persisted_fail
    assert persisted_fail.status == ApplicationStatus.PENDING_TAILORING
    assert persisted_fail.claimed_by is None
    assert persisted_fail.error is None
    assert persisted_fail.match_assessment is not None
    assert persisted_fail.match_assessment["fit_score"] == 0.9
    assert persisted_fail.audit_history[-1] == AuditEvent(
        stage=None,
        status=ApplicationStatus.PENDING_TAILORING,
        detail="Retry after provider recovery",
    )

    assert requeued_sub == persisted_sub
    assert persisted_sub.status == ApplicationStatus.PENDING_SUBMISSION
    assert persisted_sub.claimed_by is None
    assert persisted_sub.error is None
    assert persisted_sub.match_assessment is not None
    assert persisted_sub.match_assessment["fit_score"] == 0.95
    assert persisted_sub.tailored_package is not None
    assert persisted_sub.tailored_package["resume_pdf_path"] == "resume.pdf"
    assert persisted_sub.approval_decision == ApprovalDecision.APPROVE
    assert persisted_sub.audit_history[-1] == AuditEvent(
        stage=None,
        status=ApplicationStatus.PENDING_SUBMISSION,
        detail="Verified no ATS submission occurred",
    )


async def test_requeue_application_rejects_unknown_id_disallowed_sources_and_non_pending_targets(
    tmp_path,
):
    import pytest

    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        pending_app = (await queue.enqueue_listing(_make_listing(job_id="gh-pending"))).application
        failed_app = (await queue.enqueue_listing(_make_listing(job_id="gh-failed"))).application
        submitted_app = (await queue.enqueue_listing(_make_listing(job_id="gh-submitted"))).application

        # Fail failed_app
        c_fail = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert c_fail is not None and c_fail.application_id == pending_app.application_id
        # Wait: pending_app was claimed first, so advance pending_app -> MATCHING (leave active),
        # then claim failed_app and fail it, then advance submitted_app -> SUBMITTED
        c2 = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert c2 is not None and c2.application_id == failed_app.application_id
        await queue.fail_stage(failed_app.application_id, Stage.MATCHING, error="boom")

        c3 = await queue.claim_next(Stage.MATCHING, worker_id="matcher-1")
        assert c3 is not None and c3.application_id == submitted_app.application_id
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(Stage.TAILORING, worker_id="tailor-1")
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
        )
        await queue.record_approval(submitted_app.application_id, ApprovalDecision.APPROVE)
        await queue.claim_next(Stage.SUBMISSION, worker_id="submitter-1")
        await queue.complete_stage(
            submitted_app.application_id,
            stage=Stage.SUBMISSION,
            next_status=ApplicationStatus.SUBMITTED,
        )

        with pytest.raises(KeyError, match="missing-id"):
            await queue.requeue_application("missing-id", ApplicationStatus.PENDING_MATCHING)

        for disallowed_app_id in (pending_app.application_id, submitted_app.application_id):
            with pytest.raises(ValueError, match="Only FAILED or SUBMISSION"):
                await queue.requeue_application(
                    disallowed_app_id,
                    ApplicationStatus.PENDING_MATCHING,
                )

        for bad_target in (
            ApplicationStatus.MATCHING,
            ApplicationStatus.TAILORING,
            ApplicationStatus.SUBMISSION,
            ApplicationStatus.AWAITING_APPROVAL,
            ApplicationStatus.SUBMITTED,
            ApplicationStatus.SKIPPED,
            ApplicationStatus.FAILED,
        ):
            with pytest.raises(ValueError, match="target_status"):
                await queue.requeue_application(failed_app.application_id, bad_target)

        still_failed = await queue.get_application(failed_app.application_id)
        assert still_failed.status == ApplicationStatus.FAILED
        assert still_failed.error == "boom"


async def test_audit_events_persist_utc_created_at_with_compare_false_and_legacy_migration(
    tmp_path,
):
    import sqlite3
    from jobbot.models import AuditEvent

    # 1. Fresh DB persists UTC created_at across transitions while keeping compare=False equality
    db_path = tmp_path / "fresh.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app = (await queue.enqueue_listing(_make_listing(job_id="gh-ts"))).application
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        persisted = await queue.get_application(app.application_id)

    assert len(persisted.audit_history) == 2
    for event in persisted.audit_history:
        assert event.created_at is not None
        assert event.created_at.tzinfo == timezone.utc
    assert persisted.audit_history[0] == AuditEvent(
        stage=None,
        status=ApplicationStatus.PENDING_MATCHING,
        detail=None,
    )
    assert persisted.audit_history[1] == AuditEvent(
        stage=Stage.MATCHING,
        status=ApplicationStatus.MATCHING,
        detail="m-1",
    )

    # 2. Legacy DB without audit_events.created_at migrates cleanly
    legacy_path = tmp_path / "legacy_audit.sqlite3"
    conn = sqlite3.connect(legacy_path)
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
    conn.execute(
        """
        INSERT INTO applications (
            application_id, source, job_id, title, company,
            apply_url, description, posted_at, canonical_key, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "legacy-1",
            "greenhouse",
            "gh-1",
            "Backend Engineer",
            "Acme",
            "https://boards.greenhouse.io/acme/jobs/1",
            "Build queues.",
            "2026-12-01T12:00:00+00:00",
            "url:boards.greenhouse.io/acme/jobs/1",
            "pending_matching",
        ),
    )
    conn.execute(
        "INSERT INTO audit_events (application_id, stage, status, detail) VALUES (?, ?, ?, ?)",
        ("legacy-1", None, "pending_matching", None),
    )
    conn.commit()
    conn.close()

    async with DurableJobQueue(legacy_path) as migrated_queue:
        claimed = await migrated_queue.claim_next(Stage.MATCHING, worker_id="m-migrated")
        assert claimed is not None

    assert len(claimed.audit_history) == 2
    assert claimed.audit_history[0].created_at is None
    assert claimed.audit_history[1].created_at is not None
    assert claimed.audit_history[1].created_at.tzinfo == timezone.utc


async def test_count_by_status_returns_zero_initialized_sql_counts(tmp_path):
    db_path = tmp_path / "counts.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        empty_counts = await queue.count_by_status()
        assert empty_counts == {member: 0 for member in ApplicationStatus}

        app_pending = (await queue.enqueue_listing(_make_listing(job_id="gh-1"))).application
        app_failed = (await queue.enqueue_listing(_make_listing(job_id="gh-2"))).application
        app_skipped = (await queue.enqueue_listing(_make_listing(job_id="gh-3"))).application
        app_active = (await queue.enqueue_listing(_make_listing(job_id="gh-4"))).application
        assert app_pending.status == ApplicationStatus.PENDING_MATCHING

        await queue.claim_next(Stage.MATCHING, worker_id="w-1")  # app_pending -> MATCHING
        await queue.complete_stage(
            app_pending.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        await queue.claim_next(Stage.MATCHING, worker_id="w-1")  # app_failed
        await queue.fail_stage(app_failed.application_id, Stage.MATCHING, error="boom")

        await queue.claim_next(Stage.MATCHING, worker_id="w-1")  # app_skipped
        await queue.complete_stage(
            app_skipped.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.SKIPPED,
        )

        await queue.claim_next(Stage.MATCHING, worker_id="w-1")  # app_active stays MATCHING
        counts = await queue.count_by_status()

    assert counts == {
        ApplicationStatus.PENDING_MATCHING: 0,
        ApplicationStatus.MATCHING: 1,
        ApplicationStatus.PENDING_TAILORING: 1,
        ApplicationStatus.TAILORING: 0,
        ApplicationStatus.AWAITING_APPROVAL: 0,
        ApplicationStatus.PENDING_SUBMISSION: 0,
        ApplicationStatus.SUBMISSION: 0,
        ApplicationStatus.SUBMITTED: 0,
        ApplicationStatus.SKIPPED: 1,
        ApplicationStatus.FAILED: 1,
    }


async def test_query_applications_filters_searches_and_paginates_in_sql(tmp_path):
    import pytest
    from jobbot.models import ApplicationPage

    db_path = tmp_path / "query.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app1 = (
            await queue.enqueue_listing(
                _make_listing(
                    job_id="gh-1",
                    title="Senior Python Engineer",
                    company="Acme Corp",
                    source="greenhouse",
                )
            )
        ).application
        app2 = (
            await queue.enqueue_listing(
                _make_listing(
                    job_id="lev-2",
                    title="100% Backend_Platform Engineer",
                    company="Northwind Labs",
                    source="lever",
                )
            )
        ).application
        app3 = (
            await queue.enqueue_listing(
                _make_listing(
                    job_id="gh-3",
                    title="Staff Backend Engineer",
                    company="Acme Cloud",
                    source="greenhouse",
                )
            )
        ).application
        app4 = (
            await queue.enqueue_listing(
                _make_listing(
                    job_id="ash-4",
                    title="Frontend Designer",
                    company="Acme Corp",
                    source="ashby",
                )
            )
        ).application

        # Move app1 & app3 to PENDING_TAILORING, app2 to FAILED, app4 stays PENDING_MATCHING
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.complete_stage(
            app1.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING
        )
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.fail_stage(app2.application_id, Stage.MATCHING, error="boom")
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.complete_stage(
            app3.application_id, Stage.MATCHING, ApplicationStatus.PENDING_TAILORING
        )

        # Unfiltered pagination
        page1 = await queue.query_applications(limit=2, offset=0)
        page2 = await queue.query_applications(limit=2, offset=2)
        assert isinstance(page1, ApplicationPage)
        assert page1.total == 4
        assert page1.limit == 2
        assert page1.offset == 0
        assert [item.application_id for item in page1.items] == [
            app1.application_id,
            app2.application_id,
        ]
        assert page2.total == 4
        assert [item.application_id for item in page2.items] == [
            app3.application_id,
            app4.application_id,
        ]

        # Single status and iterable status filters + empty status iterable
        single_status = await queue.query_applications(status=ApplicationStatus.FAILED)
        assert single_status.total == 1
        assert [item.application_id for item in single_status.items] == [app2.application_id]

        multi_status = await queue.query_applications(
            status=(ApplicationStatus.PENDING_TAILORING, ApplicationStatus.PENDING_MATCHING),
            limit=1,
            offset=1,
        )
        assert multi_status.total == 3
        assert [item.application_id for item in multi_status.items] == [app3.application_id]

        empty_status = await queue.query_applications(status=[])
        assert empty_status == ApplicationPage(items=(), total=0, limit=100, offset=0)

        # Source + case-insensitive q across title, company, and application_id
        by_source_and_company = await queue.query_applications(
            source="greenhouse",
            q="acme",
        )
        assert by_source_and_company.total == 2
        assert [item.application_id for item in by_source_and_company.items] == [
            app1.application_id,
            app3.application_id,
        ]

        by_app_id = await queue.query_applications(q=app4.application_id[:8].upper())
        assert by_app_id.total == 1
        assert [item.application_id for item in by_app_id.items] == [app4.application_id]

        # Literal SQL wildcard characters in q should not match unrelated rows
        literal_percent = await queue.query_applications(q="100%")
        assert literal_percent.total == 1
        assert [item.application_id for item in literal_percent.items] == [app2.application_id]

        literal_underscore = await queue.query_applications(q="backend_platform")
        assert literal_underscore.total == 1
        assert [item.application_id for item in literal_underscore.items] == [app2.application_id]

        with pytest.raises(ValueError, match="limit"):
            await queue.query_applications(limit=0)
        with pytest.raises(ValueError, match="offset"):
            await queue.query_applications(offset=-1)


async def test_transition_listeners_emit_outside_lock_across_all_lifecycle_transitions(
    tmp_path,
):
    from jobbot.models import QueueTransitionEvent

    db_path = tmp_path / "events.sqlite3"
    sync_events: list[QueueTransitionEvent] = []
    async_checks: list[tuple[str, int]] = []

    def sync_listener(event: QueueTransitionEvent) -> None:
        sync_events.append(event)

    def broken_listener(event: QueueTransitionEvent) -> None:
        raise RuntimeError("subscriber failed")

    async with DurableJobQueue(db_path) as queue:
        async def async_listener(event: QueueTransitionEvent) -> None:
            # Must not deadlock on queue._lock when querying inside listener
            fetched = await queue.get_application(event.application_id)
            counts = await queue.count_by_status()
            async_checks.append((fetched.status.value, sum(counts.values())))

        queue.add_transition_listener(broken_listener)
        queue.add_transition_listener(sync_listener)
        queue.add_transition_listener(async_listener)

        # 1. Enqueue (created=True emits; duplicate created=False does not)
        listing = _make_listing(job_id="gh-1")
        created = (await queue.enqueue_listing(listing)).application
        await queue.enqueue_listing(listing)

        # 2. Claim (success emits; empty claim does not)
        claimed = await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        assert claimed is not None
        assert await queue.claim_next(Stage.MATCHING, worker_id="m-2") is None

        # 3. Complete MATCHING -> PENDING_TAILORING
        await queue.complete_stage(
            created.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )

        # 4. Claim & complete TAILORING -> AWAITING_APPROVAL
        await queue.claim_next(Stage.TAILORING, worker_id="t-1")
        await queue.complete_stage(
            created.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            detail="tailored",
        )

        # 5. Approval -> PENDING_SUBMISSION
        await queue.record_approval(created.application_id, ApprovalDecision.APPROVE)

        # 6. Claim & fail SUBMISSION -> FAILED
        await queue.claim_next(Stage.SUBMISSION, worker_id="s-1")
        await queue.fail_stage(created.application_id, Stage.SUBMISSION, error="ats 502")

        # 7. Requeue FAILED -> PENDING_MATCHING
        await queue.requeue_application(
            created.application_id,
            ApplicationStatus.PENDING_MATCHING,
            detail="manual retry",
        )

        # 8. Claim MATCHING and leave stale, then recover_stale_claims()
        await queue.claim_next(Stage.MATCHING, worker_id="crashed-worker")
        recovered = await queue.recover_stale_claims(detail="manual recover")
        assert len(recovered) == 1

        # Remove listeners and confirm no further notifications
        queue.remove_transition_listener(sync_listener)
        queue.remove_transition_listener(sync_listener)  # idempotent removal
        queue.remove_transition_listener(async_listener)
        queue.remove_transition_listener(broken_listener)
        await queue.claim_next(Stage.MATCHING, worker_id="m-after-remove")

    assert [(e.stage, e.status, e.detail) for e in sync_events] == [
        (None, ApplicationStatus.PENDING_MATCHING, None),
        (Stage.MATCHING, ApplicationStatus.MATCHING, "m-1"),
        (Stage.MATCHING, ApplicationStatus.PENDING_TAILORING, None),
        (Stage.TAILORING, ApplicationStatus.TAILORING, "t-1"),
        (Stage.TAILORING, ApplicationStatus.AWAITING_APPROVAL, "tailored"),
        (None, ApplicationStatus.PENDING_SUBMISSION, "approve"),
        (Stage.SUBMISSION, ApplicationStatus.SUBMISSION, "s-1"),
        (Stage.SUBMISSION, ApplicationStatus.FAILED, "ats 502"),
        (None, ApplicationStatus.PENDING_MATCHING, "manual retry"),
        (Stage.MATCHING, ApplicationStatus.MATCHING, "crashed-worker"),
        (Stage.MATCHING, ApplicationStatus.PENDING_MATCHING, "manual recover"),
    ]
    assert all(e.application_id == created.application_id for e in sync_events)
    assert all(e.application is not None for e in sync_events)
    assert all(e.created_at is not None for e in sync_events)
    assert len(async_checks) == len(sync_events)

    # Also verify open(recover_stale=True) notifies pre-registered listeners outside lock
    reopen_events: list[QueueTransitionEvent] = []
    reopened_queue = DurableJobQueue(db_path)
    reopened_queue.add_transition_listener(reopen_events.append)
    await reopened_queue.open(recover_stale=True)
    await reopened_queue.close()

    assert [(e.stage, e.status, e.detail) for e in reopen_events] == [
        (Stage.MATCHING, ApplicationStatus.PENDING_MATCHING, "Recovered stale claim on startup"),
    ]


async def test_complete_stage_validates_transitions_and_clears_error(tmp_path):
    import pytest

    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app = (await queue.enqueue_listing(_make_listing(job_id="gh-transition"))).application
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")

        # Invalid transition: MATCHING cannot jump directly to SUBMITTED or PENDING_SUBMISSION
        with pytest.raises(ValueError, match="transition"):
            await queue.complete_stage(
                app.application_id,
                stage=Stage.MATCHING,
                next_status=ApplicationStatus.SUBMITTED,
            )

        still_matching = await queue.get_application(app.application_id)
        assert still_matching.status == ApplicationStatus.MATCHING

        # Simulate stale error on row, then complete cleanly -> error cleared
        queue._conn.execute(  # type: ignore[union-attr]
            "UPDATE applications SET error = ? WHERE application_id = ?",
            ("old transient error", app.application_id),
        )
        queue._conn.commit()  # type: ignore[union-attr]
        completed = await queue.complete_stage(
            app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
        )
        assert completed.error is None


async def test_requeue_application_clears_stale_fields_on_backward_requeue(tmp_path):
    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        app = (await queue.enqueue_listing(_make_listing(job_id="gh-backwards"))).application
        await queue.claim_next(Stage.MATCHING, worker_id="m-1")
        await queue.complete_stage(
            app.application_id,
            stage=Stage.MATCHING,
            next_status=ApplicationStatus.PENDING_TAILORING,
            payload={"fit_score": 0.92},
        )
        await queue.claim_next(Stage.TAILORING, worker_id="t-1")
        await queue.complete_stage(
            app.application_id,
            stage=Stage.TAILORING,
            next_status=ApplicationStatus.AWAITING_APPROVAL,
            payload={
                "resume_pdf_path": "resume.pdf",
                "cover_letter_pdf_path": "cover.pdf",
                "cover_letter_txt_path": "cover.txt",
                "package_json_path": "package.json",
                "provenance_report": {"passed": True},
            },
        )
        await queue.record_approval(app.application_id, ApprovalDecision.APPROVE)
        await queue.claim_next(Stage.SUBMISSION, worker_id="s-1")
        await queue.fail_stage(app.application_id, stage=Stage.SUBMISSION, error="portal 500")

        # Requeue backward to PENDING_TAILORING: keeps match_assessment, clears tailoring & approval
        to_tailor = await queue.requeue_application(
            app.application_id,
            ApplicationStatus.PENDING_TAILORING,
            detail="re-tailor",
        )
        assert to_tailor.match_assessment is not None
        assert to_tailor.tailored_package is None
        assert to_tailor.approval_decision is None
        assert to_tailor.submission_outcome is None

        # Fail again and requeue backward to PENDING_MATCHING: clears match_assessment too
        await queue.claim_next(Stage.TAILORING, worker_id="t-2")
        await queue.fail_stage(app.application_id, stage=Stage.TAILORING, error="tailor boom")
        to_match = await queue.requeue_application(
            app.application_id,
            ApplicationStatus.PENDING_MATCHING,
            detail="re-match",
        )
        assert to_match.match_assessment is None
        assert to_match.tailored_package is None
        assert to_match.approval_decision is None
        assert to_match.submission_outcome is None


async def test_queue_creates_indexes_and_batch_loads_audit_events(tmp_path):
    import sqlite3

    db_path = tmp_path / "jobbot.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        for idx in range(10):
            await queue.enqueue_listing(_make_listing(job_id=f"gh-batch-{idx}"))

        assert queue._conn is not None
        index_names = {
            row["name"]
            for row in queue._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_applications_status" in index_names
        assert "idx_audit_events_application_id" in index_names

        executed_sql: list[str] = []
        queue._conn.set_trace_callback(executed_sql.append)
        try:
            listed = await queue.list_applications()
            page = await queue.query_applications(limit=10)
        finally:
            queue._conn.set_trace_callback(None)

    assert len(listed) == 10
    assert page.total == 10
    audit_queries_list = [s for s in executed_sql if "audit_events" in s]
    # 1 query for list_applications + 1 query for query_applications (not 20)
    assert len(audit_queries_list) <= 2


async def test_non_ascii_listings_without_http_url_do_not_collide_on_canonical_key(tmp_path):
    listing_ja = JobListing(
        job_id="nonascii-1",
        title="バックエンドエンジニア",
        company="株式会社テスト",
        apply_url="mailto:jobs@example.jp",
        description="Python",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="rss",
    )
    listing_ru = JobListing(
        job_id="nonascii-2",
        title="Разработчик Python",
        company="Тест",
        apply_url="mailto:jobs@example.ru",
        description="Python",
        posted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
        source="rss",
    )

    assert listing_ja.canonical_key != "role:::"
    assert listing_ru.canonical_key != "role:::"
    assert listing_ja.canonical_key != listing_ru.canonical_key

    async with DurableJobQueue(tmp_path / "nonascii.sqlite3") as queue:
        res1 = await queue.enqueue_listing(listing_ja)
        res2 = await queue.enqueue_listing(listing_ru)

    assert res1.created is True
    assert res2.created is True
