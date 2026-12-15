"""Unit tests for AshbySubmitter URL routing and default registry wiring."""

from __future__ import annotations

import pytest

from jobbot import (
    ATSSubmitter,
    AshbySubmitter,
    build_default_submitter_registry,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/12345678-1234-1234-1234-1234567890ab/application", True),
        ("https://jobs.ashbyhq.com/acme/12345678-1234-1234-1234-1234567890ab", True),
        ("https://jobs.eu.ashbyhq.com/acme/role-123/application", True),
        ("http://ashbyhq.com/acme/role-123", True),
        ("https://boards.greenhouse.io/acme/jobs/123456", False),
        ("https://jobs.lever.co/acme/123", False),
        ("https://evil-ashbyhq.com/acme/123/application", False),
        ("https://ashbyhq.com.evil.com/acme/123/application", False),
        ("ftp://jobs.ashbyhq.com/acme/123/application", False),
        ("", False),
    ],
)
def test_ashby_submitter_matches_expected_urls(url: str, expected: bool) -> None:
    submitter = AshbySubmitter()
    assert isinstance(submitter, ATSSubmitter)
    assert submitter.adapter_name == "ashby"
    assert submitter.matches_url(url) is expected


def test_default_submitter_registry_routes_ashby_urls() -> None:
    registry = build_default_submitter_registry()
    resolved = registry.resolve(
        "https://jobs.ashbyhq.com/acme/12345678-1234-1234-1234-1234567890ab/application"
    )
    assert isinstance(resolved, AshbySubmitter)
    assert resolved.adapter_name == "ashby"
    assert registry.resolve("https://careers.unknown-portal.example/jobs/1") is None
