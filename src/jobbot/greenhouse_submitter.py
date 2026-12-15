"""Greenhouse ATS Submitter adapter for Stage.SUBMISSION."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from jobbot._ats_forms import build_discover_controls_js, ensure_form_hydrated, run_ats_form_submission
from jobbot.submission import ATSSubmissionResult, SubmissionRequest


_GREENHOUSE_FORM_SELECTORS = "#application_form, form[action*='greenhouse'], form"
_DISCOVER_GREENHOUSE_CONTROLS_JS = build_discover_controls_js(_GREENHOUSE_FORM_SELECTORS)


class GreenhouseSubmitter:
    """Playwright ATSSubmitter adapter for Greenhouse application forms."""

    adapter_name: str = "greenhouse"

    def matches_url(self, apply_url: str) -> bool:
        """Return True if apply_url points to a Greenhouse board or embedded gh_jid job."""
        parsed = urlsplit(apply_url.strip())
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        hostname = (parsed.hostname or "").lower()
        if hostname == "greenhouse.io" or hostname.endswith(".greenhouse.io"):
            return True
        query = parse_qs(parsed.query, keep_blank_values=False)
        gh_jid = query.get("gh_jid")
        return bool(gh_jid and any(value.strip() for value in gh_jid))

    async def submit(self, request: SubmissionRequest) -> ATSSubmissionResult:
        """Fill and submit (or pause before submit) a Greenhouse application form."""
        await request.page.goto(request.application.listing.apply_url, wait_until="domcontentloaded")
        await ensure_form_hydrated(request.page, _GREENHOUSE_FORM_SELECTORS)
        return await run_ats_form_submission(
            request,
            ats_label="Greenhouse",
            discover_controls_js=_DISCOVER_GREENHOUSE_CONTROLS_JS,
            preferred_submit_selectors=("#submit_app",),
        )
