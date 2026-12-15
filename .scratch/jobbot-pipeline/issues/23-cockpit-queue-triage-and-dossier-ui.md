# 23: `Pipeline Cockpit` Queue & Triage workspace and Dossier UI

**What to build:** Implement the Queue & Triage split-pane workspace and Application Dossier components in `frontend/src/components/domain/cockpit/`, enabling rapid `Approval Gate` decisions, inline PDF/text/JSON and screenshot inspection, and ADR 0005 confirmed requeues.

**Blocked by:** 22: `Pipeline Cockpit` frontend scaffold, API client, and `useCockpit` hook

**Status:** ready-for-agent

- [ ] Implements `CockpitHeader`, `QueueStatsStrip`, `QueueApplicationList` (status chips, search with clear/Esc, source filter, pagination), and `ApplicationDossier` with left-aligned sub-tabs (`Overview & Match`, `Resume & Cover Letter`, `Submission & Screenshots`, `Audit Timeline`).
- [ ] Renders inline previews for `resume.pdf` and `cover_letter.pdf`, `cover_letter.txt`, `package.json`, `pre_submit.png`, `confirmation.png`, provenance/fallback warnings, and chronological audit history.
- [ ] Provides a dedicated slim action footer for `Approve`/`Skip` (`awaiting_approval`) and manual `Requeue` (`failed`/`submission` with mandatory explicit confirmation checkbox on `submission` per ADR 0005).
- [ ] Covers all 7 UI states (ideal, empty, skeleton loading, truncated partial, error with retry, success toast/status, disabled with explanation) using Tailwind utility classes with zero layout inline styles.
- [ ] Verified with Vitest + React Testing Library component integration tests and clean `tsc --noEmit`.
