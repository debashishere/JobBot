# 01: Master Profile loader, validation & example template

**What to build:** Load and validate a single local `Master Profile` JSON file (alongside a committed example template) into frozen domain dataclasses covering candidate identity, `Verified Bullet` entries (`bullet_id`, canonical `text`, `priority`, `tags`, optional explicit `metrics`), work/project/education entries, skills, `Hard Constraints`, typed `screening_answers`, and `custom_qa`.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] Validating a complete `Master Profile` JSON file returns typed, immutable domain objects with all `Verified Bullet` IDs, priorities, tags, and optional `metrics` preserved.
- [x] Duplicate `bullet_id` values, missing required identity/screening fields, or malformed `Hard Constraints` fail fast with clear validation errors naming the offending field.
- [x] `Hard Constraints` models `work_modes`, `locations`, `requires_sponsorship`, `min_base_salary`, `excluded_companies`, `target_titles`, and `excluded_title_keywords`, plus a deterministic evaluator that passes through missing `Job Listing` fields rather than auto-rejecting.
- [x] Typed `screening_answers` (work authorization, sponsorship, notice period, salary expectation, relocation, EEO default policy) and `custom_qa` (`patterns` + `answer`) resolve recurring prompts deterministically without synthesizing unconfigured legal/screening answers.
- [x] An example `Master Profile` template is included and passes the loader's validation in automated tests.
