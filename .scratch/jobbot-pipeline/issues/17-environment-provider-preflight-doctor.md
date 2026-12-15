# 17: Environment & provider preflight (`jobbot doctor`)

**What to build:** Implement and register the `jobbot doctor` diagnostic CLI command to validate local configuration, `Master Profile` integrity, SQLite queue/embedding compatibility, Playwright Chromium availability, and optional live connectivity checks for configured model providers and `Job Source` endpoints.

**Blocked by:** 01: Master Profile loader, validation & example template; 03: Direct ATS & RSS Job Source discovery (`jobbot discover`); 04: Embedding & LLM provider clients + profile embedding sync; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 15: Playwright Chromium setup & real-PDF integration tests

**Status:** done

- [x] `jobbot doctor` validates `JobBotConfig`, loads and validates `Master Profile`, checks SQLite `DurableJobQueue` and `EmbeddingStore` schema/dimension consistency, and verifies Playwright Chromium can launch.
- [x] `--check-providers` performs lightweight round-trip probes against configured `EmbeddingProvider` and `LLMClient` endpoints (e.g., Ollama/OpenAI/Anthropic) and reports latency and dimension/JSON-mode health.
- [x] `--check-sources` performs read-only HTTP GET checks against configured `Job Source` boards/feeds and reports HTTP status and sample posting count without mutating the queue.
- [x] Outputs a structured pass/warn/fail checklist with actionable remediation hints and exits non-zero when required local checks fail.
