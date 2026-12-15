# JobBot Implementation & Real-Testing Roadmap

Synchronizable ticket DAG (`01`–`19`) organized by parallel execution waves to reach a real-world testing phase cleanly without merge conflicts or serial bottlenecks.

## Wave Execution Plan

### Wave 0 — Shared Foundations (Start Immediately in Parallel)
- **01** (`issues/01-master-profile-loader-validation.md`) — `Master Profile` loader, validation, `Hard Constraints`, `screening_answers` / `custom_qa`, example template.
- **02** (`issues/02-cross-source-dedup-metadata-safe-recovery.md`) — `Job Listing` metadata, `canonical_key` dedup, `list_applications`, startup recovery (ADR 0005).
- **12** (`issues/12-packaging-config-cli-skeleton.md`) — `pyproject.toml` deps & `jobbot` entrypoint, `JobBotConfig`, shared `typer` CLI router (`src/jobbot/cli.py`).
- **13** (`issues/13-typed-stage-contracts-cover-letter-pdf.md`) — Typed stage payloads (`MatchAssessment`, `TailoredPackage`, `SubmissionOutcome`) & `CoverLetterPdfRenderer`.

### Wave 1 — External Feeds, Model Clients, Real Chromium & Queue Ops
- **03** (`issues/03-ats-rss-job-source-discovery.md`) — Greenhouse/Lever/Ashby/RSS `Job Source` adapters, `Discovery Runner`, `jobbot discover` *(blocked by 02, 12)*.
- **04** (`issues/04-embedding-llm-clients-profile-sync.md`) — `EmbeddingProvider`/`LLMClient` (`httpx`), `EmbeddingStore` hash tracking, `sync_profile_embeddings` *(blocked by 01, 12)*.
- **15** (`issues/15-playwright-chromium-real-pdf-tests.md`) — `src/jobbot/browser.py`, Chromium setup, real-Chromium PDF integration tests *(blocked by 12, 13)*.
- **16** (`issues/16-queue-inspection-manual-recovery-cli.md`) — `jobbot status`, `jobbot show`, `jobbot retry` *(blocked by 02, 12)*.

### Wave 2 — Pipeline Stages, Submission Core, Diagnostics & Optional JobSpy Source
- **05** (`issues/05-matching-stage-three-step-funnel.md`) — `Stage.MATCHING` three-step funnel *(blocked by 01, 02, 04, 12, 13)*.
- **06** (`issues/06-tailoring-stage-provenance-pdf.md`) — `Stage.TAILORING`, `Provenance Checker` (ADR 0004), 1-page PDFs (ADR 0003) *(blocked by 01, 02, 04, 12, 13, 15)*.
- **14** (`issues/14-submission-runtime-ats-protocol-dry-run.md`) — `Stage.SUBMISSION` runtime, `ATSSubmitter` protocol, human handoff, `--stop-before-submit` safety mode *(blocked by 01, 02, 12, 13, 15)*.
- **17** (`issues/17-environment-provider-preflight-doctor.md`) — `jobbot doctor` preflight checks *(blocked by 01, 03, 04, 12, 15)*.
- **19** (`issues/19-jobspy-job-source-adapter.md`) — Optional `python-jobspy` `Job Source` adapter *(blocked by 03)*.

### Wave 3 — Interactive Review & All 3 ATS Adapters in Parallel
- **07** (`issues/07-approval-gate-interactive-cli.md`) — `jobbot review` interactive CLI *(blocked by 02, 06, 12, 13)*.
- **08** (`issues/08-submission-runtime-greenhouse-submitter.md`) — Greenhouse `ATS Submitter` *(blocked by 14)*.
- **09** (`issues/09-lever-ats-submitter.md`) — Lever `ATS Submitter` *(blocked by 14)*.
- **10** (`issues/10-ashby-ats-submitter.md`) — Ashby `ATS Submitter` *(blocked by 14)*.

### Wave 4 — Unified Pipeline & E2E
- **11** (`issues/11-unified-pipeline-cli-e2e.md`) — `jobbot run` & full mocked E2E verification *(blocked by 03, 05, 06, 07, 08, 12, 14)*.

### Wave 5 — Real Testing Phase Gate
- **18** (`issues/18-real-data-sandbox-golden-evaluation.md`) — Isolated `--sandbox-db` real-board & real-provider golden run + `--stop-before-submit` verification *(blocked by 11, 16, 17)*.

### Wave 6 — Backend Hooks for `jobbot ui`
- **20** (`issues/20-queue-pipeline-ui-hooks.md`) — Queue pagination/filtering, transition listeners, `audit_events.created_at`, source hooks, and async handoff bridge *(blocked by 11, 16, 18)*.

### Wave 7 — FastAPI Server, `RunManager` & `jobbot ui` CLI
- **21** (`issues/21-fastapi-ui-server-run-manager-sse.md`) — Loopback FastAPI HTTP/SSE backend (`src/jobbot/ui_server.py`) and `jobbot ui` CLI *(blocked by 17, 20)*.

### Wave 8 — `Pipeline Cockpit` Frontend Scaffold & Hooks
- **22** (`issues/22-frontend-cockpit-scaffold-api-hooks.md`) — `frontend/` Vite + React + TS + Tailwind scaffold, typed API client, and `useCockpit` hook *(blocked by 21)*.

### Wave 9 — `Pipeline Cockpit` Feature Views & Bundle
- **23** (`issues/23-cockpit-queue-triage-and-dossier-ui.md`) — Queue & Triage split-pane workspace, `Approval Gate` / ADR 0005 requeue footer, and inline PDF/screenshot Dossier *(blocked by 22)*.
- **24** (`issues/24-cockpit-run-center-doctor-handoff-ui.md`) — Run Center, live SSE stream, Preflight & Config (`Doctor`), root `Human Handoff` modal, and `src/jobbot/ui_static/` build *(blocked by 22)*.

### Wave 10 — Full-Stack `jobbot ui` End-to-End Verification
- **25** (`issues/25-ui-e2e-browser-and-sandbox-verification.md`) — Real Playwright browser E2E verification across `Pipeline Cockpit` + ATS submission + `docs/api.md` status update *(blocked by 23, 24)*.
