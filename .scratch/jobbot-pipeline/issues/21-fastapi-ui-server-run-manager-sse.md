# 21: FastAPI HTTP/SSE server, `RunManager`, and `jobbot ui` CLI

**What to build:** Implement `src/jobbot/ui_server.py` and the `jobbot ui` Typer subcommand per `docs/api.md`, `ADR 0006`, `ADR 0007`, and `ADR 0008`—providing a loopback-bound FastAPI server with an in-process single-run `RunManager`, SSE `/api/events` hub, path-confined artifact serving, and static SPA fallback.

**Blocked by:** 17: Environment & provider preflight (`jobbot doctor`); 20: Queue pagination, transition listeners, and async handoff hooks

**Status:** ready-for-agent

- [ ] Adds `fastapi` and `uvicorn` dependencies plus `ui_static` package-data globs to `pyproject.toml`.
- [ ] Implements all REST endpoints in `docs/api.md` (`/api/health`, `/api/doctor`, sanitized `/api/config` exposing `api_key_env` names only, `/api/queue/status`, `/api/applications`, `/api/applications/{id}`, path-confined `/api/applications/{id}/artifacts/{name}`, `/api/applications/{id}/approval`, `/api/applications/{id}/retry` enforcing ADR 0005 confirmation on `SUBMISSION` records, and `/api/runs/*`) using the standard `{error: {code, message, details}}` envelope.
- [ ] `RunManager` guards `discover`, `pipeline`, `submit`, and `eval` with a single-active-run `asyncio.Lock` (returning `409 run_in_progress` on overlap), streams `run_started`, `discovery_source_completed`, `application_updated`, `handoff_required`, `handoff_resolved`, `run_finished`, and `heartbeat` events over `GET /api/events`, and bridges mid-submission handoffs via `asyncio.Future`.
- [ ] Registers `jobbot ui` in `src/jobbot/cli.py` rejecting non-loopback `--host` values, honoring root `--config`/`--db-path`/`--artifacts-dir`/`--sandbox-dir`/`--sandbox-db` overrides, and serving `src/jobbot/ui_static` for non-`/api/*` routes.
- [ ] Verified with FastAPI `TestClient`/`httpx.ASGITransport` and Typer CLI tests in `tests/test_ui_server.py` and `tests/test_cli.py`.
