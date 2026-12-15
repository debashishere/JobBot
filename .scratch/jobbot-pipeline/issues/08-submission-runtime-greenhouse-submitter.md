# 08: Greenhouse `ATS Submitter`

**What to build:** Implement and register the Greenhouse `ATS Submitter` adapter against the `Stage.SUBMISSION` runtime and protocol (`#14`), automating Greenhouse form filling, `Tailored Package` PDF upload, `Master Profile` screening Q&A mapping, human-handoff detection, `--stop-before-submit` pre-submit pause support, and confirmation capture.

**Blocked by:** 14: Submission runtime, `ATS Submitter` protocol & `--stop-before-submit` safety mode (`jobbot submit`)

**Status:** done

- [x] Greenhouse apply URLs route automatically to the Greenhouse `ATS Submitter` adapter.
- [x] Mapped `identity`, `screening_answers`, and matching `custom_qa` fields plus `resume.pdf` (and `cover_letter.pdf`/text when present) populate cleanly against local Greenhouse HTML form fixtures.
- [x] Any unmapped required question, verification prompt, or CAPTCHA triggers the shared human-handoff pause rather than guessing an answer.
- [x] Supports `--stop-before-submit` dry-run mode (stopping cleanly before the final Submit click and capturing `pre_submit.png`) as well as live submission capturing `confirmation.png` and Greenhouse confirmation metadata in `submission_outcome`.
