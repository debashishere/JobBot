# JobBot Local Backend & Pipeline Cockpit HTTP/SSE API

This document specifies the local HTTP + Server-Sent Events (SSE) API contract for **JobBot's** `Pipeline Cockpit` (`jobbot ui`), grounded in the existing Python domain models and queue primitives in `src/jobbot/` and [ADR 0006](adr/0006-react-vite-spa-with-fastapi.md) / [ADR 0007](adr/0007-in-process-single-run-sse.md).

> **Implementation Status:** The CLI/pipeline backend (`discover`, `run`, `eval`, `review`, `submit`, `status`, `show`, `retry`, `doctor`) and the FastAPI/Starlette HTTP/SSE backend (`jobbot ui`, `src/jobbot/ui_server.py`) are implemented and verified. The React/Vite `Pipeline Cockpit` SPA bundle (`frontend/` -> `src/jobbot/ui_static/`) is not yet built.

---

## 1. Runtime Architecture & Security

- **Host & Binding:** Bind strictly to loopback (`127.0.0.1`, default port e.g. `8765`). No multi-tenant auth is required because the server runs locally on a single machine ([ADR 0001](adr/0001-local-asyncio-sqlite-orchestration.md), [ADR 0006](adr/0006-react-vite-spa-with-fastapi.md)).
- **Single Connection & Single-Active-Run Lock:** The server owns one `DurableJobQueue` SQLite connection opened at startup (`recover_stale=True` or explicit recovery endpoint) and guards all mutating background runs (`discover`, `pipeline`, `submit`, `eval`) with one in-process `asyncio.Lock` ([ADR 0007](adr/0007-in-process-single-run-sse.md)).
- **Static SPA Serving:** Non-`/api/*` routes serve the built React/Vite SPA bundle when present.
- **No Secrets in Responses:** `GET /api/config` exposes `api_key_env` variable names (e.g. `"OPENAI_API_KEY"`), never resolved secret values.
- **Path Confinement:** Artifact endpoints only serve whitelisted filenames inside `<artifacts_dir>/<application_id>/`, rejecting path traversal or arbitrary filesystem paths.

---

## 2. Core Enums & Data Contracts

All field names align with `src/jobbot/models.py`, `src/jobbot/submission.py`, and `src/jobbot/doctor.py`.

### Enums
- **`ApplicationStatus`**: `"pending_matching" | "matching" | "pending_tailoring" | "tailoring" | "awaiting_approval" | "pending_submission" | "submission" | "submitted" | "skipped" | "failed"`
- **`Stage`**: `"matching" | "tailoring" | "submission"`
- **`ApprovalDecision`**: `"approve" | "skip"`
- **`SubmissionMode`**: `"live" | "stop_before_submit"`
- **`HandoffDecision`**: `"submitted" | "skip" | "fail"`
- **`RequeueSourceStatus`** (`REQUEUE_SOURCE_STATUSES`): `"failed" | "submission"`
- **`RequeueTargetStatus`** (`REQUEUE_TARGET_STATUSES`): `"pending_matching" | "pending_tailoring" | "pending_submission"`
- **`RunKind`**: `"discover" | "pipeline" | "submit" | "eval"`

### Error Response Envelope
All `4xx`/`5xx` JSON errors use a consistent shape:

```json
{
  "error": {
    "code": "run_in_progress",
    "message": "Another pipeline run (pipeline) is already active.",
    "details": {}
  }
}
```

Standard status codes:
- `400` / `422`: Invalid query/body, disallowed status transition, or validation failure.
- `404`: Unknown `application_id` or missing artifact file.
- `409`: Run lock already held (`run_in_progress`), or missing confirmation for `SUBMISSION` requeue.
- `503`: Required runtime dependency missing (e.g. `ChromiumNotInstalledError`, `JobSpyNotInstalledError`, `ProviderError`).

---

## 3. REST Endpoints

### 3.1 Health, Diagnostics & Config

#### `GET /api/health`
Lightweight liveness check for the server and active run state.

**Response `200 OK`:**
```json
{
  "status": "ok",
  "active_run": null,
  "pending_handoff": null
}
```

#### `POST /api/doctor`
Runs `run_doctor` preflight checks from `src/jobbot/doctor.py`.

**Request Body:**
```json
{
  "check_providers": false,
  "check_sources": false
}
```

**Response `200 OK`:**
```json
{
  "exit_code": 0,
  "summary": { "passed": 7, "warned": 0, "failed": 0 },
  "checks": [
    {
      "name": "chromium",
      "status": "pass",
      "summary": "Playwright headless Chromium launched and closed cleanly",
      "remediation": null,
      "latency_ms": 436.9
    }
  ]
}
```

