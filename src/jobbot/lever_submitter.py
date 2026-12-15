"""Lever ATS Submitter adapter for Stage.SUBMISSION."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from jobbot._ats_forms import build_discover_controls_js, ensure_form_hydrated, run_ats_form_submission
from jobbot.submission import ATSSubmissionResult, SubmissionRequest


_LEVER_FORM_SELECTORS = "#application-form, form.application-form, form[action*='lever'], form"
_LEVER_TRIGGER_SELECTORS = "a.postings-btn[href*='/apply'], a[href$='/apply'], a[href*='/apply']"
_DISCOVER_LEVER_CONTROLS_JS = build_discover_controls_js(_LEVER_FORM_SELECTORS)


async def _ensure_lever_apply_form(page: Any) -> None:
    await ensure_form_hydrated(page, _LEVER_FORM_SELECTORS, _LEVER_TRIGGER_SELECTORS)


class LeverSubmitter:
    """Playwright ATSSubmitter adapter for Lever application forms."""

    adapter_name: str = "lever"

    def matches_url(self, apply_url: str) -> bool:
        """Return True if apply_url points to a Lever job posting or apply form."""
        parsed = urlsplit(apply_url.strip())
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        hostname = (parsed.hostname or "").lower()
        return hostname == "lever.co" or hostname.endswith(".lever.co")

    async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
        """Fill and submit (or pause before submit) a Lever application form."""
        page = request.page
        await page.goto(request.application.listing.apply_url, wait_until="domcontentloaded")
        await _ensure_lever_apply_form(page)
        return await run_ats_form_submission(
            request,
            ats_label="Lever",
            discover_controls_js=_DISCOVER_LEVER_CONTROLS_JS,
            preferred_submit_selectors=("#btn-submit",),
        )
