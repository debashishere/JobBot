"""Unit tests for GreenhouseSubmitter URL routing and default registry wiring."""

from __future__ import annotations

import pytest

from jobbot import (
    ATSSubmitter,
    GreenhouseSubmitter,
    build_default_submitter_registry,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/acme/jobs/123456", True),
        ("https://job-boards.greenhouse.io/acme/jobs/987654", True),
        ("https://boards.eu.greenhouse.io/acme/jobs/42", True),
        ("https://job-boards.eu.greenhouse.io/acme/jobs/42", True),
        ("http://greenhouse.io/jobs/1", True),
        ("https://acme.example.com/careers?gh_jid=123456", True),
        ("https://jobs.lever.co/acme/123", False),
        ("https://jobs.ashbyhq.com/acme/123", False),
        ("https://evilgreenhouse.io/acme/jobs/123", False),
        ("https://greenhouse.io.evil.com/acme/jobs/123", False),
        ("https://acme.example.com/careers?gh_jid=", False),
        ("ftp://boards.greenhouse.io/acme/jobs/123", False),
        ("", False),
    ],
)
def test_greenhouse_submitter_matches_expected_urls(url: str, expected: bool) -> None:
    submitter = GreenhouseSubmitter()
    assert isinstance(submitter, ATSSubmitter)
    assert submitter.adapter_name == "greenhouse"
    assert submitter.matches_url(url) is expected


def test_default_submitter_registry_routes_greenhouse_urls() -> None:
    registry = build_default_submitter_registry()
    resolved = registry.resolve("https://boards.greenhouse.io/acme/jobs/123456")
    assert isinstance(resolved, GreenhouseSubmitter)
    assert resolved.adapter_name == "greenhouse"
    assert registry.resolve("https://careers.unknown-portal.example/jobs/1") is None