#### `GET /api/config`
Returns sanitized configuration loaded from `JobBotConfig` (including active `--sandbox-dir` / `--sandbox-db` isolation paths).

**Response `200 OK`:**
```json
{
  "workspace_dir": "/path/to/JobBot",
  "profile_path": "/path/to/master_profile.json",
  "db_path": "/path/to/.jobbot/jobbot.sqlite3",
  "artifacts_dir": "/path/to/.jobbot/artifacts",
  "browser_profile_dir": "/path/to/.jobbot/browser-profile",
  "max_age_days": 14,
  "matching": {
    "min_embedding_similarity": 0.35,
    "min_fit_score": 0.7,
    "top_k_bullets": 8
  },
  "providers": {
    "embedding": { "provider": "ollama", "model": "nomic-embed-text", "dimensions": null },
    "matching": { "provider": "openai", "model": "gpt-4o-mini", "api_key_env": "OPENAI_API_KEY" },
    "tailoring": { "provider": "anthropic", "model": "claude-3-5-sonnet-latest", "api_key_env": "ANTHROPIC_API_KEY" }
  },
  "sources": [
    { "type": "greenhouse", "name": "Example Greenhouse", "enabled": true }
  ],
  "auto_approve": {
    "enabled": false,
    "allowed_ats": [],
    "allowed_companies": [],
    "min_fit_score": 0.85
  }
}
```

---

### 3.2 Queue & Applications

#### `GET /api/queue/status`
Returns per-status counts from `DurableJobQueue` (equivalent to `inspect_queue_status`).

**Response `200 OK`:**
```json
{
  "total": 42,
  "counts": {
    "pending_matching": 0,
    "matching": 0,
    "pending_tailoring": 0,
    "tailoring": 0,
    "awaiting_approval": 5,
    "pending_submission": 2,
    "submission": 0,
    "submitted": 10,
    "skipped": 24,
    "failed": 1
  }
}
```

#### `GET /api/applications`
Lists applications from `DurableJobQueue`.

**Query Parameters:**
- `status` (optional, repeatable): Filter by one or more `ApplicationStatus` values.
- `source` (optional): Filter by `listing.source` (e.g. `greenhouse`, `lever`, `ashby`, `rss`, `jobspy`).
- `q` (optional): Case-insensitive substring match against `title`, `company`, or `application_id`.
- `limit` (optional, integer `>= 1`, default `100`).
- `offset` (optional, integer `>= 0`, default `0`).

**Response `200 OK`:**
```json
{
  "total": 1,
  "limit": 100,
  "offset": 0,
  "items": [
    {
      "application_id": "7f810492a9c446fcb3ca5eb732c67791",
      "status": "awaiting_approval",
      "claimed_by": null,
      "approval_decision": null,
      "error": null,
      "listing": {
        "job_id": "demo-101",
        "title": "Senior Backend Engineer",
        "company": "Acme Corp",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/101",
        "posted_at": "2026-12-15T02:09:34.413646+00:00",
        "source": "greenhouse",
        "location": "Remote",
        "work_mode": "remote",
        "salary_min": null,
        "salary_max": null,
        "currency": null,
        "canonical_key": "url:boards.greenhouse.io/acme/jobs/101"
      },
      "fit_score": 0.91,
      "embedding_similarity": 0.84,
      "provenance_passed": true,
      "used_fallback": false,
      "ats_adapter": null
    }
  ]
}
```

#### `GET /api/applications/{application_id}`
Returns the full `Application` record (equivalent to `jobbot show <application_id>`), including `listing.description`, `match_assessment`, `tailored_package`, `submission_outcome`, `audit_history`, and available artifact filenames.

