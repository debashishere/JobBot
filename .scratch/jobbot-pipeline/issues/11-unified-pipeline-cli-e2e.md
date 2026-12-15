# 11: Unified pipeline CLI (`jobbot run`) & local E2E verification

**What to build:** Implement and register the `jobbot run` CLI command on the shared `JobBotConfig` and `jobbot` CLI—executing safe startup crash-recovery, `Discovery Runner`, `sync_profile_embeddings`, `Stage.MATCHING`, and `Stage.TAILORING` through `PipelineRuntime`—and verify the complete local pipeline end-to-end.

**Blocked by:** 03: Direct ATS & RSS Job Source discovery (`jobbot discover`); 05: Matching Stage (`Hard Constraints` → embeddings → LLM `Match Assessment`); 06: Tailoring Stage (`Provenance Checker` + 1-page PDF `Tailored Package`); 07: Approval Gate interactive CLI (`jobbot review`); 08: Greenhouse `ATS Submitter`; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 14: Submission runtime, `ATS Submitter` protocol & `--stop-before-submit` safety mode (`jobbot submit`)

**Status:** done

- [x] `jobbot run` loads `JobBotConfig`, performs safe startup recovery (requeueing stale `MATCHING`/`TAILORING` claims only per ADR 0005), runs `Discovery Runner`, runs `sync_profile_embeddings`, executes `PipelineRuntime.run_until_idle()` for matching and tailoring, and prints a concise summary including how many applications await `jobbot review`.
- [x] Supports `--skip-discover` and `--limit` options so local testing iterations can re-run matching/tailoring without re-polling external sources or unbounded LLM spend.
- [x] An end-to-end integration test exercises discovery → matching → tailoring → `jobbot review` approval → `jobbot submit` (Greenhouse fixture, covering both `--stop-before-submit` and confirmed submit) using fake LLM/embedding clients and local HTTP/HTML fixtures, leaving all stages cleanly audited in SQLite.
