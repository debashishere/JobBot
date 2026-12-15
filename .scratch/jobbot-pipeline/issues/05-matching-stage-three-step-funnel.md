# 05: Matching Stage (`Hard Constraints` → embeddings → LLM `Match Assessment`)

**What to build:** Implement the `Stage.MATCHING` worker inside `PipelineRuntime` executing the sequential three-step funnel (`Hard Constraints` → `EmbeddingStore` cosine pre-filter and top-K bullet retrieval → structured LLM `Match Assessment`) using `JobBotConfig` thresholds and persisting typed `MatchAssessment` payloads as each `Application` routes to `PENDING_TAILORING` or `SKIPPED`.

**Blocked by:** 01: Master Profile loader, validation & example template; 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 04: Embedding & LLM provider clients + profile embedding sync; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 13: Typed stage contracts & Cover Letter PDF renderer

**Status:** done

- [x] `Job Listing` items violating `Hard Constraints` short-circuit immediately to `SKIPPED` with deterministic rejection reasons in `match_assessment` and zero embedding or LLM calls.
- [x] Listings passing `Hard Constraints` are embedded, scored against `Master Profile` via `EmbeddingStore`, and gated by `min_embedding_similarity`; scores below threshold route to `SKIPPED` without calling the LLM.
- [x] Listings passing the embedding pre-filter retrieve top-K `Verified Bullet` matches and invoke `LLMClient` to produce a structured `Match Assessment` (`fit_score`, `missing_must_haves`, `matching_highlights`).
- [x] Applications with `fit_score >= min_fit_score` transition to `PENDING_TAILORING`, while lower scores transition to `SKIPPED`, with the full `Match Assessment` persisted in all outcomes.
- [x] Verified end-to-end through `PipelineRuntime.run_until_idle()` using fake `EmbeddingProvider` and `LLMClient` implementations.
