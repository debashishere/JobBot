# Async Lifecycle, Error Handling & Central Crash/Issue Logging Spec

This specification defines the concurrency safety invariants, error-handling contracts, and central crash/issue logging architecture for **JobBot** (`src/jobbot/`). It complements [CONTEXT.md](../../CONTEXT.md), [ADR 0001](../adr/0001-local-asyncio-sqlite-orchestration.md), [ADR 0005](../adr/0005-no-auto-retry-for-submission.md), and [docs/api.md](../api.md).

---

## 1. Repository Audit Summary

An audit of `src/jobbot/` identified the following async, error-handling, and observability gaps:

1. **No Central Logging Configuration or Crash Log:** Only `queue.py` and `discovery.py` instantiated module loggers; no root `jobbot` file handler, crash/issue sink, `sys.excepthook`, or `asyncio` loop exception handler existed. Stage failures, source errors, provider retries/failures, and CLI crashes were either printed only to `stderr` or persisted solely as raw `str(exc)` strings in SQLite without tracebacks.
2. **Cleanup Masking Primary Exceptions (`browser.py`, `submission.py`, `pipeline.py`):**
   - `browser.py` (`pdf_page_session`, `open_headless_chromium`, `open_persistent_browser_context`) called `page.close()`, `browser.close()`, and `context.close()` unconditionally inside `finally:` blocks without guarding against teardown errors, risking overwriting the primary exception when a Chromium page/browser crashed.
   - `submission.py` (`submit_applications`) called `await page.close()` inside `finally:` without error isolation; a crashed Playwright page aborted the entire submission batch instead of recording the failure and continuing.
   - `pipeline.py` (`LazyPdfSessionProvider.aclose`) closed `AsyncExitStack` without acquiring `_lock` or clearing `_session`.
3. **Silent Exception Swallowing (`runtime.py`, `_ats_forms.py`):**
   - `runtime.py` (`_run_stage_worker`) swallowed errors in the fallback `fail_stage()` handler (`except Exception: pass`) without logging.
   - `_ats_forms.py` (`ensure_form_hydrated`, `submit_and_await_outcome`) used bare `except Exception: pass` without logging non-timeout errors.
4. **Blocking I/O on the Event Loop (`submission.py`):**
   - `HumanHandoffController.request_intervention` invoked synchronous `input()` directly inside an `async def` coroutine (`_invoke_handoff`), blocking the `asyncio` event loop during human intervention.
5. **SQLite Connection & Concurrency Hardening (`queue.py`, `embeddings.py`):**
   - `DurableJobQueue.open()` and `EmbeddingStore.open()` leaked the opened `sqlite3.Connection` if `_ensure_schema()` or startup recovery raised an exception.
   - Connections lacked `PRAGMA busy_timeout=5000` for concurrent CLI inspection under WAL mode.
6. **Inconsistent HTTP Redirect Handling (`pipeline.py`, `evaluation.py`):**
   - `discovery.py` and `doctor.py` created `httpx.AsyncClient(follow_redirects=True)`, whereas `run_pipeline_from_config` and `evaluate_from_config` created `httpx.AsyncClient()` with redirects disabled.

---

## 2. Async & Error-Handling Contracts

### 2.1 Cancellation & Task Lifecycle
- `asyncio.CancelledError` must **never** be caught and converted to a stage failure or return value inside workers (`PipelineRuntime._run_stage_worker`), retry loops, or teardown paths; it must always propagate cleanly.
- `PipelineRuntime.stop()` cancels all worker tasks and awaits `asyncio.gather(*tasks, return_exceptions=True)` while detaching queue transition listeners.
- Blocking terminal input (`input()`) during `HumanHandoffController.request_intervention` inside async `submit_applications` must execute via `asyncio.to_thread` when using the default `builtins.input` prompt so the event loop remains responsive.

### 2.2 Resource Teardown & Exception Preservation
- Every async context manager (`open_headless_chromium`, `open_persistent_browser_context`, `pdf_page_session`, `LazyPdfSessionProvider`) and per-item browser `page` in `submit_applications` must guard `close()` calls in `finally:` blocks so cleanup failures are logged as warnings/issues and **never** mask an active exception or abort subsequent queue items.
- `DurableJobQueue.open()` and `EmbeddingStore.open()` must close the newly opened `sqlite3.Connection` if schema migration or startup claim recovery fails before `self._conn` is assigned, and set `PRAGMA busy_timeout=5000;`.
- `run_pipeline_from_config()` and `evaluate_from_config()` must instantiate owned `httpx.AsyncClient(follow_redirects=True)` consistently with `discover_from_config()` and `run_doctor()`.

