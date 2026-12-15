# 24: `Pipeline Cockpit` Run Center, Doctor/Config, and Human Handoff UI

**What to build:** Implement the `Run Center` view, `Preflight & Config` (`Doctor`) view, root-mounted `Human Handoff` modal, and root `PipelineCockpit` shell, and emit the production static bundle into `src/jobbot/ui_static/`.

**Blocked by:** 22: `Pipeline Cockpit` frontend scaffold, API client, and `useCockpit` hook

**Status:** ready-for-agent

- [ ] Implements `RunCenterView` with run trigger forms (`Discover`, `Pipeline Run`, `ATS Submit` with `stop_before_submit`/`live` + `headless` toggles, `Sandbox Eval`), disabled lock-out notices when a run is active, live SSE event log, per-source discovery breakdown cards, and golden `EvaluationReport` metrics display.
- [ ] Implements `DoctorConfigView` with `POST /api/doctor` (`--check-providers`, `--check-sources` toggles, `pass`/`warn`/`fail` check cards with latency and remediation) and sanitized `GET /api/config` inspector (no secrets).
- [ ] Mounts `HandoffModal` (`role="dialog"`) at the root `PipelineCockpit` shell whenever `pendingHandoff !== null`, displaying title, company, current URL, reason, missing fields, safety-mode notice, and `[Mark Submitted]` / `[Skip]` / `[Fail]` actions (`POST /api/runs/current/handoff`).
- [ ] Builds production bundle into `src/jobbot/ui_static/` (`npm --prefix frontend run build`) and passes Vitest + React Testing Library tests and `tsc --noEmit`.