**Response `200 OK`:**
```json
{
  "application_id": "7f810492a9c446fcb3ca5eb732c67791",
  "status": "submitted",
  "claimed_by": null,
  "approval_decision": "approve",
  "error": null,
  "listing": {
    "job_id": "demo-101",
    "title": "Senior Backend Engineer",
    "company": "Acme Corp",
    "apply_url": "https://boards.greenhouse.io/acme/jobs/101",
    "description": "Build Python asyncio backend services...",
    "posted_at": "2026-12-15T02:09:34.413646+00:00",
    "source": "rss",
    "location": "Remote",
    "work_mode": "remote",
    "salary_min": null,
    "salary_max": null,
    "currency": null,
    "canonical_key": "url:boards.greenhouse.io/acme/jobs/101"
  },
  "match_assessment": {
    "hard_constraint_rejections": [],
    "embedding_similarity": 1.0,
    "top_bullet_ids": ["exp-eds-1", "exp-eds-2"],
    "fit_score": 0.91,
    "missing_must_haves": [],
    "matching_highlights": ["Python asyncio & SQLite pipeline experience"],
    "skipped_reason": null
  },
  "tailored_package": {
    "resume_pdf_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/resume.pdf",
    "cover_letter_pdf_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/cover_letter.pdf",
    "cover_letter_txt_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/cover_letter.txt",
    "package_json_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/package.json",
    "provenance_report": {
      "passed": true,
      "violations": [],
      "fallback_bullet_ids": [],
      "retries": 0,
      "used_fallback": false
    },
    "kept_bullet_ids": ["exp-eds-1", "exp-eds-2"],
    "trimmed_bullet_ids": [],
    "auto_approved": false,
    "auto_approved_reason": null
  },
  "submission_outcome": {
    "ats_adapter": "greenhouse",
    "mode": "live",
    "final_url": "https://boards.greenhouse.io/acme/jobs/101/confirmation",
    "confirmation_text": "Application Received",
    "submitted_at": "2026-12-15T02:09:39.331228+00:00",
    "confirmation_screenshot_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/confirmation.png",
    "pre_submit_screenshot_url": "/api/applications/7f810492a9c446fcb3ca5eb732c67791/artifacts/pre_submit.png"
  },
  "audit_history": [
    { "stage": null, "status": "pending_matching", "detail": null },
    { "stage": "matching", "status": "matching", "detail": "matching-worker" },
    { "stage": "matching", "status": "pending_tailoring", "detail": null }
  ],
  "available_artifacts": [
    "resume.pdf",
    "cover_letter.pdf",
    "cover_letter.txt",
    "package.json",
    "pre_submit.png",
    "confirmation.png"
  ]
}
```

#### `GET /api/applications/{application_id}/artifacts/{artifact_name}`
Serves one generated artifact file for inline PDF/image preview in the Cockpit.

- **Allowed `artifact_name` values:** `resume.pdf`, `cover_letter.pdf`, `cover_letter.txt`, `package.json`, `pre_submit.png`, `confirmation.png`.
- **Content Types:** `application/pdf`, `text/plain; charset=utf-8`, `application/json`, `image/png`.
- **Headers:** `Content-Disposition: inline` for PDFs/images.

---

### 3.3 Human-in-the-Loop Decisions & Manual Recovery

#### `POST /api/applications/{application_id}/approval`
Records an Approval Gate decision (`queue.record_approval`). Valid only when `status == "awaiting_approval"`.

**Request Body:**
```json
{
  "decision": "approve"
}
```
(`decision`: `"approve"` → `pending_submission`, or `"skip"` → `skipped`)

**Response `200 OK`:** Updated `Application` summary (`application_id`, `status`, `approval_decision`).

#### `POST /api/applications/{application_id}/retry`
Explicitly requeues a `failed` or stale `submission` application (`queue.requeue_application` per [ADR 0005](adr/0005-no-auto-retry-for-submission.md)).

**Request Body:**
```json
{
  "target_status": "pending_submission",
  "detail": "Requeued after fixing ATS selector",
  "confirm_submission_requeue": true
}
```
- `target_status` must be in `REQUEUE_TARGET_STATUSES` (`pending_matching`, `pending_tailoring`, `pending_submission`).
- If the application's current status is `"submission"`, `confirm_submission_requeue: true` is required (`409` otherwise) to prevent accidental double-submission.

**Response `200 OK`:** Updated `Application` summary.

---

### 3.4 In-Process Pipeline Execution (`ADR 0007`)

All run trigger endpoints acquire the server's single-active-run `asyncio.Lock` and start the operation as a tracked `asyncio.Task`, returning `202 Accepted` immediately (or `409 Conflict` if a run is already active). Progress streams over `GET /api/events`.

#### `GET /api/runs/current`
Returns the active run state (if running) or the most recent completed run summary.

```json
{
  "active": {
    "run_id": "run_20261215_073800",
    "kind": "pipeline",
    "started_at": "2026-12-15T07:38:00+05:30",
    "pending_handoff": null
  },
  "last_completed": null
}
```

#### `POST /api/runs/discover`
Triggers `DiscoveryRunner.run()` (with optional `per_source_limit`).

**Request Body:** `{ "per_source_limit": null }` → **`202 Accepted`** `{ "run_id": "...", "kind": "discover" }`

#### `POST /api/runs/pipeline`
Triggers `run_pipeline()` (recovery, discovery, profile embedding sync, `Stage.MATCHING`, `Stage.TAILORING`).

