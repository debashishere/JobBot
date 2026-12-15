# 18: Real-data sandbox run & golden evaluation harness (`--sandbox-db`)

**What to build:** Add an isolated sandbox testing mode and golden evaluation runner for real-world testing—running discovery → matching → tailoring → `jobbot review` → `--stop-before-submit` browser dry-runs against real public ATS boards and real LLM/embedding providers using a dedicated sandbox DB/artifacts directory, plus a structured run evaluation report.

**Blocked by:** 11: Unified pipeline CLI (`jobbot run`) & local E2E verification; 16: Queue inspection & manual recovery CLI (`jobbot status`, `jobbot show`, `jobbot retry`); 17: Environment & provider preflight (`jobbot doctor`)

**Status:** done

- [x] `--sandbox-db` / `--sandbox-dir` (or dedicated `jobbot eval` command) isolates SQLite DB, embedding vectors, browser user-data profile, and tailored artifacts from any production workspace state.
- [x] Supports running bounded real-board tests (`--limit` postings per source) against public Greenhouse, Lever, Ashby, and RSS boards without modifying production files.
- [x] Produces a structured evaluation report (JSON + terminal summary) tracking per-stage latencies, LLM call count, `Hard Constraints` rejection breakdown, `EmbeddingStore` pre-filter pass rate, `Provenance Checker` fallback rate, and 1-page PDF verification pass rate.
- [x] Includes a documented real-testing checklist/smoke flow covering `jobbot doctor` → sandbox `jobbot run` → `jobbot review` → `jobbot submit --stop-before-submit` (`pre_submit.png` visual verification) before live submission is enabled.
