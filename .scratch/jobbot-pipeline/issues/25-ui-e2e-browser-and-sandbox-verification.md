# 25: End-to-end `jobbot ui` browser & sandbox verification

**What to build:** Verify the complete `JobBot` stack (base CLI/pipeline + FastAPI backend + compiled React `Pipeline Cockpit` SPA + Playwright browser interactions) end-to-end, and update `docs/api.md` implementation status.

**Blocked by:** 23: `Pipeline Cockpit` Queue & Triage workspace and Dossier UI; 24: `Pipeline Cockpit` Run Center, Doctor/Config, and Human Handoff UI

**Status:** ready-for-agent

- [ ] Adds a real-browser Playwright integration test launching `create_ui_app` with the compiled `src/jobbot/ui_static/` bundle against local HTTP/ATS fixtures: triggering `Discover` & `Pipeline` in Run Center, inspecting PDF/match details and clicking `Approve` in Queue & Triage, running `Submit` (`stop_before_submit` → `pre_submit.png` visible in UI), and resolving a live `handoff_required` modal to `Submitted` (`confirmation.png` visible in UI).
- [ ] Updates `docs/api.md` implementation status note to reflect implemented `jobbot ui` backend and `Pipeline Cockpit` SPA.
- [ ] Runs full verification suite (`pytest` including `integration` tests, `npm --prefix frontend test`, `npm --prefix frontend run typecheck`, `npm --prefix frontend run build`, and `jobbot --sandbox-db ... doctor`) with zero failures.
