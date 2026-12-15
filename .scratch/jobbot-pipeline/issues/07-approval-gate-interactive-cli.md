# 07: Approval Gate interactive CLI (`jobbot review`)

**What to build:** Build and register the interactive `jobbot review` terminal workflow for the `Approval Gate`, listing `AWAITING_APPROVAL` applications, displaying typed `Match Assessment`, provenance/trim metadata, and cover letter text, opening rendered PDFs in macOS Preview on demand, and recording explicit `Approve` or `Skip` decisions in the `Durable Job Queue`.

**Blocked by:** 02: Cross-source dedup, listing metadata & safe queue crash-recovery; 06: Tailoring Stage (`Provenance Checker` + 1-page PDF `Tailored Package`); 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 13: Typed stage contracts & Cover Letter PDF renderer

**Status:** done

- [x] Running `jobbot review` queries `AWAITING_APPROVAL` applications from `Durable Job Queue` and exits cleanly with a clear message when the review queue is empty.
- [x] For each item, the CLI displays role/company, `apply_url`, `Match Assessment` (`fit_score`, `matching_highlights`, `missing_must_haves`), provenance fallbacks and trimmed bullets, plus the tailored cover letter text.
- [x] Pressing `o` opens `resume.pdf` and `cover_letter.pdf` via the OS PDF opener (injected/mocked in unit tests) without changing application status.
- [x] Pressing `a` records `ApprovalDecision.APPROVE` (`PENDING_SUBMISSION`), `s` records `ApprovalDecision.SKIP` (`SKIPPED`), and `q` quits cleanly leaving remaining items in `AWAITING_APPROVAL`.
