# JobBot

**Local, human-in-the-loop job discovery, grounded resume tailoring, and ATS submission pipeline with a bundled React + FastAPI `Pipeline Cockpit`.**

JobBot is a single-machine Python + TypeScript system designed around strict correctness and safety invariants: every tailored resume bullet and metric is deterministically verified against a single local `Master Profile`, all pipeline state lives in an auditable SQLite `Durable Job Queue`, and external ATS form submissions require explicit operator approval with dry-run screenshots and `Human Handoff` pauses on verification prompts or unmapped fields.

---

## Engineering Highlights

- **Durable SQLite Queue & Crash-Safe Recovery ([ADR 0001](docs/adr/0001-local-asyncio-sqlite-orchestration.md), [ADR 0005](docs/adr/0005-no-auto-retry-for-submission.md)):** Coordinates asynchronous `matching`, `tailoring`, and `submission` stages on a single machine with full `audit_events` history. Stale `MATCHING`/`TAILORING` claims recover automatically on startup, whereas `SUBMISSION` claims never auto-requeue and require explicit human confirmation (`--confirm-submission-requeue` / UI ADR-0005 modal).
- **Three-Step Matching Funnel ([ADR 0002](docs/adr/0002-sqlite-blob-embeddings.md)):** Evaluates `Job Listing` records through deterministic `Hard Constraints` rules (work mode, location, sponsorship, minimum salary, excluded companies/keywords), SQLite `BLOB`-stored `EmbeddingStore` cosine similarity with top-$K$ bullet retrieval, and structured LLM fit scoring.
- **Deterministic Provenance & 1-Page PDF Fit ([ADR 0003](docs/adr/0003-playwright-pdf-single-page-fit.md), [ADR 0004](docs/adr/0004-deterministic-provenance-checker.md)):** A deterministic `Provenance Checker` verifies every tailored `bullet_id`, verbatim `Verified Bullet` metric, and numeric token against `master_profile.json`—retrying once with violation feedback and falling back to canonical verified bullets if needed—before Playwright Chromium renders and verifies 1-page `resume.pdf` and `cover_letter.pdf` artifacts.
- **ATS Form Automation with Safe Guardrails:** Dedicated Playwright adapters for **Greenhouse**, **Lever**, and **Ashby** populate fields and upload tailored PDFs in a persistent browser profile, support `--stop-before-submit` (`pre_submit.png` inspection), and pause via `Human Handoff` (`handoff_required`) on CAPTCHAs, verification codes, or unmapped required questions rather than attempting to bypass them.
- **Single-Command `Pipeline Cockpit` ([ADR 0006](docs/adr/0006-react-vite-spa-with-fastapi.md), [ADR 0007](docs/adr/0007-in-process-single-run-sse.md), [ADR 0008](docs/adr/0008-bundled-static-ui-assets.md)):** `jobbot ui` binds strictly to loopback (`127.0.0.1`), runs an in-process `asyncio` `RunManager` guarded by a single-active-run lock with live SSE updates (`/api/events`), and serves the compiled React + TypeScript + Vite SPA bundled directly in `src/jobbot/ui_static/`.

---

## Architecture & Pipeline Flow

```mermaid
flowchart LR
    Sources["Job Sources (Greenhouse, Lever, Ashby, RSS, JobSpy)"] --> Discovery["Discovery Runner (Dedup + Stale Filter)"]
    Discovery --> Queue[("Durable Job Queue (SQLite)")]
    Queue --> Matching["Stage: Matching (Hard Constraints -> Embeddings -> LLM Fit)"]
    Matching --> Tailoring["Stage: Tailoring (Provenance Checker + 1-Page PDFs)"]
    Tailoring --> Gate{"Approval Gate (CLI / Pipeline Cockpit)"}
    Gate -- Approve --> Submit["Stage: Submission (Playwright ATS Adapters)"]
    Gate -- Skip --> Skipped["SKIPPED"]
    Submit -- "Stop Before Submit" --> PreSubmit["pre_submit.png -> PENDING_SUBMISSION"]
    Submit -- "CAPTCHA / Unmapped Field" --> Handoff["Human Handoff (SSE / CLI Prompt)"]
    Submit -- Confirmed --> Submitted["SUBMITTED + confirmation.png"]
    Handoff -- "Mark Submitted" --> Submitted
```

---

## Repository Structure

```text
├── CONTEXT.md                  # Domain glossary and bounded vocabulary
├── docs/
│   ├── api.md                  # Local HTTP/SSE API specification
│   ├── real-testing.md         # Sandbox smoke & pre-live sign-off checklist
│   ├── adr/                    # Architecture Decision Records (0001–0008)
│   └── specs/                  # Async error-handling & logging specification
├── frontend/                   # React 19 + TypeScript + Vite Pipeline Cockpit source
│   └── src/
│       ├── api/                # Typed HTTP client & EventSource SSE adapter
│       ├── components/         # Split-pane queue, dossier, PDF/PNG viewer, drawers
│       └── domain/             # Pure bucket, navigation, retry, artifact & run helpers
├── scripts/
│   └── install-chromium.sh     # Helper to install Playwright's Chromium binary
├── src/jobbot/
│   ├── cli.py                  # Typer CLI entrypoint (`jobbot`)
│   ├── ui_server.py            # Loopback FastAPI server, RunManager & SSEHub
│   ├── ui_static/              # Production Vite bundle served by `jobbot ui`
│   ├── queue.py / models.py    # DurableJobQueue SQLite store & stage contracts
│   ├── discovery.py            # Pluggable ATS/RSS/JobSpy discovery & dedup
│   ├── matching.py / embeddings.py
│   ├── tailoring.py / pdf.py   # Provenance Checker & 1-page Playwright PDF renderer
│   ├── submission.py / browser.py / _ats_forms.py
│   ├── greenhouse_submitter.py / lever_submitter.py / ashby_submitter.py
│   ├── doctor.py / evaluation.py / ops.py / review.py / logs.py
└── tests/                      # 306 Python unit + integration + browser E2E tests
```

