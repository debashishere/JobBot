# 13: Typed stage contracts & Cover Letter PDF renderer

**What to build:** Define typed, JSON-round-trippable stage payload contracts (`MatchAssessment`, `TailoredPackage`, `ProvenanceReport`, `SubmissionOutcome`) aligned with `Application`, and add `CoverLetterDocument` + `CoverLetterPdfRenderer` to `src/jobbot/pdf.py` enforcing white/black styling and verified 1-page PDF fit.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `MatchAssessment`, `TailoredPackage`, `ProvenanceReport`, and `SubmissionOutcome` dataclasses/models round-trip losslessly to/from JSON `dict` payloads persisted in `DurableJobQueue` while preserving backward compatibility with existing queue tests.
- [x] `MatchAssessment` models deterministic `hard_constraint_rejections`, `embedding_similarity`, `top_bullet_ids`, `fit_score`, `missing_must_haves`, `matching_highlights`, and `skipped_reason`.
- [x] `TailoredPackage` models artifact paths (`resume_pdf_path`, `cover_letter_pdf_path`, `cover_letter_txt_path`, `package_json_path`), `kept_bullet_ids`, `trimmed_bullet_ids`, `provenance_report`, and `auto_approved` metadata.
- [x] `SubmissionOutcome` models `ats_adapter`, `mode` (`live` vs `stop_before_submit`), `final_url`, `confirmation_text`, `submitted_at`, and screenshot paths (`confirmation.png` / `pre_submit.png`).
- [x] `CoverLetterDocument` and `CoverLetterPdfRenderer` render white-paper/black-text HTML via `PdfPageSession`, verify `page_count == 1`, step down density/margins when overflowing, and raise `SinglePageFitError` without writing a file if 1-page fit fails.
