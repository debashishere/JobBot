# 02: Cross-source dedup, listing metadata & safe queue crash-recovery

**What to build:** Extend `Job Listing` with optional structured posting metadata (`location`, `work_mode`, `salary_min`, `salary_max`, `currency`) and add cross-source `canonical_key` deduplication, status-filtered listing queries, and crash-safe startup recovery to the `Durable Job Queue`.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `Job Listing` supports optional `location`, `work_mode`, `salary_min`, `salary_max`, and `currency` fields, persisted and reloaded losslessly by the `Durable Job Queue`.
- [x] Enqueueing a `Job Listing` from a second `Job Source` with the same `canonical_key` (normalized apply URL or company plus normalized title) returns the existing `Application` (`created=False`) instead of creating a duplicate.
- [x] `Durable Job Queue` exposes a status-filtered query (`list_applications`) returning matching `Application` records in deterministic order for downstream review and reporting.
- [x] Startup crash recovery requeues stale active `MATCHING` and `TAILORING` items back to their pending states with an audit event, while never auto-requeueing `SUBMISSION` items per ADR 0005.
- [x] Existing SQLite databases created prior to the new columns migrate cleanly on `open()` without data loss.