---

## Quick Start

### 1. Install Dependencies & Playwright Chromium

Requires Python `>=3.11` (and Node.js only if modifying or rebuilding `frontend/`):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
./scripts/install-chromium.sh
```

*(Optional `python-jobspy` source support: `pip install -e ".[dev,jobspy]"`.)*

### 2. Configure Profile & Settings

Copy the example files (both target filenames are gitignored so personal data and secrets stay local):

```bash
cp master_profile.example.json master_profile.json
cp jobbot.config.example.json jobbot.config.json
```

Export the API key environment variables referenced in `jobbot.config.json` (e.g., `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`), or point `providers` at local Ollama endpoints.

### 3. Preflight Check & Isolated Sandbox Evaluation

Validate config, `Master Profile`, SQLite health, Chromium launch, and optionally provider/source connectivity:

```bash
jobbot doctor --check-providers --check-sources
```

Run a bounded evaluation completely isolated from `.jobbot/` production state (see [docs/real-testing.md](docs/real-testing.md)):

```bash
jobbot eval --limit 3
```

### 4. Launch the Pipeline Cockpit (`jobbot ui`)

```bash
jobbot ui
# Serving local Pipeline Cockpit on http://127.0.0.1:8765
```

Or run in sandbox isolation:

```bash
jobbot --sandbox-dir .jobbot/sandbox ui
```

From the `Pipeline Cockpit`, you can trigger `Discover`, `Pipeline`, `Submit`, and `Eval` runs, watch live SSE progress, inspect `Match Assessment` and `Tailored Package` PDFs (`resume.pdf`, `cover_letter.pdf`), approve/skip at the `Approval Gate`, review `pre_submit.png` and `confirmation.png`, resolve `Human Handoff` prompts, and run `Doctor` or inspect sanitized `Config` drawers.

---

## CLI Reference

Root options: `--config <path>`, `--db-path <path>`, `--artifacts-dir <path>`, `--sandbox-dir <dir>`, `--sandbox-db <path>`.

| Command | Purpose |
|---|---|
| `jobbot discover` | Poll configured `Job Source` boards and enqueue normalized `Job Listing` records |
| `jobbot run` | Recover stale non-submission claims, discover, sync profile embeddings, match, and tailor PDFs |
| `jobbot review` | Interactive terminal `Approval Gate` (`approve` / `skip` / open PDFs) for `AWAITING_APPROVAL` |
| `jobbot submit` | Run `Stage.SUBMISSION` in Playwright (`--stop-before-submit` supported by default safety workflow) |
| `jobbot ui` | Start the local loopback FastAPI + SSE backend serving the bundled `Pipeline Cockpit` SPA |
| `jobbot status` | Inspect `Durable Job Queue` counts and filter applications by status |
| `jobbot show <id>` | Display audit history, match assessment, provenance report, and artifact paths |
| `jobbot retry <id>` | Explicitly requeue a `FAILED` or inspected stale `SUBMISSION` application (ADR 0005) |
| `jobbot doctor` | Run environment, schema, Chromium, provider, and source preflight diagnostics |
| `jobbot eval` | Run bounded sandbox evaluation and emit a golden metrics JSON report |

---

## Verification & Test Suite

The repository includes unit, component, Playwright ATS/PDF integration, and full-stack browser E2E tests (run against local HTTP fixtures and real headless Chromium—no external network calls required):

```bash
# Python unit, integration, and real-browser Playwright E2E suite (306 tests)
pytest -v

# Frontend unit/component tests, TypeScript check, and production bundle build (67 tests)
npm --prefix frontend test
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

---

## Documentation & ADRs

- **Domain Glossary:** [CONTEXT.md](CONTEXT.md)
- **HTTP/SSE API Contract:** [docs/api.md](docs/api.md)
- **Sandbox Testing & Sign-Off Guide:** [docs/real-testing.md](docs/real-testing.md)
- **Async Error Handling & Logging Spec:** [docs/specs/async-error-handling-and-logging.md](docs/specs/async-error-handling-and-logging.md)
- **Architecture Decision Records:**
  - [ADR 0001: Local asyncio runtime with SQLite-backed durable queue](docs/adr/0001-local-asyncio-sqlite-orchestration.md)
  - [ADR 0002: Store embeddings as SQLite BLOBs with in-process cosine similarity](docs/adr/0002-sqlite-blob-embeddings.md)
  - [ADR 0003: Playwright Chromium PDF rendering with verified 1-page fit](docs/adr/0003-playwright-pdf-single-page-fit.md)
  - [ADR 0004: Deterministic provenance verification with verbatim fallback](docs/adr/0004-deterministic-provenance-checker.md)
  - [ADR 0005: Never auto-retry crashed Submission claims](docs/adr/0005-no-auto-retry-for-submission.md)
  - [ADR 0006: React TypeScript SPA served by local FastAPI API](docs/adr/0006-react-vite-spa-with-fastapi.md)
  - [ADR 0007: In-process single-run asyncio manager with SSE over subprocesses](docs/adr/0007-in-process-single-run-sse.md)
  - [ADR 0008: Bundled static UI assets inside Python package](docs/adr/0008-bundled-static-ui-assets.md)
