"""Unit tests for LeverSubmitter URL routing and default registry wiring."""

from __future__ import annotations

import pytest

from jobbot import (
    ATSSubmitter,
    LeverSubmitter,
    build_default_submitter_registry,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://jobs.lever.co/acme/12345678-1234-1234-1234-1234567890ab/apply", True),
        ("https://jobs.lever.co/acme/12345678-1234-1234-1234-1234567890ab", True),
        ("https://jobs.eu.lever.co/acme/role-123/apply", True),
        ("https://apply.lever.co/acme/role-123", True),
        ("http://lever.co/acme/role-123", True),
        ("https://boards.greenhouse.io/acme/jobs/123456", False),
        ("https://jobs.ashbyhq.com/acme/123", False),
        ("https://evil-lever.co/acme/123/apply", False),
        ("https://lever.co.evil.com/acme/123/apply", False),
        ("ftp://jobs.lever.co/acme/123/apply", False),
        ("", False),
    ],
)
def test_lever_submitter_matches_expected_urls(url: str, expected: bool) -> None:
    submitter = LeverSubmitter()
    assert isinstance(submitter, ATSSubmitter)
    assert submitter.adapter_name == "lever"
    assert submitter.matches_url(url) is expected


def test_default_submitter_registry_routes_lever_urls() -> None:
    registry = build_default_submitter_registry()
    resolved = registry.resolve("https://jobs.lever.co/acme/12345678-1234-1234-1234-1234567890ab/apply")
    assert isinstance(resolved, LeverSubmitter)
    assert resolved.adapter_name == "lever"
    assert registry.resolve("https://careers.unknown-portal.example/jobs/1") is None
