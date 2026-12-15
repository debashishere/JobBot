"""Tests for ATS & RSS Job Source adapters, DiscoveryRunner, and jobbot discover CLI."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from jobbot.cli import app
from jobbot.config import (
    AshbySourceConfig,
    GreenhouseSourceConfig,
    JobSpySourceConfig,
    LeverSourceConfig,
    RssSourceConfig,
)
from jobbot.discovery import (
    AshbyJobSource,
    DiscoveryReport,
    DiscoveryRunner,
    GreenhouseJobSource,
    JobSource,
    JobSpyNotInstalledError,
    JobSpySource,
    LeverJobSource,
    RssJobSource,
    SourceDiscoverySummary,
    build_sources,
)
from jobbot.models import ApplicationStatus, JobListing
from jobbot.queue import DurableJobQueue


async def test_greenhouse_source_normalizes_jobs_and_optional_metadata() -> None:
    payload = {
        "jobs": [
            {
                "id": 987654,
                "title": "Senior Backend Engineer",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/987654",
                "updated_at": "2026-12-10T15:30:00-05:00",
                "location": {"name": "Remote - US"},
                "content": "&lt;p&gt;Build &lt;strong&gt;Python&lt;/strong&gt; pipelines.&lt;/p&gt;",
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/boards/acme/jobs"
        assert request.url.params["content"] == "true"
        return httpx.Response(200, json=payload)

    config = GreenhouseSourceConfig(
        type="greenhouse",
        board_token="acme",
        name="Acme Corp",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = GreenhouseJobSource(config, client)
        assert isinstance(source, JobSource)
        assert source.source_name == "Acme Corp"
        assert source.source_type == "greenhouse"
        listings = await source.fetch_listings()

    assert len(listings) == 1
    listing = listings[0]
    assert isinstance(listing, JobListing)
    assert listing.job_id == "987654"
    assert listing.title == "Senior Backend Engineer"
    assert listing.company == "Acme Corp"
    assert listing.apply_url == "https://boards.greenhouse.io/acme/jobs/987654"
    assert listing.description == "Build Python pipelines."
    assert listing.posted_at == datetime(2026, 12, 10, 20, 30, tzinfo=timezone.utc)
    assert listing.source == "greenhouse"
    assert listing.location == "Remote - US"
    assert listing.work_mode == "remote"
    assert listing.salary_min is None
    assert listing.salary_max is None


async def test_lever_source_normalizes_workplace_type_and_salary_range() -> None:
    payload = [
        {
            "id": "lever-42",
            "text": "Staff Platform Engineer",
            "hostedUrl": "https://jobs.lever.co/northwind/lever-42",
            "applyUrl": "https://jobs.lever.co/northwind/lever-42/apply",
            "createdAt": 1796860800000,
            "categories": {"location": "New York, NY", "team": "Platform"},
            "workplaceType": "hybrid",
            "descriptionPlain": "Own core infrastructure.",
            "salaryRange": {"min": 180000, "max": 225000, "currency": "usd"},
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v0/postings/northwind"
        assert request.url.params["mode"] == "json"
        return httpx.Response(200, json=payload)

    config = LeverSourceConfig(type="lever", site="northwind", name="Northwind")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = LeverJobSource(config, client)
        assert isinstance(source, JobSource)
        assert source.source_name == "Northwind"
        assert source.source_type == "lever"
        listings = await source.fetch_listings()

    assert len(listings) == 1
    listing = listings[0]
    assert listing.job_id == "lever-42"
    assert listing.title == "Staff Platform Engineer"
    assert listing.company == "Northwind"
    assert listing.apply_url == "https://jobs.lever.co/northwind/lever-42/apply"
    assert listing.description == "Own core infrastructure."
    assert listing.posted_at == datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    assert listing.source == "lever"
    assert listing.location == "New York, NY"
    assert listing.work_mode == "hybrid"
    assert listing.salary_min == 180000
    assert listing.salary_max == 225000
    assert listing.currency == "USD"


async def test_ashby_source_normalizes_is_remote_and_compensation_components() -> None:
    payload = {
        "jobs": [
            {
                "id": "ashby-99",
                "title": "ML Systems Engineer",
                "location": "San Francisco, CA",
                "isRemote": True,
                "publishedAt": "2026-12-11T12:00:00Z",
                "jobUrl": "https://jobs.ashbyhq.com/localtech/ashby-99",
                "applyUrl": "https://jobs.ashbyhq.com/localtech/ashby-99/application",
                "descriptionHtml": "<div>Design local inference runtimes.</div>",
                "compensation": {
                    "summaryComponents": [
                        {
                            "compensationType": "Salary",
                            "currencyCode": "USD",
                            "minValue": 195000,
                            "maxValue": 240000,
                            "interval": "1 YEAR",
                        }
                    ]
                },
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/posting-api/job-board/localtech"
        assert request.url.params["includeCompensation"] == "true"
        return httpx.Response(200, json=payload)

    config = AshbySourceConfig(type="ashby", board_name="localtech")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        source = AshbyJobSource(config, client)
        assert isinstance(source, JobSource)
        assert source.source_name == "ashby:localtech"
        assert source.source_type == "ashby"
        listings = await source.fetch_listings()

    assert len(listings) == 1
    listing = listings[0]
    assert listing.job_id == "ashby-99"
    assert listing.title == "ML Systems Engineer"
    assert listing.company == "localtech"
    assert listing.apply_url == "https://jobs.ashbyhq.com/localtech/ashby-99/application"
    assert listing.description == "Design local inference runtimes."
    assert listing.posted_at == datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    assert listing.source == "ashby"
    assert listing.location == "San Francisco, CA"
    assert listing.work_mode == "remote"
    assert listing.salary_min == 195000
    assert listing.salary_max == 240000
    assert listing.currency == "USD"


async def test_rss_source_parses_rss_and_atom_feeds_and_rejects_malformed_xml() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <title>Example Jobs</title>
        <item>
          <guid>rss-101</guid>
          <title>Distributed Systems Engineer</title>
          <link>https://jobs.example.com/roles/101</link>
          <description>&lt;p&gt;Work on storage engines.&lt;/p&gt;</description>
          <pubDate>Fri, 11 Dec 2026 09:30:00 GMT</pubDate>
          <dc:creator>Example Labs</dc:creator>
          <location>Remote (US)</location>
        </item>
      </channel>
    </rss>"""

    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Atom Board</title>
      <entry>
        <id>atom-202</id>
        <title>AI Tooling Engineer</title>
        <link rel="alternate" href="https://jobs.example.com/roles/202" />
        <summary>Build developer agents.</summary>
        <updated>2026-12-12T08:15:00Z</updated>
      </entry>
    </feed>"""

    def make_transport(body: str) -> httpx.MockTransport:
        return httpx.MockTransport(lambda req: httpx.Response(200, text=body))

    rss_cfg = RssSourceConfig(
        type="rss",
        feed_url="https://jobs.example.com/rss.xml",
        name="Example Feed",
    )
    async with httpx.AsyncClient(transport=make_transport(rss_xml)) as client:
        rss_source = RssJobSource(rss_cfg, client)
        assert isinstance(rss_source, JobSource)
        assert rss_source.source_name == "Example Feed"
        assert rss_source.source_type == "rss"
        rss_listings = await rss_source.fetch_listings()

    assert len(rss_listings) == 1
    assert rss_listings[0].job_id == "rss-101"
    assert rss_listings[0].company == "Example Labs"
    assert rss_listings[0].apply_url == "https://jobs.example.com/roles/101"
    assert rss_listings[0].description == "Work on storage engines."
    assert rss_listings[0].posted_at == datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)
    assert rss_listings[0].location == "Remote (US)"
    assert rss_listings[0].work_mode == "remote"

    async with httpx.AsyncClient(transport=make_transport(atom_xml)) as client:
        atom_listings = await RssJobSource(rss_cfg, client).fetch_listings()

    assert len(atom_listings) == 1
    assert atom_listings[0].job_id == "atom-202"
    assert atom_listings[0].company == "Example Feed"
    assert atom_listings[0].apply_url == "https://jobs.example.com/roles/202"
    assert atom_listings[0].posted_at == datetime(2026, 12, 12, 8, 15, tzinfo=timezone.utc)

    async with httpx.AsyncClient(transport=make_transport("<rss><broken")) as client:
        with pytest.raises(ValueError, match="RSS/Atom"):
            await RssJobSource(rss_cfg, client).fetch_listings()


async def test_build_sources_constructs_enabled_adapters_and_skips_disabled() -> None:
    configs = (
        GreenhouseSourceConfig(type="greenhouse", board_token="acme", enabled=True),
        LeverSourceConfig(type="lever", site="northwind", enabled=False),
        AshbySourceConfig(type="ashby", board_name="localtech", enabled=True),
        RssSourceConfig(type="rss", feed_url="https://jobs.example.com/feed.xml", name="Feed"),
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200))) as client:
        sources = build_sources(configs, client)

    assert [(type(src), src.source_name) for src in sources] == [
        (GreenhouseJobSource, "greenhouse:acme"),
        (AshbyJobSource, "ashby:localtech"),
        (RssJobSource, "Feed"),
    ]


async def test_jobspy_optional_extra_guard_fails_only_when_enabled_source_missing_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    real_import = builtins.__import__

    def _missing_jobspy_import(name: str, *args, **kwargs):
        if name == "jobspy" or name.startswith("jobspy."):
            raise ModuleNotFoundError("No module named 'jobspy'", name="jobspy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _missing_jobspy_import)

    # Disabled jobspy + active ATS sources succeed without python-jobspy installed.
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200))) as client:
        sources = build_sources(
            (
                GreenhouseSourceConfig(type="greenhouse", board_token="acme"),
                JobSpySourceConfig(type="jobspy", search_term="Python Engineer", enabled=False),
            ),
            client,
        )
        assert [type(src) for src in sources] == [GreenhouseJobSource]

        enabled_cfg = JobSpySourceConfig(type="jobspy", search_term="Python Engineer", enabled=True)
        sources_with_jobspy = build_sources(
            (
                GreenhouseSourceConfig(type="greenhouse", board_token="acme"),
                enabled_cfg,
            ),
            client,
        )
        assert [type(src) for src in sources_with_jobspy] == [GreenhouseJobSource, JobSpySource]

    with pytest.raises(JobSpyNotInstalledError, match=r"\[jobspy\]"):
        await JobSpySource(enabled_cfg).fetch_listings()


async def test_jobspy_source_maps_query_params_and_normalizes_listings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_calls: list[dict[str, object]] = []
    fixed_now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    class _FakeDataFrame:
        def __init__(self, records: list[dict[str, object]]) -> None:
            self._records = records

        def to_dict(self, orient: str = "records") -> list[dict[str, object]]:
            assert orient == "records"
            return self._records

    def fake_scrape_jobs(**kwargs: object) -> _FakeDataFrame:
        captured_calls.append(dict(kwargs))
        return _FakeDataFrame(
            [
                {
                    "id": "in-101",
                    "site": "indeed",
                    "title": "Senior Python Engineer",
                    "company": "Acme",
                    "job_url": "https://www.indeed.com/viewjob?jk=in-101",
                    "job_url_direct": "https://boards.greenhouse.io/acme/jobs/101",
                    "location": "Austin, TX",
                    "is_remote": False,
                    "date_posted": date(2026, 12, 12),
                    "min_amount": 170000.0,
                    "max_amount": 200000.0,
                    "interval": "yearly",
                    "currency": "usd",
                    "description": "<p>Build <b>distributed</b> backends.</p>",
                },
                {
                    "id": "li-202",
                    "site": "linkedin",
                    "title": "Platform Engineer",
                    "company": "Northwind",
                    "job_url": "https://www.linkedin.com/jobs/view/202",
                    "job_url_direct": float("nan"),
                    "location": float("nan"),
                    "city": "Seattle",
                    "state": "WA",
                    "is_remote": True,
                    "date_posted": None,
                    "min_amount": 90.0,
                    "max_amount": 110.0,
                    "interval": "hourly",
                    "currency": "USD",
                    "description": float("nan"),
                },
            ]
        )

    monkeypatch.setitem(sys.modules, "jobspy", SimpleNamespace(scrape_jobs=fake_scrape_jobs))

    cfg = JobSpySourceConfig(
        type="jobspy",
        name="JobSpy Tech",
        search_term="Python Engineer",
        sites=("indeed", "linkedin"),
        location="United States",
        results_wanted=20,
        hours_old=72,
        country_indeed="USA",
        is_remote=False,
        job_type="fulltime",
        linkedin_fetch_description=True,
    )
    source = JobSpySource(cfg, clock=lambda: fixed_now)

    assert isinstance(source, JobSource)
    assert source.source_name == "JobSpy Tech"
    assert source.source_type == "jobspy"

    listings = await source.fetch_listings()

    assert captured_calls == [
        {
            "site_name": ["indeed", "linkedin"],
            "search_term": "Python Engineer",
            "location": "United States",
            "results_wanted": 20,
            "hours_old": 72,
            "country_indeed": "USA",
            "is_remote": False,
            "job_type": "fulltime",
            "linkedin_fetch_description": True,
        }
    ]
    assert len(listings) == 2

    first, second = listings
    assert first.job_id == "indeed:in-101"
    assert first.title == "Senior Python Engineer"
    assert first.company == "Acme"
    assert first.apply_url == "https://boards.greenhouse.io/acme/jobs/101"
    assert first.description == "Build distributed backends."
    assert first.posted_at == datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    assert first.source == "jobspy"
    assert first.location == "Austin, TX"
    assert first.work_mode is None
    assert first.salary_min == 170000
    assert first.salary_max == 200000
    assert first.currency == "USD"

    assert second.job_id == "linkedin:li-202"
    assert second.title == "Platform Engineer"
    assert second.company == "Northwind"
    assert second.apply_url == "https://www.linkedin.com/jobs/view/202"
    assert second.description == ""
    assert second.posted_at == fixed_now
    assert second.source == "jobspy"
    assert second.location == "Seattle, WA"
    assert second.work_mode == "remote"
    assert second.salary_min == 187200
    assert second.salary_max == 228800
    assert second.currency == "USD"


async def test_jobspy_source_runs_scrape_jobs_in_thread_without_blocking_and_isolates_errors(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    loop_thread_id = threading.get_ident()
    scrape_thread_ids: list[int] = []
    scrape_started = threading.Event()
    allow_scrape_finish = threading.Event()

    def blocking_scrape_jobs(**kwargs: object) -> list[dict[str, object]]:
        scrape_thread_ids.append(threading.get_ident())
        scrape_started.set()
        released = allow_scrape_finish.wait(timeout=2.0)
        assert released, "event loop was blocked by synchronous scrape_jobs call"
        return [
            {
                "id": "ind-7",
                "site": "indeed",
                "title": "Backend Engineer",
                "company": "Acme",
                "job_url": "https://www.indeed.com/viewjob?jk=ind-7",
                "date_posted": now,
                "description": "Python backend",
            }
        ]

    class _ConcurrentAsyncSource:
        source_name = "Concurrent ATS"
        source_type = "greenhouse"

        async def fetch_listings(self) -> list[JobListing]:
            # Yield to the event loop until the worker thread enters blocking_scrape_jobs,
            # then unblock it; this only succeeds if scrape_jobs runs off the event loop thread.
            for _ in range(100):
                if scrape_started.is_set():
                    break
                await asyncio.sleep(0.01)
            allow_scrape_finish.set()
            return [
                JobListing(
                    job_id="gh-1",
                    title="Staff Engineer",
                    company="Northwind",
                    apply_url="https://boards.greenhouse.io/northwind/jobs/1",
                    description="Systems role",
                    posted_at=now,
                    source="greenhouse",
                )
            ]

    def failing_scrape_jobs(**kwargs: object) -> list[dict[str, object]]:
        raise RuntimeError("429 Too Many Requests")

    jobspy_cfg = JobSpySourceConfig(type="jobspy", search_term="Backend Engineer", name="JobSpy Ok")
    failing_cfg = JobSpySourceConfig(type="jobspy", search_term="Backend Engineer", name="JobSpy Fail")

    async with DurableJobQueue(tmp_path / "queue.sqlite3") as queue:
        runner = DiscoveryRunner(
            queue,
            [
                JobSpySource(jobspy_cfg, scrape_fn=blocking_scrape_jobs, clock=lambda: now),
                _ConcurrentAsyncSource(),
                JobSpySource(failing_cfg, scrape_fn=failing_scrape_jobs, clock=lambda: now),
            ],
            max_concurrency=3,
            clock=lambda: now,
        )
        report = await runner.run()

    assert scrape_thread_ids and scrape_thread_ids[0] != loop_thread_id
    assert report.total_discovered == 2
    assert report.total_enqueued == 2
    assert report.total_errors == 1
    assert report.sources[2].source_name == "JobSpy Fail"
    assert report.sources[2].error == "RuntimeError: 429 Too Many Requests"


class _FakeJobSource:
    def __init__(self, source_name: str, source_type: str, listings: list[JobListing]) -> None:
        self._source_name = source_name
        self._source_type = source_type
        self._listings = listings

    @property
    def source_name(self) -> str:
        return self._source_name

    @property
    def source_type(self) -> str:
        return self._source_type

    async def fetch_listings(self) -> list[JobListing]:
        return list(self._listings)


async def test_discovery_runner_filters_stale_postings_before_enqueueing(tmp_path: Path) -> None:
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    recent_listing = JobListing(
        job_id="recent-1",
        title="Recent Role",
        company="Acme",
        apply_url="https://jobs.example.com/recent-1",
        description="Fresh posting",
        posted_at=now - timedelta(days=5),
        source="greenhouse",
    )
    boundary_listing = JobListing(
        job_id="boundary-2",
        title="Boundary Role",
        company="Acme",
        apply_url="https://jobs.example.com/boundary-2",
        description="Exactly at max_age_days boundary",
        posted_at=now - timedelta(days=14),
        source="greenhouse",
    )
    stale_listing = JobListing(
        job_id="stale-3",
        title="Stale Role",
        company="Acme",
        apply_url="https://jobs.example.com/stale-3",
        description="Too old",
        posted_at=now - timedelta(days=15),
        source="greenhouse",
    )
    source = _FakeJobSource(
        "Acme Greenhouse",
        "greenhouse",
        [recent_listing, boundary_listing, stale_listing],
    )

    async with DurableJobQueue(tmp_path / "jobbot.sqlite3") as queue:
        runner = DiscoveryRunner(
            queue,
            [source],
            max_age_days=14,
            clock=lambda: now,
        )
        report = await runner.run()
        queued_apps = await queue.list_applications()

    assert isinstance(report, DiscoveryReport)
    assert report.sources == (
        SourceDiscoverySummary(
            source_name="Acme Greenhouse",
            source_type="greenhouse",
            discovered=3,
            enqueued=2,
            deduplicated=0,
            filtered_stale=1,
            error=None,
        ),
    )
    assert report.total_discovered == 3
    assert report.total_enqueued == 2
    assert report.total_filtered_stale == 1
    assert [app.listing.job_id for app in queued_apps] == ["recent-1", "boundary-2"]
    assert all(app.status == ApplicationStatus.PENDING_MATCHING for app in queued_apps)


async def test_discovery_runner_bounds_concurrency_and_isolates_source_errors(tmp_path: Path) -> None:
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    in_flight = 0
    max_seen_in_flight = 0

    class _ConcurrentFakeSource:
        def __init__(self, name: str, job_id: str) -> None:
            self._name = name
            self._job_id = job_id

        @property
        def source_name(self) -> str:
            return self._name

        @property
        def source_type(self) -> str:
            return "lever"

        async def fetch_listings(self) -> list[JobListing]:
            nonlocal in_flight, max_seen_in_flight
            in_flight += 1
            max_seen_in_flight = max(max_seen_in_flight, in_flight)
            try:
                await asyncio.sleep(0.02)
                return [
                    JobListing(
                        job_id=self._job_id,
                        title=f"Role {self._job_id}",
                        company=self._name,
                        apply_url=f"https://jobs.lever.co/{self._name}/{self._job_id}",
                        description="Healthy listing",
                        posted_at=now - timedelta(days=1),
                        source="lever",
                    )
                ]
            finally:
                in_flight -= 1

    def broken_http_handler(request: httpx.Request) -> httpx.Response:
        if "broken-board" in request.url.path:
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(200, text="<rss><not-closed>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken_http_handler)) as client:
        failing_gh = GreenhouseJobSource(
            GreenhouseSourceConfig(type="greenhouse", board_token="broken-board", name="Broken GH"),
            client,
        )
        failing_rss = RssJobSource(
            RssSourceConfig(
                type="rss",
                feed_url="https://jobs.example.com/bad.xml",
                name="Bad RSS",
            ),
            client,
        )
        sources: list[JobSource] = [
            _ConcurrentFakeSource("board-a", "job-a"),
            failing_gh,
            _ConcurrentFakeSource("board-b", "job-b"),
            failing_rss,
            _ConcurrentFakeSource("board-c", "job-c"),
        ]
        async with DurableJobQueue(tmp_path / "jobbot.sqlite3") as queue:
            runner = DiscoveryRunner(
                queue,
                sources,
                max_age_days=14,
                max_concurrency=2,
                clock=lambda: now,
            )
            report = await runner.run()
            queued_apps = await queue.list_applications()

    assert max_seen_in_flight == 2
    assert report.total_enqueued == 3
    assert report.total_errors == 2
    assert [s.source_name for s in report.sources] == [
        "board-a",
        "Broken GH",
        "board-b",
        "Bad RSS",
        "board-c",
    ]
    assert report.sources[1].error is not None
    assert "500" in report.sources[1].error
    assert report.sources[3].error is not None
    assert "RSS/Atom" in report.sources[3].error
    assert {app.listing.job_id for app in queued_apps} == {"job-a", "job-b", "job-c"}


def test_jobbot_discover_cli_persists_deduplicated_listings_and_prints_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(timezone.utc)
    fresh_iso = (now - timedelta(days=1)).isoformat()
    fresh_ms = int((now - timedelta(days=2)).timestamp() * 1000)
    stale_ms = int((now - timedelta(days=30)).timestamp() * 1000)
    fresh_rfc = (now - timedelta(days=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    config_payload = json.loads(
        (Path(__file__).resolve().parent.parent / "jobbot.config.example.json").read_text(
            encoding="utf-8"
        )
    )
    config_payload["max_age_days"] = 14
    config_payload["sources"] = [
        {"type": "greenhouse", "board_token": "acme-board", "name": "Acme GH"},
        {"type": "lever", "site": "northwind-site", "name": "Northwind Lever"},
        {"type": "ashby", "board_name": "broken-ashby", "name": "Broken Ashby"},
        {"type": "rss", "feed_url": "https://jobs.example.com/feed.xml", "name": "Example RSS"},
        {"type": "greenhouse", "board_token": "disabled-board", "name": "Disabled GH", "enabled": False},
    ]
    config_path = tmp_path / "jobbot.config.json"
    config_path.write_text(json.dumps(config_payload), encoding="utf-8")
    db_path = tmp_path / "discover.sqlite3"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 101,
                            "title": "Senior Python Engineer",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                            "updated_at": fresh_iso,
                            "location": {"name": "Remote"},
                            "content": "<p>Build pipelines.</p>",
                        },
                        {
                            "id": 102,
                            "title": "Data Platform Engineer",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/102",
                            "updated_at": fresh_iso,
                            "location": {"name": "Austin, TX"},
                            "content": "<p>Manage SQLite stores.</p>",
                        },
                    ]
                },
            )
        if request.url.host == "api.lever.co":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "lev-1",
                        "text": "Staff Systems Engineer",
                        "applyUrl": "https://jobs.lever.co/northwind/lev-1",
                        "createdAt": fresh_ms,
                        "categories": {"location": "NYC"},
                        "workplaceType": "hybrid",
                        "descriptionPlain": "Low-latency services.",
                    },
                    {
                        "id": "lev-old",
                        "text": "Expired Role",
                        "applyUrl": "https://jobs.lever.co/northwind/lev-old",
                        "createdAt": stale_ms,
                        "categories": {"location": "NYC"},
                        "descriptionPlain": "Too old.",
                    },
                ],
            )
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(503, text="Service Unavailable")
        if request.url.host == "jobs.example.com":
            rss_body = f"""<?xml version="1.0" encoding="UTF-8"?>
            <rss version="2.0">
              <channel>
                <title>Example RSS</title>
                <item>
                  <guid>rss-dup-101</guid>
                  <title>Senior Python Engineer</title>
                  <link>https://boards.greenhouse.io/acme/jobs/101?utm_source=rss</link>
                  <description>Cross-posted role.</description>
                  <pubDate>{fresh_rfc}</pubDate>
                </item>
              </channel>
            </rss>"""
            return httpx.Response(200, text=rss_body)
        raise AssertionError(f"Unexpected HTTP request: {request.url}")

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "jobbot.discovery.httpx.AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    result = CliRunner().invoke(
        app,
        ["--config", str(config_path), "--db-path", str(db_path), "discover"],
    )

    assert result.exit_code == 0, result.output
    assert "Acme GH" in result.output
    assert "Northwind Lever" in result.output
    assert "Broken Ashby" in result.output
    assert "Example RSS" in result.output
    assert "Disabled GH" not in result.output
    assert "discovered=2" in result.output
    assert "deduplicated=1" in result.output
    assert "errors=1" in result.output

    async def _read_apps():
        async with DurableJobQueue(db_path) as queue:
            return await queue.list_applications()

    apps = asyncio.run(_read_apps())

    assert len(apps) == 3
    assert all(app.status == ApplicationStatus.PENDING_MATCHING for app in apps)
    assert {(app.listing.source, app.listing.job_id) for app in apps} == {
        ("greenhouse", "101"),
        ("greenhouse", "102"),
        ("lever", "lev-1"),
    }


async def test_discovery_runner_enforces_per_source_limit_after_stale_filtering(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    fresh = now - timedelta(days=1)
    stale = now - timedelta(days=30)

    class _StubSource:
        def __init__(
            self,
            name: str,
            source_type: str,
            listings: list[JobListing],
            *,
            fail: bool = False,
        ) -> None:
            self.source_name = name
            self.source_type = source_type
            self._listings = listings
            self._fail = fail

        async def fetch_listings(self) -> list[JobListing]:
            if self._fail:
                raise RuntimeError("upstream timeout")
            return list(self._listings)

    gh_listings = [
        JobListing(
            job_id="gh-stale",
            title="Old Role",
            company="Acme",
            apply_url="https://boards.greenhouse.io/acme/jobs/0",
            description="Old",
            posted_at=stale,
            source="greenhouse",
        ),
        *[
            JobListing(
                job_id=f"gh-{idx}",
                title=f"Backend Engineer {idx}",
                company="Acme",
                apply_url=f"https://boards.greenhouse.io/acme/jobs/{idx}",
                description="Fresh",
                posted_at=fresh,
                source="greenhouse",
            )
            for idx in range(1, 5)
        ],
    ]
    lever_listings = [
        JobListing(
            job_id=f"lev-{idx}",
            title=f"Platform Engineer {idx}",
            company="Northwind",
            apply_url=f"https://jobs.lever.co/northwind/lev-{idx}",
            description="Fresh",
            posted_at=fresh,
            source="lever",
        )
        for idx in range(1, 4)
    ]

    db_path = tmp_path / "sandbox.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        runner = DiscoveryRunner(
            queue,
            [
                _StubSource("Acme GH", "greenhouse", gh_listings),
                _StubSource("Northwind Lever", "lever", lever_listings),
                _StubSource("Broken Ashby", "ashby", [], fail=True),
            ],
            max_age_days=14,
            per_source_limit=2,
            clock=lambda: now,
        )
        report = await runner.run()
        apps = await queue.list_applications()

    assert report.total_discovered == 8
    assert report.total_filtered_stale == 1
    assert report.total_enqueued == 4
    assert report.total_errors == 1
    assert [(app.listing.source, app.listing.job_id) for app in apps] == [
        ("greenhouse", "gh-1"),
        ("greenhouse", "gh-2"),
        ("lever", "lev-1"),
        ("lever", "lev-2"),
    ]

    with pytest.raises(ValueError, match="per_source_limit"):
        DiscoveryRunner(queue, [], per_source_limit=0)


async def test_jobspy_source_deduplicates_against_greenhouse_in_durable_job_queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    fresh_iso = (now - timedelta(days=1)).isoformat()

    def gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 101,
                        "title": "Senior Python Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                        "updated_at": fresh_iso,
                        "location": {"name": "Remote"},
                        "content": "<p>Direct ATS posting.</p>",
                    }
                ]
            },
        )

    def fake_scrape_jobs(**kwargs: object) -> list[dict[str, object]]:
        return [
            {
                "id": "ind-101",
                "site": "indeed",
                "title": "Senior Python Engineer",
                "company": "Acme",
                "job_url": "https://www.indeed.com/viewjob?jk=ind-101",
                "job_url_direct": "https://boards.greenhouse.io/acme/jobs/101?utm_source=indeed&gh_src=jobspy",
                "location": "Remote",
                "is_remote": True,
                "date_posted": now.date(),
                "description": "Cross-posted via Indeed.",
            },
            {
                "id": "ind-999",
                "site": "indeed",
                "title": "Staff Data Engineer",
                "company": "Northwind",
                "job_url": "https://www.indeed.com/viewjob?jk=ind-999",
                "location": "New York, NY",
                "is_remote": False,
                "date_posted": now.date(),
                "min_amount": 190000,
                "max_amount": 230000,
                "interval": "yearly",
                "currency": "USD",
                "description": "Data pipelines.",
            },
        ]

    monkeypatch.setitem(sys.modules, "jobspy", SimpleNamespace(scrape_jobs=fake_scrape_jobs))

    gh_cfg = GreenhouseSourceConfig(type="greenhouse", board_token="acme", name="Acme GH")
    jobspy_cfg = JobSpySourceConfig(type="jobspy", search_term="Python Engineer", name="JobSpy")

    db_path = tmp_path / "dedup.sqlite3"
    async with httpx.AsyncClient(transport=httpx.MockTransport(gh_handler)) as client:
        sources = build_sources((gh_cfg, jobspy_cfg), client)
        async with DurableJobQueue(db_path) as queue:
            runner = DiscoveryRunner(queue, sources, max_age_days=14, clock=lambda: now)
            report = await runner.run()
            apps = await queue.list_applications()

    assert report.total_discovered == 3
    assert report.total_enqueued == 2
    assert report.total_deduplicated == 1
    assert report.total_errors == 0
    assert [(app.listing.source, app.listing.job_id) for app in apps] == [
        ("greenhouse", "101"),
        ("jobspy", "indeed:ind-999"),
    ]
    assert apps[1].listing.salary_min == 190000
    assert apps[1].listing.salary_max == 230000


async def test_discovery_runner_emits_on_source_complete_for_sync_and_async_callbacks(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    fresh = now - timedelta(days=1)

    class _NamedSource:
        def __init__(self, name: str, source_type: str, listings: list[JobListing], *, fail: bool = False) -> None:
            self.source_name = name
            self.source_type = source_type
            self._listings = listings
            self._fail = fail

        async def fetch_listings(self) -> list[JobListing]:
            if self._fail:
                raise RuntimeError("503 upstream")
            return list(self._listings)

    sources = [
        _NamedSource(
            "Acme GH",
            "greenhouse",
            [
                JobListing(
                    job_id="gh-1",
                    title="Backend Engineer",
                    company="Acme",
                    apply_url="https://boards.greenhouse.io/acme/jobs/1",
                    description="Python",
                    posted_at=fresh,
                    source="greenhouse",
                )
            ],
        ),
        _NamedSource("Broken Lever", "lever", [], fail=True),
    ]

    sync_seen: list[SourceDiscoverySummary] = []
    async_seen: list[SourceDiscoverySummary] = []

    async def _async_callback(summary: SourceDiscoverySummary) -> None:
        await asyncio.sleep(0)
        async_seen.append(summary)

    async with DurableJobQueue(tmp_path / "sync_cb.sqlite3") as queue:
        runner_sync = DiscoveryRunner(
            queue,
            sources,
            max_age_days=14,
            clock=lambda: now,
            on_source_complete=sync_seen.append,
        )
        report_sync = await runner_sync.run()

    async with DurableJobQueue(tmp_path / "async_cb.sqlite3") as queue:
        runner_async = DiscoveryRunner(
            queue,
            sources,
            max_age_days=14,
            clock=lambda: now,
            on_source_complete=_async_callback,
        )
        report_async = await runner_async.run()

    assert tuple(sync_seen) == report_sync.sources
    assert tuple(async_seen) == report_async.sources
    assert [item.source_name for item in sync_seen] == ["Acme GH", "Broken Lever"]
    assert sync_seen[0].enqueued == 1
    assert sync_seen[1].error == "RuntimeError: 503 upstream"


async def test_sources_isolate_malformed_postings_and_preserve_comparison_prose() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "greenhouse" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {"id": 1, "title": "Broken GH"},  # missing absolute_url & dates
                        {
                            "id": 2,
                            "title": "Valid GH",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
                            "updated_at": "2026-12-10T12:00:00Z",
                            "content": "<p>Requires &lt; 5 years and &gt; 2 years Python.</p>",
                        },
                    ]
                },
            )
        if "lever" in url:
            return httpx.Response(
                200,
                json=[
                    {"id": "bad", "text": "No URL"},
                    {
                        "id": "good",
                        "text": "Valid Lever",
                        "applyUrl": "https://jobs.lever.co/acme/good",
                        "createdAt": 1765368000000,
                        "descriptionPlain": "< 5 years experience > 2 years",
                    },
                ],
            )
        if "ashby" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {"id": "bad", "title": "No URL"},
                        {
                            "id": "good",
                            "title": "Valid Ashby",
                            "applyUrl": "https://jobs.ashbyhq.com/acme/good",
                            "publishedAt": "2026-12-10T12:00:00Z",
                            "descriptionPlain": "Valid description",
                        },
                    ]
                },
            )
        if "feed.xml" in url:
            return httpx.Response(
                200,
                text="""<rss><channel>
                    <item><title>Missing pubDate</title><link>https://example.com/1</link></item>
                    <item>
                        <title>Valid RSS</title>
                        <link>https://example.com/2</link>
                        <pubDate>Thu, 10 Dec 2026 12:00:00 GMT</pubDate>
                        <description>&lt;p&gt;&lt; 5 years &gt; 2 years&lt;/p&gt;</description>
                    </item>
                </channel></rss>""",
            )
        if "bomb.xml" in url:
            return httpx.Response(
                200,
                text="""<?xml version="1.0"?>
                <!DOCTYPE lolz [
                    <!ENTITY lol "lol">
                    <!ENTITY lol2 "&lol;&lol;">
                ]>
                <rss><channel><title>&lol2;</title></channel></rss>""",
            )
        raise AssertionError(f"Unexpected URL: {url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        gh = await GreenhouseJobSource(
            GreenhouseSourceConfig(type="greenhouse", board_token="acme"), client
        ).fetch_listings()
        lv = await LeverJobSource(
            LeverSourceConfig(type="lever", site="acme"), client
        ).fetch_listings()
        ash = await AshbyJobSource(
            AshbySourceConfig(type="ashby", board_name="acme"), client
        ).fetch_listings()
        rss = await RssJobSource(
            RssSourceConfig(type="rss", feed_url="https://jobs.example.com/feed.xml", name="Feed"),
            client,
        ).fetch_listings()
        with pytest.raises(ValueError, match="RSS/Atom|entity"):
            await RssJobSource(
                RssSourceConfig(type="rss", feed_url="https://jobs.example.com/bomb.xml", name="Bomb"),
                client,
            ).fetch_listings()

    assert [j.job_id for j in gh] == ["2"]
    assert "< 5 years and > 2 years" in gh[0].description
    assert [j.job_id for j in lv] == ["good"]
    assert "< 5 years experience > 2 years" in lv[0].description
    assert [j.job_id for j in ash] == ["good"]
    assert [j.title for j in rss] == ["Valid RSS"]
    assert "< 5 years > 2 years" in rss[0].description


async def test_discovery_runner_per_source_limit_counts_only_newly_enqueued_listings(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    fresh = now - timedelta(days=1)

    def make_item(job_id: str) -> JobListing:
        return JobListing(
            job_id=job_id,
            title=f"Role {job_id}",
            company="Acme",
            apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
            description="Python",
            posted_at=fresh,
            source="greenhouse",
        )

    db_path = tmp_path / "limit.sqlite3"
    async with DurableJobQueue(db_path) as queue:
        # Pre-seed gh-1 and gh-2 so they deduplicate on run
        await queue.enqueue_listing(make_item("gh-1"))
        await queue.enqueue_listing(make_item("gh-2"))

        class _LocalStubSource:
            def __init__(self, name: str, source_type: str, listings: list[JobListing]) -> None:
                self.source_name = name
                self.source_type = source_type
                self._listings = listings

            async def fetch_listings(self) -> list[JobListing]:
                return list(self._listings)

        source = _LocalStubSource(
            "Acme GH",
            "greenhouse",
            [make_item("gh-1"), make_item("gh-2"), make_item("gh-3"), make_item("gh-4")],
        )
        runner = DiscoveryRunner(queue, [source], per_source_limit=1, clock=lambda: now)
        report = await runner.run()

    assert report.total_deduplicated == 2
    assert report.total_enqueued == 1


async def test_discover_from_config_follows_http_redirects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    fresh_rfc = (now - timedelta(days=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://jobs.example.com/old-feed.xml":
            return httpx.Response(301, headers={"Location": "https://jobs.example.com/new-feed.xml"})
        if str(request.url) == "https://jobs.example.com/new-feed.xml":
            return httpx.Response(
                200,
                text=f"""<rss><channel><item>
                    <title>Redirected Role</title>
                    <link>https://jobs.example.com/role/1</link>
                    <pubDate>{fresh_rfc}</pubDate>
                </item></channel></rss>""",
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    transport = httpx.MockTransport(redirect_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "jobbot.discovery.httpx.AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    from jobbot.config import load_config
    from jobbot.discovery import discover_from_config

    cfg = (
        load_config(Path("jobbot.config.example.json"))
        .with_overrides(db_path=tmp_path / "jobbot.sqlite3")
        .model_copy(
            update={
                "sources": (
                    RssSourceConfig(
                        type="rss",
                        feed_url="https://jobs.example.com/old-feed.xml",
                        name="Feed",
                    ),
                )
            }
        )
    )
    report = await discover_from_config(cfg, clock=lambda: now)
    assert report.total_errors == 0
    assert report.total_enqueued == 1







