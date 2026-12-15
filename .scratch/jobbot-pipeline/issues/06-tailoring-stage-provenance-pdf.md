# 06: Tailoring Stage (`Provenance Checker` + 1-page PDF `Tailored Package`)

**What to build:** Implement the `Stage.TAILORING` worker generating a grounded `Tailored Package` (`resume.pdf`, `cover_letter.pdf`, `cover_letter.txt`, and `package.json` under a per-application artifacts directory), enforcing deterministic `Provenance Checker` verification (ADR 0004), rendering verified 1-page PDFs via the shared Playwright Chromium browser helper (ADR 0003), persisting typed `TailoredPackage` payloads, and transitioning items to `AWAITING_APPROVAL` (or `PENDING_SUBMISSION` when opt-in auto-approval applies).

**Blocked by:** 01: Master Profile loader, validation & example template; 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 04: Embedding & LLM provider clients + profile embedding sync; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 13: Typed stage contracts & Cover Letter PDF renderer; 15: Playwright Chromium setup & real-PDF integration tests

**Status:** done

- [x] The tailoring step selects `Verified Bullet` IDs and priorities from `Master Profile` and drafts a tailored summary and cover letter using `Match Assessment` context when present.
- [x] Deterministic `Provenance Checker` rejects unknown `bullet_id` references, missing explicit `metrics`, or newly introduced unverified numbers; on failure it retries once with violation feedback and otherwise falls back to canonical `Verified Bullet` text (recording fallback metadata).
- [x] Both `resume.pdf` and `cover_letter.pdf` render onto verified single pages via a shared async Playwright browser instance; if `SinglePageFitError` occurs, summary/lowest-priority entries are trimmed once before failing the stage (`FAILED`).
- [x] Per-application artifacts (`resume.pdf`, `cover_letter.pdf`, `cover_letter.txt`, `package.json`) are written to disk and referenced alongside `kept_bullet_ids`, `trimmed_bullet_ids`, and provenance report in `tailored_package`.
- [x] Completed applications pause at `AWAITING_APPROVAL` by default, or transition to `PENDING_SUBMISSION` with an `"auto_approved"` audit event only when opt-in trusted-ATS config is enabled, `fit_score >= threshold`, and zero provenance fallbacks occurred.
