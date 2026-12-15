# 15: Playwright Chromium setup & real-PDF integration tests

**What to build:** Provide a shared async Playwright Chromium browser helper (`src/jobbot/browser.py`) for headless PDF rendering and persistent headed submission sessions, document/automate Chromium browser installation (`playwright install chromium`), and add real-Chromium integration tests verifying `ResumePdfRenderer` and `CoverLetterPdfRenderer`.

**Blocked by:** 12: Packaging, unified configuration loader & CLI skeleton (`jobbot`); 13: Typed stage contracts & Cover Letter PDF renderer

**Status:** done

- [x] `src/jobbot/browser.py` manages headless Chromium contexts for `PlaywrightPageAdapter` PDF rendering and persistent headed contexts (`launch_persistent_context`) for `Stage.SUBMISSION`, with clean async context-manager teardown.
- [x] Provides a reproducible setup command/script (`playwright install chromium`) and clear error message if the Chromium binary is missing.
- [x] `@pytest.mark.integration` tests drive `ResumePdfRenderer` and `CoverLetterPdfRenderer` against real Playwright Chromium to produce actual `resume.pdf` and `cover_letter.pdf` files.
- [x] Integration tests verify real PDF output has `page_count == 1`, valid `%PDF` bytes, and triggers density step-down / bullet trimming accurately against real Chromium DOM height measurements.
