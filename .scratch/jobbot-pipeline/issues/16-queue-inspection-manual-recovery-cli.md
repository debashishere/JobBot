# 16: Queue inspection & manual recovery CLI (`jobbot status`, `jobbot show`, `jobbot retry`)

**What to build:** Add operational queue inspection and explicit human-triggered recovery commands (`jobbot status`, `jobbot show <application_id>`, `jobbot retry <application_id>`) on the shared `jobbot` CLI so operators can inspect pipeline progress, audit errors/artifacts, and safely recover `FAILED` or inspected stale `SUBMISSION` applications per ADR 0005.

**Blocked by:** 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`)

**Status:** done

- [x] `jobbot status` prints per-`ApplicationStatus` counts and supports `--status` filtering via `DurableJobQueue.list_applications`.
- [x] `jobbot show <application_id>` renders the `Job Listing` metadata, current status, `Match Assessment` summary, `Tailored Package` artifact paths, `Submission Outcome`, `error`, and full `AuditEvent` timeline.
- [x] `DurableJobQueue` supports explicit operator-triggered `requeue_application(application_id, target_status, detail)` restricted to `FAILED` or stale `SUBMISSION` records (never automatic on startup per ADR 0005), clearing `claimed_by`/`error` and appending an `AuditEvent`.
- [x] `jobbot retry <application_id> --to <pending_status>` requires explicit confirmation (or `--yes`) when retrying a `SUBMISSION` row, preventing accidental double-submissions.