### 2.3 Per-Item & Per-Source Error Isolation
- **Discovery (`DiscoveryRunner`):** A failing `JobSource` logs its exception traceback to the central logger and records `SourceDiscoverySummary.error` without aborting sibling sources (except missing optional dependency `JobSpyNotInstalledError`, which fails fast with exit code `2`).
- **Pipeline Stages (`PipelineRuntime`):** Stage handler exceptions (`MATCHING`, `TAILORING`) are logged with full tracebacks, transitioned to `ApplicationStatus.FAILED` via `queue.fail_stage()`, and counted in the run summary.
- **Submission (`submit_applications`, ADR 0005):** Crashed or failed submissions are logged with full tracebacks, marked `FAILED` (never auto-retried), and isolated per `Application` (unless `ChromiumNotInstalledError` prevents launching the browser).
- **Providers (`providers.py`):** Transient HTTP failures (`408`, `429`, `5xx`, `httpx.HTTPError`) log retry warnings; terminal failures log errors and raise `ProviderError`.

---

## 3. Central Crash & Issue Logging Architecture

### 3.1 Storage Location & Sandbox Isolation
All central logs live inside a single resolved directory (`logs_dir`) derived from the active workspace/sandbox configuration so sandbox runs never pollute production logs:

| Configuration Mode | Resolved `logs_dir` |
|---|---|
| Default / `sandbox_dir` (`<dir>/jobbot.sqlite3`) | `<db_path.parent>/logs` (e.g. `.jobbot/logs` or `<sandbox_dir>/logs`) |
| `--sandbox-db <parent>/<stem>.sqlite3` | `<parent>/<stem>-logs` (isolated alongside `<stem>-artifacts`) |
| Custom `--db-path <parent>/<name>.sqlite3` | `<parent>/logs` |
| Pre-config failure (e.g., invalid `jobbot.config.json`) | `<config_dir>/.jobbot/logs` (fallback before `load_config` succeeds) |

### 3.2 Log Files
1. **`<logs_dir>/jobbot.log`** — Human-readable rotating text log (`RotatingFileHandler`, 5 MB max per file, 5 backups, UTF-8). Captures `INFO`+ diagnostic events, stage transitions/failures, provider retries, and full Python tracebacks.
2. **`<logs_dir>/issues.jsonl`** — Dedicated central **Crash & Issue Log** (rotating JSON Lines, 5 MB max per file, 5 backups, UTF-8). Automatically receives every `WARNING`, `ERROR`, and `CRITICAL` record emitted under the `jobbot` logger hierarchy as well as explicit CLI operational failures and uncaught crashes.

### 3.3 `issues.jsonl` Record Schema
Each line is a self-contained JSON object:

```json
{
  "ts": "2026-12-15T13:30:00.123456+00:00",
  "kind": "crash",
  "level": "ERROR",
  "logger": "jobbot.runtime",
  "command": "run",
  "message": "Stage tailoring failed for application abc123: ...",
  "application_id": "abc123",
  "stage": "tailoring",
  "source": null,
  "exception_type": "ProviderError",
  "traceback": "Traceback (most recent call last):\n..."
}
```

- `kind`: `"crash"` for `CRITICAL` records, uncaught CLI/loop/thread exceptions, or `ERROR` records carrying an unexpected exception traceback; `"issue"` for warnings, expected operational errors (`ConfigValidationError`, `ProviderError`, `ChromiumNotInstalledError`, `JobSpyNotInstalledError`), source poll errors, and `doctor` check failures.

### 3.4 Global Crash Hooks & Secret Redaction
- **CLI Entrypoint (`cli.py`):** Initializes central logging on startup, updates `logs_dir` once `JobBotConfig` resolves, installs an `asyncio` loop exception handler (`loop.set_exception_handler`) inside `_run_async`, catches and logs unhandled exceptions before exiting non-zero, and flushes handlers cleanly.
- **Process/Thread Hooks:** `sys.excepthook` and `threading.excepthook` route uncaught exceptions (excluding `KeyboardInterrupt`) to the central crash logger.
- **Secret Redaction:** A logging filter redacts `Bearer <token>`, `sk-...` / `sk-ant-...` API keys, and `x-api-key` / `api_key` values before writing either `jobbot.log` or `issues.jsonl`.
- **CLI Output Purity:** File handlers never write to `stdout` or `stderr` by default (opt-in via `JOBBOT_LOG_STDERR=1`), preserving clean terminal output for CLI commands and tests.
