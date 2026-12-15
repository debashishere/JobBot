# 20: Queue pagination, transition listeners, and async handoff hooks

**What to build:** Add the remaining backend queue and stage hooks required by `docs/api.md` and `ADR 0007`: SQL-backed queue counts/pagination/search (`count_by_status`, `query_applications`), `DurableJobQueue` transition listeners, `audit_events.created_at` migration, `DiscoveryRunner`/`run_pipeline`/`run_evaluation` source-completion hooks, and an async `handoff_handler` bridge + `pre_submit_screenshot_path` preservation in `submit_applications`.

**Blocked by:** 11: Unified pipeline CLI (`jobbot run`) & local E2E verification; 16: Queue inspection & manual recovery CLI (`jobbot status`, `jobbot show`, `jobbot retry`); 18: Real-data sandbox run & golden evaluation harness (`--sandbox-db`)

**Status:** ready-for-agent

- [ ] `DurableJobQueue` exposes `count_by_status()`, `query_applications(status=..., source=..., q=..., limit=..., offset=...)`, and `add_transition_listener` / `remove_transition_listener` notified outside the SQLite lock on every enqueue, claim, stage completion, failure, approval, requeue, and recovery transition.
- [ ] `audit_events` migrates cleanly to store ISO-8601 UTC `created_at` timestamps exposed via `AuditEvent.created_at` (`compare=False`) without breaking existing `AuditEvent` equality assertions or `jobbot doctor` schema checks.
- [ ] `DiscoveryRunner`, `run_pipeline`, and `run_evaluation` forward an optional `on_source_complete` callback emitting `SourceDiscoverySummary` per finished source.
- [ ] `submit_applications` accepts an optional async `handoff_handler` used for both `SubmissionRequest.handoff` and `ATSSubmissionStatus.HANDOFF_REQUIRED`, and `_complete_live_submission` preserves prior `pre_submit_screenshot_path` when live submission follows `--stop-before-submit`.
- [ ] Verified with unit tests covering pagination/filtering, listener emission, `created_at` persistence, async handoff callbacks, and screenshot preservation.
