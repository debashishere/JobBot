"""Ashby ATS Submitter adapter for Stage.SUBMISSION."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from jobbot._ats_forms import build_discover_controls_js, ensure_form_hydrated, run_ats_form_submission
from jobbot.submission import ATSSubmissionResult, SubmissionRequest


_ASHBY_FORM_SELECTORS = "form.ashby-application-form, form[action*='ashby'], form"
_ASHBY_TRIGGER_SELECTORS = (
    "a.ashby-job-posting-apply-button, a[href$='/application'], "
    "a[href*='/application'], button.ashby-job-posting-apply-button"
)
_DISCOVER_ASHBY_CONTROLS_JS = build_discover_controls_js(_ASHBY_FORM_SELECTORS)


async def _ensure_ashby_apply_form(page: Any) -> None:
    await ensure_form_hydrated(page, _ASHBY_FORM_SELECTORS, _ASHBY_TRIGGER_SELECTORS)


class AshbySubmitter:
    """Playwright ATSSubmitter adapter for Ashby application forms."""

    adapter_name: str = "ashby"

    def matches_url(self, apply_url: str) -> bool:
        """Return True if apply_url points to an Ashby job posting or application form."""
        parsed = urlsplit(apply_url.strip())
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        hostname = (parsed.hostname or "").lower()
        return hostname == "ashbyhq.com" or hostname.endswith(".ashbyhq.com")

    async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
        """Fill and submit (or pause before submit) an Ashby application form."""
        page = request.page
        await page.goto(request.application.listing.apply_url, wait_until="domcontentloaded")
        await _ensure_ashby_apply_form(page)
        return await run_ats_form_submission(
            request,
            ats_label="Ashby",
            discover_controls_js=_DISCOVER_ASHBY_CONTROLS_JS,
            preferred_submit_selectors=("button.ashby-application-form-submit-button",),
        )