**Request Body:**
```json
{
  "skip_discover": false,
  "limit": 10
}
```
→ **`202 Accepted`** `{ "run_id": "...", "kind": "pipeline" }`

#### `POST /api/runs/submit`
Triggers `submit_applications()` in Playwright Chromium.

**Request Body:**
```json
{
  "mode": "stop_before_submit",
  "limit": 5,
  "headless": false
}
```
→ **`202 Accepted`** `{ "run_id": "...", "kind": "submit" }`

#### `POST /api/runs/eval`
Triggers `run_evaluation()` in sandbox isolation.

**Request Body:**
```json
{
  "limit": 3,
  "skip_discover": false,
  "dry_run_submit": false,
  "headless": false
}
```
→ **`202 Accepted`** `{ "run_id": "...", "kind": "eval" }`

#### `POST /api/runs/current/handoff`
Resolves an active `HandoffCallback` pause during a running `submit` task (replacing the terminal `HumanHandoffController` prompt when running inside `jobbot ui`).

**Request Body:**
```json
{
  "application_id": "7f810492a9c446fcb3ca5eb732c67791",
  "decision": "submitted"
}
```
(`decision`: `"submitted" | "skip" | "fail"`). Returns `200 OK` if delivered to the awaiting coroutine, or `409 Conflict` if no handoff is pending for that `application_id`.

---

## 4. Server-Sent Events (`GET /api/events`)

Streams real-time updates for the active run and queue transitions (`Content-Type: text/event-stream`).

### Event Types

| Event Name | Payload Shape | When Emitted |
|---|---|---|
| `run_started` | `{ "run_id", "kind", "params" }` | Run lock acquired and task started |
| `discovery_source_completed` | `{ "run_id", "source", "discovered", "enqueued", "deduplicated", "filtered_stale", "error" }` | Each `JobSource` finishes polling |
| `application_updated` | `{ "application_id", "stage", "status", "detail" }` | Queue status transitions (claim, stage complete, approval, retry, fail) |
| `handoff_required` | `{ "run_id", "application_id", "title", "company", "current_url", "reason", "missing_fields", "mode" }` | `ATSSubmitter` pauses for human CAPTCHA/verification/field intervention |
| `handoff_resolved` | `{ "run_id", "application_id", "decision" }` | Operator submits `POST /api/runs/current/handoff` |
| `run_finished` | `{ "run_id", "kind", "status": "completed" \| "failed", "summary", "error" }` | Active run completes or errors and releases the run lock |
| `heartbeat` | `{ "ts" }` | Periodic keepalive (e.g. every 15s) |

---

## 5. Remaining Backend Work to Implement This API

Based on the current `src/jobbot/` implementation, the core pipeline stages need **no architectural changes**; only the thin web/run-manager layer and a few minor enhancements are needed:

1. **Web Server & Dependencies (`pyproject.toml`, `src/jobbot/ui_server.py`, `src/jobbot/cli.py`):**
   - Add `fastapi` and `uvicorn` (either in core `dependencies` or `[project.optional-dependencies] ui`).
   - Add `jobbot ui` subcommand in [cli.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/cli.py) honoring root `--config`, `--db-path`, `--artifacts-dir`, `--sandbox-dir`, and `--sandbox-db`.
2. **In-Process Run Manager & SSE Hub:**
   - Implement `RunManager` (`asyncio.Lock` + `asyncio.Queue` subscribers) wrapping `DiscoveryRunner`, `run_pipeline`, `submit_applications`, and `run_evaluation`.
   - Pass an async `HandoffCallback` bridge into `submit_applications` (via `SubmissionRequest.handoff`) backed by `asyncio.Future` so `handoff_required` SSE events unblock when `POST /api/runs/current/handoff` arrives.
3. **Minor Enhancements to Existing BE Modules:**
   - Add an optional progress/event hook to [pipeline.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/pipeline.py) / [runtime.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/runtime.py) / [discovery.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/discovery.py) to emit `application_updated` and `discovery_source_completed` events during long runs.
   - Add `offset` + total-count filtering (or SQL `COUNT(*)`/`LIMIT`/`OFFSET`) to `DurableJobQueue.list_applications` in [queue.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/queue.py) for scalable UI table pagination.
   - Preserve existing `pre_submit_screenshot_path` when a live `submit` completes after a prior `--stop-before-submit` run in [submission.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/submission.py) (optional polish).
   - Add an optional `created_at` column to `audit_events` in [queue.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/queue.py) / [models.py](file:///Users/debashisroy/Documents/JobBot/src/jobbot/models.py) if the UI timeline needs wall-clock timestamps.
