# 14: Submission runtime, `ATS Submitter` protocol & `--stop-before-submit` safety mode (`jobbot submit`)

**What to build:** Build the `Stage.SUBMISSION` runtime (`jobbot submit`) using the shared persistent headed Playwright browser context and `ATS Submitter` protocol—handling unsupported portals explicitly, pausing for human intervention on CAPTCHAs/verification/unmapped required fields, supporting a `--stop-before-submit` dry-run mode for safe real testing, and never auto-requeueing crashed `SUBMISSION` claims (ADR 0005).

**Blocked by:** 01: Master Profile loader, validation & example template; 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 13: Typed stage contracts & Cover Letter PDF renderer; 15: Playwright Chromium setup & real-PDF integration tests

**Status:** done

- [x] `jobbot submit` launches a persistent headed Playwright browser context (`launch_persistent_context`, `headless=False` by default) and claims `PENDING_SUBMISSION` applications without ever auto-requeueing crashed `SUBMISSION` rows (ADR 0005).
- [x] Defines the `ATSSubmitter` protocol and URL-based adapter registry; apply URLs not matching a registered adapter fail cleanly (`FAILED`) with `unsupported_ats` and the `apply_url` recorded for manual application.
- [x] Shared human-handoff controller pauses without guessing on CAPTCHAs, verification prompts, or unmapped required fields and prompts the operator in the terminal (`[s]ubmitted`, `[k]ip`, `[f]ail`) after manual completion in the browser.
- [x] `--stop-before-submit` mode runs adapter navigation, field filling, Q&A mapping, and file uploads up to the final Submit action, captures `pre_submit.png`, logs the pre-submit state, and pauses/exits cleanly without clicking Submit or marking the `Application` as `SUBMITTED`.
- [x] Confirmed live submissions transition to `SUBMITTED` and persist `confirmation.png` plus typed `SubmissionOutcome` metadata (`final_url`, `confirmation_text`, `submitted_at`, `ats_adapter`) in `submission_outcome`.
