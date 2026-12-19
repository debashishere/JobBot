# Domain Glossary & Context

Core domain terminology for **JobBot**, a local single-machine automated job discovery, matching, tailoring, and application pipeline.

---

## Core Concepts

### Pipeline Stage
An asynchronous `asyncio` stage worker (`matching`, `tailoring`, or `submission`) that claims `Application` items in a specific lifecycle state from the `Durable Job Queue`, executes one bounded responsibility, and persists the resulting state transition.
_Avoid_: Celery task, distributed microservice, stateless cron script.

### Durable Job Queue
The SQLite-backed state table used both to persist application audit history and to coordinate asynchronous handoffs between pipeline stages on a single machine.
_Avoid_: Redis broker, message bus, in-memory queue.

### Job Source
A pluggable discovery adapter (Greenhouse, Lever, Ashby, `python-jobspy`, or RSS feed) orchestrated by an async `Discovery Runner` that polls recent postings with per-source error isolation and emits normalized `Job Listing` records into the queue.
_Avoid_: scraper script, crawler, queue-claiming stage worker.

### Job Listing
The canonical, source-agnostic representation of a discovered role (`job_id`, `title`, `company`, `apply_url`, `description`, `posted_at`, `source`, optional `location`/`work_mode`/salary fields, and a deterministic `canonical_key`), deduplicated across sources before matching.
_Avoid_: raw posting, ATS payload, application.

### Application
The stateful audit and execution record for a single `Job Listing`, tracking its pipeline status, match assessment, tailored CV/cover-letter artifacts, approval decision, and submission outcome.
_Avoid_: job listing, resume version.

### Approval Gate
The mandatory human-in-the-loop checkpoint where a tailored `Application` pauses for an explicit `Approve` or `Skip` decision before browser submission (unless explicitly overridden by trusted-ATS config).
_Avoid_: auto-apply, dry-run.

### Master Profile
The single-source-of-truth local JSON record (`master_profile.json`) of verified identity, work history, `Verified Bullet` entries, skills, education, `Hard Constraints`, and typed screening answers (`identity`, `screening_answers`, `custom_qa`) from which all matching, tailoring, and submission derive.
_Avoid_: resume template, prompt context, candidate bio.

### Verified Bullet
A single achievement claim inside `Master Profile` identified by a stable `bullet_id` with canonical `text`, retention `priority`, skill `tags`, and optional explicit `metrics` that downstream tailoring must preserve verbatim.
_Avoid_: ungrounded bullet, generated claim.

### Hard Constraints
The deterministic eligibility rules in `Master Profile` (`work_modes`, `locations`, `requires_sponsorship`, `min_base_salary`, `excluded_companies`, `target_titles`, `excluded_title_keywords`) evaluated before embedding or LLM calls; missing fields on a `Job Listing` pass through rather than auto-rejecting.
_Avoid_: soft preference, LLM filter.

### Match Assessment
The sequential three-step evaluation result for a `Job Listing`—deterministic `Hard Constraints` check, `EmbeddingStore` cosine similarity pre-filter and top-K bullet retrieval, and structured LLM scoring (`fit_score`, `missing_must_haves`, `matching_highlights`)—persisted even when an `Application` is routed to `SKIPPED`.
_Avoid_: keyword score, heuristic filter.

### Tailored Package
The grounded, provenance-checked CV and cover-letter artifacts generated from `Master Profile` for one `Application`, including rendered 1-page PDFs logged in the audit trail.
_Avoid_: master resume, unverified draft.

### Provenance Checker
The deterministic validator in Stage 4 that verifies every tailored `bullet_id` exists in `Master Profile`, all explicit `Verified Bullet` `metrics` appear verbatim, and no unverified numbers or claims were introduced before rendering PDFs.
_Avoid_: LLM-as-judge, manual fact-check.

### ATS Submitter
A dedicated Playwright form adapter (`Greenhouse`, `Lever`, or `Ashby`) in `Stage.SUBMISSION` that fills mapped `Master Profile` fields, uploads `Tailored Package` PDFs in a persistent headed browser context, pauses for human intervention on CAPTCHAs or unmapped required questions, and fails explicitly on unsupported portals.
_Avoid_: generic LLM browser agent, auto-retry on crash.

### Pipeline Cockpit
The local single-user React web interface backed by a thin Python HTTP/SSE API (`jobbot ui`) for inspecting the `Durable Job Queue`, reviewing `Application` records and `Tailored Package` artifacts at the `Approval Gate`, inspecting failed submissions, and triggering pipeline runs.
_Avoid_: admin dashboard, multi-tenant portal, standalone SaaS frontend.

### Run Manager
The single-process `asyncio` coordinator inside `jobbot ui` guarded by an exclusive active-run lock that executes `discover`, `pipeline`, `submit`, or `eval` tasks on the shared `Durable Job Queue` and broadcasts structured progress events over SSE.
_Avoid_: subprocess runner, external worker daemon, multi-run queue.

### Human Handoff
The mid-submission browser intervention pause (`handoff_required`) triggered by an `ATS Submitter` on CAPTCHAs, verification prompts, or unmapped required fields, resolved explicitly by the operator via CLI prompt or the `Pipeline Cockpit` handoff dialog (`submitted`, `skip`, or `fail`).
_Avoid_: CAPTCHA solver, auto-bypass, silent skip.

### Queue Bucket
An operator-facing filter and list group in the `Pipeline Cockpit` (`Needs Review`, `Ready to Submit`, `In Progress`, `Failed`, `Submitted`, `Skipped`) that maps the 10 persisted `ApplicationStatus` lifecycle values into actionable UI workflows.
_Avoid_: pipeline stage, raw queue status.




