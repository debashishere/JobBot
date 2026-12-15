# 03: Direct ATS & RSS Job Source discovery (`jobbot discover`)

**What to build:** Implement `Job Source` adapters for Greenhouse, Lever, Ashby, and RSS configured via `JobBotConfig.sources`, orchestrated by an async `Discovery Runner` that filters stale postings and enqueues deduplicated `Job Listing` records into the `Durable Job Queue` and registers `jobbot discover` on the shared CLI.

**Blocked by:** 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`)

**Status:** done

- [x] A shared `Job Source` protocol normalizes postings from Greenhouse, Lever, Ashby, and RSS feeds into canonical `Job Listing` records including optional `location`, `work_mode`, and salary metadata when exposed by the source.
- [x] `Discovery Runner` filters out postings older than the configured `max_age_days` lookback window before enqueueing.
- [x] Polling runs concurrently with bounded concurrency and isolates per-source HTTP or parse errors so one failing board does not abort healthy sources.
- [x] Running `jobbot discover` against configured sources (verified with HTTP fixtures) persists new `Application` records in `PENDING_MATCHING`, skips cross-source duplicates, and prints a per-source summary of discovered, deduplicated, and errored counts.
