# 10: Ashby `ATS Submitter`

**What to build:** Implement and register the Ashby `ATS Submitter` adapter in `Stage.SUBMISSION`, automating Ashby form filling, `Tailored Package` PDF upload, `Master Profile` screening Q&A mapping, human handoff detection, `--stop-before-submit` pre-submit pause support, and confirmation capture.

**Blocked by:** 14: Submission runtime, `ATS Submitter` protocol & `--stop-before-submit` safety mode (`jobbot submit`)

**Status:** done

- [x] Ashby apply URLs route automatically to the Ashby `ATS Submitter` adapter.
- [x] Mapped `identity`, links, `screening_answers`, and `custom_qa` fields plus `resume.pdf` and optional cover letter artifacts populate cleanly against Ashby HTML form fixtures.
- [x] Any unmapped required field or anti-bot/verification challenge triggers the shared human-handoff pause rather than guessing an answer.
- [x] Successful submission captures `confirmation.png` and Ashby confirmation metadata in `submission_outcome`.
