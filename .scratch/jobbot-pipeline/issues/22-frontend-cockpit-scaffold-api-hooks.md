# 22: `Pipeline Cockpit` frontend scaffold, API client, and `useCockpit` hook

**What to build:** Scaffold the React + TypeScript + Vite + Tailwind CSS `Pipeline Cockpit` workspace under `frontend/` (building into `src/jobbot/ui_static/` per `ADR 0008`) along with strict TypeScript contracts, a typed HTTP client, and the headless `useCockpit` orchestration hook.

**Blocked by:** 21: FastAPI HTTP/SSE server, `RunManager`, and `jobbot ui` CLI

**Status:** ready-for-agent

- [ ] Configures `frontend/` (`package.json`, `vite.config.ts` with `outDir: "../src/jobbot/ui_static"` and `/api` dev proxy, strict `tsconfig.json`, Tailwind CSS, and Vitest + React Testing Library setup).
- [ ] Defines strict TypeScript types (`cockpit.types.ts`) with discriminated unions and zero `any`, centralized route/status/filter constants (`cockpitConstants.ts`), and typed `cockpitClient.ts` parsing `ApiErrorEnvelope`.
- [ ] Implements headless `useCockpit` hook managing queue filters/pagination, selected `ApplicationDetail` fetching, `EventSource` SSE subscriptions with reconnect status, approval/requeue actions, run triggers, handoff resolution, and keyboard triage shortcuts (`j`/`k`, `a`/`s`, `Esc`).
- [ ] Verified with `npm --prefix frontend run typecheck` (`tsc --noEmit`) and Vitest unit/hook tests.
