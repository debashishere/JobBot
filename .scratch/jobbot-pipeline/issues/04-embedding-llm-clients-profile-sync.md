# 04: Embedding & LLM provider clients + profile embedding sync

**What to build:** Add thin async `EmbeddingProvider` and `LLMClient` protocols with lightweight `httpx` adapters (OpenAI-compatible, Anthropic, and local Ollama) driven by `JobBotConfig` per-stage provider settings, plus `model_id`/`content_hash` tracking in `EmbeddingStore` and an idempotent `sync_profile_embeddings` routine for `Master Profile`.

**Blocked by:** 01: Master Profile loader, validation & example template; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`)

**Status:** done

- [x] `EmbeddingProvider` and `LLMClient` protocols support structured JSON generation and batch/single embedding calls, with `httpx` implementations for OpenAI-compatible, Anthropic, and Ollama endpoints tested against HTTP mock responses.
- [x] `EmbeddingStore` tracks `model_id` and `content_hash` per `(kind, item_id)` and migrates existing SQLite embedding tables cleanly on `open()`.
- [x] `sync_profile_embeddings` embeds the `Master Profile` summary/skills and each `Verified Bullet`, skips entries whose `(model_id, content_hash)` already match, re-embeds modified entries, and deletes orphaned vectors removed from `Master Profile`.
- [x] Switching the configured embedding model or editing a single bullet in `Master Profile` triggers re-embedding only where needed and keeps similarity search dimension-consistent.
