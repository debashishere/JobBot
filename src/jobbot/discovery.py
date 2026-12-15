"""ATS and RSS Job Source adapters, DiscoveryRunner, and reporting."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import html
import importlib
import inspect
import logging
import math
import re
from typing import Any, Protocol, runtime_checkable
import xml.etree.ElementTree as ET
import xml.parsers.expat

import httpx

from jobbot.config import (
    AshbySourceConfig,
    GreenhouseSourceConfig,
    JobBotConfig,
    JobSpySourceConfig,
    LeverSourceConfig,
    RssSourceConfig,
    SourceConfig,
)
from jobbot.models import JobListing
from jobbot.queue import DurableJobQueue


logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(
    r"<(?:/?[a-zA-Z][a-zA-Z0-9:-]*(?:\s[^>]*)?/?|!--[\s\S]*?--|![a-zA-Z][^>]*)>"
)
_WHITESPACE_RE = re.compile(r"\s+")
_REMOTE_WORD_RE = re.compile(r"\bremote\b", re.IGNORECASE)
_HYBRID_WORD_RE = re.compile(r"\bhybrid\b", re.IGNORECASE)
_ONSITE_WORD_RE = re.compile(r"\b(on[-\s]?site|in[-\s]?office)\b", re.IGNORECASE)


@runtime_checkable
class JobSource(Protocol):
    """Shared protocol for pluggable JobBot job discovery sources."""

    @property
    def source_name(self) -> str:
        """Human-readable name identifying this configured source."""

    @property
    def source_type(self) -> str:
        """Canonical source identifier (e.g. 'greenhouse', 'lever', 'ashby', 'rss')."""

    async def fetch_listings(self) -> Sequence[JobListing]:
        """Poll the external board or feed and return normalized JobListing records."""


def _clean_text(raw: str | None) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    # Greenhouse returns escaped HTML (e.g. &lt;p&gt;); unescaping twice is harmless for plain text
    # and ensures encoded markup is stripped cleanly.
    if "<" in unescaped:
        unescaped = _HTML_TAG_RE.sub(" ", unescaped)
    return _WHITESPACE_RE.sub(" ", unescaped).strip()


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return True
    # pandas NA / NaT sentinel objects compare unequal to themselves or have NA/NaT type names.
    if value != value:
        return True
    return type(value).__name__ in {"NAType", "NaTType"}


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    elif isinstance(value, (int, float)):
        # Lever and similar APIs expose epoch milliseconds.
        seconds = value / 1000.0 if value > 10_000_000_000 else float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    elif isinstance(value, str):
        text = value.strip()
        iso_text = f"{text[:-1]}+00:00" if text.endswith("Z") else text
        try:
            parsed = datetime.fromisoformat(iso_text)
        except ValueError:
            parsed = parsedate_to_datetime(text)
    else:
        raise ValueError(f"Unsupported datetime value: {value!r}")

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_work_mode(
    explicit: str | None = None,
    *,
    is_remote: bool | None = None,
    location: str | None = None,
) -> str | None:
    if explicit:
        lowered = explicit.strip().lower()
        if "remote" in lowered:
            return "remote"
        if "hybrid" in lowered:
            return "hybrid"
        if "onsite" in lowered or "on-site" in lowered or "on_site" in lowered or "in-office" in lowered:
            return "onsite"
    if is_remote is True:
        return "remote"
    if location:
        if _REMOTE_WORD_RE.search(location):
            return "remote"
        if _HYBRID_WORD_RE.search(location):
            return "hybrid"
        if _ONSITE_WORD_RE.search(location):
            return "onsite"
    return None


def _optional_str(value: Any) -> str | None:
    if _is_missing(value) or not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _optional_int(value: Any) -> int | None:
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    return None


def _normalize_currency(value: Any) -> str | None:
    raw = _optional_str(value)
    return raw.upper() if raw is not None else None


class GreenhouseJobSource:
    """Job Source adapter for Greenhouse public job board JSON API."""

    def __init__(
        self,
        config: GreenhouseSourceConfig,
        client: httpx.AsyncClient,
        *,
        timeout: float = 15.0,
    ) -> None:
        self._config = config
        self._client = client
        self._timeout = timeout

    @property
    def source_name(self) -> str:
        return self._config.name or f"greenhouse:{self._config.board_token}"

    @property
    def source_type(self) -> str:
        return "greenhouse"

    async def fetch_listings(self) -> list[JobListing]:
        _, _, listings = await self.fetch_with_status()
        return listings

    async def fetch_with_status(self) -> tuple[int, str, list[JobListing]]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{self._config.board_token}/jobs"
        response = await self._client.get(url, params={"content": "true"}, timeout=self._timeout)
        response.raise_for_status()
        payload = response.json()
        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ValueError("Greenhouse payload missing 'jobs' list")

        default_company = self._config.name or self._config.board_token
        listings: list[JobListing] = []
        for item in raw_jobs:
            if not isinstance(item, dict):
                logger.warning("Skipping non-object Greenhouse entry from %s", self.source_name)
                continue
            try:
                location_obj = item.get("location")
                location = (
                    _optional_str(location_obj.get("name"))
                    if isinstance(location_obj, dict)
                    else _optional_str(location_obj)
                )
                posted_raw = item.get("updated_at") or item.get("first_published")
                company = _optional_str(item.get("company_name")) or default_company
                title = _optional_str(item.get("title"))
                apply_url = _optional_str(item.get("absolute_url"))
                if not title or not apply_url or item.get("id") is None:
                    raise ValueError("missing id, title, or absolute_url")
                listings.append(
                    JobListing(
                        job_id=str(item["id"]),
                        title=title,
                        company=company,
                        apply_url=apply_url,
                        description=_clean_text(item.get("content")),
                        posted_at=_parse_datetime(posted_raw),
                        source=self.source_type,
                        location=location,
                        work_mode=_normalize_work_mode(location=location),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed Greenhouse entry from %s: %s", self.source_name, exc)
        return response.status_code, str(response.request.url), listings


class LeverJobSource:
    """Job Source adapter for Lever public postings JSON API."""

    def __init__(
        self,
        config: LeverSourceConfig,
        client: httpx.AsyncClient,
        *,
        timeout: float = 15.0,
    ) -> None:
        self._config = config
        self._client = client
        self._timeout = timeout

    @property
    def source_name(self) -> str:
        return self._config.name or f"lever:{self._config.site}"

    @property
    def source_type(self) -> str:
        return "lever"

    async def fetch_listings(self) -> list[JobListing]:
        _, _, listings = await self.fetch_with_status()
        return listings

    async def fetch_with_status(self) -> tuple[int, str, list[JobListing]]:
        url = f"https://api.lever.co/v0/postings/{self._config.site}"
        response = await self._client.get(url, params={"mode": "json"}, timeout=self._timeout)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("Lever payload must be a JSON list")

        company = self._config.name or self._config.site
        listings: list[JobListing] = []
        for item in payload:
            if not isinstance(item, dict):
                logger.warning("Skipping non-object Lever entry from %s", self.source_name)
                continue
            try:
                categories = item.get("categories")
                location = (
                    _optional_str(categories.get("location"))
                    if isinstance(categories, dict)
                    else None
                )
                salary_range = item.get("salaryRange")
                salary_min = (
                    _optional_int(salary_range.get("min"))
                    if isinstance(salary_range, dict)
                    else None
                )
                salary_max = (
                    _optional_int(salary_range.get("max"))
                    if isinstance(salary_range, dict)
                    else None
                )
                currency = (
                    _normalize_currency(salary_range.get("currency"))
                    if isinstance(salary_range, dict)
                    else None
                )
                apply_url = _optional_str(item.get("applyUrl")) or _optional_str(item.get("hostedUrl"))
                title = _optional_str(item.get("text"))
                if not apply_url or not title or item.get("id") is None:
                    raise ValueError("missing id, text, or applyUrl/hostedUrl")
                description = _clean_text(item.get("descriptionPlain") or item.get("description"))
                listings.append(
                    JobListing(
                        job_id=str(item["id"]),
                        title=title,
                        company=company,
                        apply_url=apply_url,
                        description=description,
                        posted_at=_parse_datetime(item["createdAt"]),
                        source=self.source_type,
                        location=location,
                        work_mode=_normalize_work_mode(
                            _optional_str(item.get("workplaceType")),
                            location=location,
                        ),
                        salary_min=salary_min,
                        salary_max=salary_max,
                        currency=currency,
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed Lever entry from %s: %s", self.source_name, exc)
        return response.status_code, str(response.request.url), listings


def _extract_ashby_salary(compensation: Any) -> tuple[int | None, int | None, str | None]:
    if not isinstance(compensation, dict):
        return None, None, None
    components = compensation.get("summaryComponents")
    if not isinstance(components, list):
        return None, None, None
    for comp in components:
        if not isinstance(comp, dict):
            continue
        comp_type = _optional_str(comp.get("compensationType"))
        if comp_type and comp_type.lower() != "salary":
            continue
        salary_min = _optional_int(comp.get("minValue"))
        salary_max = _optional_int(comp.get("maxValue"))
        currency = _normalize_currency(comp.get("currencyCode"))
        if salary_min is not None or salary_max is not None:
            return salary_min, salary_max, currency
    return None, None, None


class AshbyJobSource:
    """Job Source adapter for Ashby public job board JSON API."""

    def __init__(
        self,
        config: AshbySourceConfig,
        client: httpx.AsyncClient,
        *,
        timeout: float = 15.0,
    ) -> None:
        self._config = config
        self._client = client
        self._timeout = timeout

    @property
    def source_name(self) -> str:
        return self._config.name or f"ashby:{self._config.board_name}"

    @property
    def source_type(self) -> str:
        return "ashby"

    async def fetch_listings(self) -> list[JobListing]:
        _, _, listings = await self.fetch_with_status()
        return listings

    async def fetch_with_status(self) -> tuple[int, str, list[JobListing]]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{self._config.board_name}"
        response = await self._client.get(
            url,
            params={"includeCompensation": "true"},
            timeout=self._timeout,
        )
        response.raise_for_status()
        payload = response.json()
        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ValueError("Ashby payload missing 'jobs' list")

        company = self._config.name or self._config.board_name
        listings: list[JobListing] = []
        for item in raw_jobs:
            if not isinstance(item, dict):
                logger.warning("Skipping non-object Ashby entry from %s", self.source_name)
                continue
            try:
                location = _optional_str(item.get("location"))
                apply_url = _optional_str(item.get("applyUrl")) or _optional_str(item.get("jobUrl"))
                title = _optional_str(item.get("title"))
                if not apply_url or not title or item.get("id") is None:
                    raise ValueError("missing id, title, or applyUrl/jobUrl")
                is_remote = item.get("isRemote") if isinstance(item.get("isRemote"), bool) else None
                work_mode = _normalize_work_mode(
                    _optional_str(item.get("workplaceType")),
                    is_remote=is_remote,
                    location=location,
                )
                salary_min, salary_max, currency = _extract_ashby_salary(item.get("compensation"))
                description = _clean_text(item.get("descriptionPlain") or item.get("descriptionHtml"))
                listings.append(
                    JobListing(
                        job_id=str(item["id"]),
                        title=title,
                        company=company,
                        apply_url=apply_url,
                        description=description,
                        posted_at=_parse_datetime(item["publishedAt"]),
                        source=self.source_type,
                        location=location,
                        work_mode=work_mode,
                        salary_min=salary_min,
                        salary_max=salary_max,
                        currency=currency,
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed Ashby entry from %s: %s", self.source_name, exc)
        return response.status_code, str(response.request.url), listings


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element: ET.Element, *names: str) -> str | None:
    wanted = {name.lower() for name in names}
    for child in element:
        if _local_tag(child.tag) in wanted and child.text:
            stripped = child.text.strip()
            if stripped:
                return stripped
    return None


def _extract_atom_link(entry: ET.Element) -> str | None:
    fallback: str | None = None
    for child in entry:
        if _local_tag(child.tag) != "link":
            continue
        href = _optional_str(child.attrib.get("href")) or _optional_str(child.text)
        if not href:
            continue
        rel = _optional_str(child.attrib.get("rel"))
        if rel is None or rel.lower() == "alternate":
            return href
        if fallback is None:
            fallback = href
    return fallback


def _safe_parse_xml(xml_text: str) -> ET.Element:
    expat_parser = xml.parsers.expat.ParserCreate()

    def _reject_entity(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("Unsafe XML entity declaration is not allowed")

    expat_parser.EntityDeclHandler = _reject_entity
    expat_parser.UnparsedEntityDeclHandler = _reject_entity
    expat_parser.ExternalEntityRefHandler = lambda *_a, **_kw: 0
    try:
        expat_parser.Parse(xml_text.encode("utf-8"), True)
    except xml.parsers.expat.ExpatError as exc:
        raise ET.ParseError(str(exc)) from exc
    return ET.fromstring(xml_text)


class RssJobSource:
    """Job Source adapter for RSS 2.0 and Atom job feeds."""

    def __init__(
        self,
        config: RssSourceConfig,
        client: httpx.AsyncClient,
        *,
        timeout: float = 15.0,
    ) -> None:
        self._config = config
        self._client = client
        self._timeout = timeout

    @property
    def source_name(self) -> str:
        return self._config.name

    @property
    def source_type(self) -> str:
        return "rss"

    async def fetch_listings(self) -> list[JobListing]:
        _, _, listings = await self.fetch_with_status()
        return listings

    async def fetch_with_status(self) -> tuple[int, str, list[JobListing]]:
        response = await self._client.get(self._config.feed_url, timeout=self._timeout)
        response.raise_for_status()
        try:
            root = _safe_parse_xml(response.text)
        except (ET.ParseError, ValueError) as exc:
            raise ValueError(f"Malformed or unsafe RSS/Atom XML from {self.source_name}: {exc}") from exc

        root_tag = _local_tag(root.tag)
        if root_tag == "feed":
            entries = [child for child in root if _local_tag(child.tag) == "entry"]
        else:
            entries = [elem for elem in root.iter() if _local_tag(elem.tag) == "item"]

        listings: list[JobListing] = []
        for entry in entries:
            try:
                title = _child_text(entry, "title")
                apply_url = (
                    _extract_atom_link(entry)
                    if root_tag == "feed"
                    else (_child_text(entry, "link") or _extract_atom_link(entry))
                )
                posted_raw = _child_text(entry, "pubdate", "published", "updated", "date")
                if not title or not apply_url or not posted_raw:
                    raise ValueError("RSS/Atom entry missing required title, link, or date")

                job_id = _child_text(entry, "guid", "id") or apply_url
                company = _child_text(entry, "company", "creator", "author") or self._config.name
                location = _child_text(entry, "location")
                description = _clean_text(
                    _child_text(entry, "description", "content", "summary") or ""
                )
                listings.append(
                    JobListing(
                        job_id=job_id,
                        title=title,
                        company=company,
                        apply_url=apply_url,
                        description=description,
                        posted_at=_parse_datetime(posted_raw),
                        source=self.source_type,
                        location=location,
                        work_mode=_normalize_work_mode(location=location),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed RSS/Atom entry from %s: %s", self.source_name, exc)
        return response.status_code, str(response.request.url), listings


_SOURCE_ADAPTERS: dict[type[SourceConfig], type[JobSource]] = {
    GreenhouseSourceConfig: GreenhouseJobSource,
    LeverSourceConfig: LeverJobSource,
    AshbySourceConfig: AshbyJobSource,
    RssSourceConfig: RssJobSource,
}

_JOBSPY_INSTALL_HINT = (
    "python-jobspy is not installed. Install the optional extra with "
    "`pip install -e '.[jobspy]'` (or `pip install python-jobspy`)."
)


class JobSpyNotInstalledError(RuntimeError):
    """Raised when a jobspy source is enabled without the optional python-jobspy package."""


def _load_jobspy_scrape_fn() -> Callable[..., Any]:
    try:
        module = importlib.import_module("jobspy")
    except ImportError as exc:
        raise JobSpyNotInstalledError(f"{_JOBSPY_INSTALL_HINT} ({exc})") from exc
    scrape_fn = getattr(module, "scrape_jobs", None)
    if not callable(scrape_fn):
        raise JobSpyNotInstalledError(
            f"{_JOBSPY_INSTALL_HINT} (jobspy.scrape_jobs callable not found)"
        )
    return scrape_fn


_SALARY_INTERVAL_MULTIPLIERS: dict[str, int] = {
    "yearly": 1,
    "annual": 1,
    "annually": 1,
    "monthly": 12,
    "weekly": 52,
    "daily": 260,
    "hourly": 2080,
}


def _annualize_salary_amount(value: Any, interval: str | None) -> int | None:
    amount = _optional_int(value)
    if amount is None:
        return None
    multiplier = _SALARY_INTERVAL_MULTIPLIERS.get(interval.lower(), 1) if interval else 1
    return amount * multiplier


def _coerce_jobspy_records(raw_results: Any) -> list[Mapping[str, Any]]:
    if raw_results is None:
        return []
    to_dict = getattr(raw_results, "to_dict", None)
    if callable(to_dict):
        records = to_dict(orient="records")
    elif isinstance(raw_results, Sequence) and not isinstance(raw_results, (str, bytes)):
        records = list(raw_results)
    else:
        raise ValueError(f"Unsupported jobspy scrape_jobs result type: {type(raw_results).__name__}")
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("jobspy record must be a mapping")
    return list(records)


class JobSpySource:
    """Optional Job Source adapter backed by python-jobspy's scrape_jobs."""

    def __init__(
        self,
        config: JobSpySourceConfig,
        *,
        scrape_fn: Callable[..., Any] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._scrape_fn = scrape_fn
        self._clock = clock or _utc_now

    @property
    def source_name(self) -> str:
        return self._config.name or f"jobspy:{','.join(self._config.sites)}"

    @property
    def source_type(self) -> str:
        return "jobspy"

    def _build_scrape_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "site_name": list(self._config.sites),
            "search_term": self._config.search_term,
            "results_wanted": self._config.results_wanted,
            "country_indeed": self._config.country_indeed,
            "is_remote": self._config.is_remote,
            "linkedin_fetch_description": self._config.linkedin_fetch_description,
        }
        if self._config.location is not None:
            kwargs["location"] = self._config.location
        if self._config.hours_old is not None:
            kwargs["hours_old"] = self._config.hours_old
        if self._config.job_type is not None:
            kwargs["job_type"] = self._config.job_type
        return kwargs

    def _normalize_record(self, row: Mapping[str, Any]) -> JobListing:
        title = _optional_str(row.get("title"))
        apply_url = _optional_str(row.get("job_url_direct")) or _optional_str(row.get("job_url"))
        if not title or not apply_url:
            raise ValueError("jobspy record missing required title or job_url/job_url_direct")

        site = _optional_str(row.get("site"))
        raw_id_value = row.get("id")
        raw_id = None if _is_missing(raw_id_value) else str(raw_id_value).strip() or None
        base_id = raw_id or apply_url
        job_id = f"{site.lower()}:{base_id}" if site else base_id

        company = _optional_str(row.get("company")) or "Unknown"
        description = _clean_text(_optional_str(row.get("description")))

        raw_posted = row.get("date_posted")
        posted_at = (
            _normalize_utc(self._clock())
            if _is_missing(raw_posted)
            else _parse_datetime(raw_posted)
        )

        location = _optional_str(row.get("location"))
        if location is None:
            city = _optional_str(row.get("city"))
            state = _optional_str(row.get("state"))
            parts = [part for part in (city, state) if part]
            location = ", ".join(parts) if parts else None

        raw_is_remote = row.get("is_remote")
        is_remote = raw_is_remote if isinstance(raw_is_remote, bool) else None
        work_mode = _normalize_work_mode(
            _optional_str(row.get("work_mode")),
            is_remote=is_remote,
            location=location,
        )

        interval = _optional_str(row.get("interval"))
        salary_min = _annualize_salary_amount(row.get("min_amount"), interval)
        salary_max = _annualize_salary_amount(row.get("max_amount"), interval)
        currency = _normalize_currency(row.get("currency"))

        return JobListing(
            job_id=job_id,
            title=title,
            company=company,
            apply_url=apply_url,
            description=description,
            posted_at=posted_at,
            source=self.source_type,
            location=location,
            work_mode=work_mode,
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
        )

    async def fetch_listings(self) -> list[JobListing]:
        scrape_fn = self._scrape_fn if self._scrape_fn is not None else _load_jobspy_scrape_fn()
        raw_results = await asyncio.to_thread(scrape_fn, **self._build_scrape_kwargs())
        records = _coerce_jobspy_records(raw_results)
        listings: list[JobListing] = []
        for row in records:
            try:
                listings.append(self._normalize_record(row))
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed jobspy entry from %s: %s", self.source_name, exc)
        return listings


@dataclass(frozen=True, slots=True)
class SourceProbeResult:
    """Read-only HTTP GET probe result for one configured Job Source."""

    source_name: str
    source_type: str
    url: str
    status_code: int
    posting_count: int


async def probe_source(
    config: SourceConfig,
    client: httpx.AsyncClient,
    *,
    timeout: float = 15.0,
) -> SourceProbeResult:
    """Perform a read-only probe against one JobSource without touching the queue."""
    if isinstance(config, JobSpySourceConfig):
        adapter = JobSpySource(config)
        listings = await adapter.fetch_listings()
        return SourceProbeResult(
            source_name=adapter.source_name,
            source_type=adapter.source_type,
            url=f"jobspy://{','.join(config.sites)}",
            status_code=200,
            posting_count=len(listings),
        )
    adapter_cls = _SOURCE_ADAPTERS.get(type(config))
    if adapter_cls is None:
        raise ValueError(f"Unsupported source config type: {type(config).__name__}")
    adapter = adapter_cls(config, client, timeout=timeout)  # type: ignore[call-arg]
    status_code, url, listings = await adapter.fetch_with_status()  # type: ignore[attr-defined]
    return SourceProbeResult(
        source_name=adapter.source_name,
        source_type=adapter.source_type,
        url=url,
        status_code=status_code,
        posting_count=len(listings),
    )


def build_sources(
    configs: Sequence[SourceConfig],
    client: httpx.AsyncClient,
    *,
    timeout: float = 15.0,
) -> list[JobSource]:
    """Instantiate enabled JobSource adapters from validated SourceConfig entries."""
    sources: list[JobSource] = []
    for cfg in configs:
        if not cfg.enabled:
            continue
        if isinstance(cfg, JobSpySourceConfig):
            sources.append(JobSpySource(cfg))
            continue
        adapter_cls = _SOURCE_ADAPTERS.get(type(cfg))
        if adapter_cls is None:
            raise ValueError(f"Unsupported source config type: {type(cfg).__name__}")
        sources.append(adapter_cls(cfg, client, timeout=timeout))  # type: ignore[call-arg]
    return sources


@dataclass(frozen=True, slots=True)
class SourceDiscoverySummary:
    """Per-source discovery counts and optional failure reason."""

    source_name: str
    source_type: str
    discovered: int = 0
    enqueued: int = 0
    deduplicated: int = 0
    filtered_stale: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    """Aggregate report returned by DiscoveryRunner across all configured sources."""

    sources: tuple[SourceDiscoverySummary, ...]

    @property
    def total_discovered(self) -> int:
        return sum(item.discovered for item in self.sources)

    @property
    def total_enqueued(self) -> int:
        return sum(item.enqueued for item in self.sources)

    @property
    def total_deduplicated(self) -> int:
        return sum(item.deduplicated for item in self.sources)

    @property
    def total_filtered_stale(self) -> int:
        return sum(item.filtered_stale for item in self.sources)

    @property
    def total_errors(self) -> int:
        return sum(1 for item in self.sources if item.error is not None)


SourceCompleteCallback = Callable[[SourceDiscoverySummary], Any]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class DiscoveryRunner:
    """Async orchestrator that polls JobSources, filters stale listings, and enqueues new roles."""

    def __init__(
        self,
        queue: DurableJobQueue,
        sources: Sequence[JobSource],
        *,
        max_age_days: int = 14,
        max_concurrency: int = 5,
        per_source_limit: int | None = None,
        clock: Callable[[], datetime] | None = None,
        on_source_complete: SourceCompleteCallback | None = None,
    ) -> None:
        if max_age_days <= 0:
            raise ValueError("max_age_days must be greater than 0")
        if max_concurrency <= 0:
            raise ValueError("max_concurrency must be greater than 0")
        if per_source_limit is not None and per_source_limit <= 0:
            raise ValueError("per_source_limit must be greater than 0")
        self._queue = queue
        self._sources = tuple(sources)
        self._max_age_days = max_age_days
        self._max_concurrency = max_concurrency
        self._per_source_limit = per_source_limit
        self._clock = clock or _utc_now
        self._on_source_complete = on_source_complete

    async def _emit_source_complete(self, summary: SourceDiscoverySummary) -> None:
        if self._on_source_complete is None:
            return
        result = self._on_source_complete(summary)
        if inspect.isawaitable(result):
            await result

    async def _poll_source(
        self,
        source: JobSource,
        semaphore: asyncio.Semaphore,
    ) -> tuple[Sequence[JobListing], str | None]:
        async with semaphore:
            try:
                listings = await source.fetch_listings()
            except JobSpyNotInstalledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Discovery source %s (%s) failed: %s",
                    source.source_name,
                    source.source_type,
                    exc,
                    extra={
                        "source": source.source_name,
                        "stage": "discovery",
                    },
                )
                return (), f"{type(exc).__name__}: {exc}"
            return listings, None

    async def run(self) -> DiscoveryReport:
        """Poll all configured sources concurrently and persist non-stale listings."""
        cutoff = _normalize_utc(self._clock()) - timedelta(days=self._max_age_days)
        semaphore = asyncio.Semaphore(self._max_concurrency)
        results = await asyncio.gather(
            *(self._poll_source(source, semaphore) for source in self._sources)
        )

        summaries: list[SourceDiscoverySummary] = []
        for source, (listings, error) in zip(self._sources, results, strict=True):
            if error is not None:
                summary = SourceDiscoverySummary(
                    source_name=source.source_name,
                    source_type=source.source_type,
                    error=error,
                )
                summaries.append(summary)
                await self._emit_source_complete(summary)
                continue

            discovered = len(listings)
            enqueued = 0
            deduplicated = 0
            filtered_stale = 0
            for listing in listings:
                if _normalize_utc(listing.posted_at) < cutoff:
                    filtered_stale += 1
                    continue
                if self._per_source_limit is not None and enqueued >= self._per_source_limit:
                    continue
                result = await self._queue.enqueue_listing(listing)
                if result.created:
                    enqueued += 1
                else:
                    deduplicated += 1
            summary = SourceDiscoverySummary(
                source_name=source.source_name,
                source_type=source.source_type,
                discovered=discovered,
                enqueued=enqueued,
                deduplicated=deduplicated,
                filtered_stale=filtered_stale,
            )
            summaries.append(summary)
            await self._emit_source_complete(summary)
        return DiscoveryReport(sources=tuple(summaries))


async def discover_from_config(
    config: JobBotConfig,
    *,
    client: httpx.AsyncClient | None = None,
    max_concurrency: int = 5,
    per_source_limit: int | None = None,
    clock: Callable[[], datetime] | None = None,
    on_source_complete: SourceCompleteCallback | None = None,
) -> DiscoveryReport:
    """Open DurableJobQueue and poll enabled sources from a JobBotConfig."""

    async def _run_with_client(active_client: httpx.AsyncClient) -> DiscoveryReport:
        sources = build_sources(config.sources, active_client)
        async with DurableJobQueue(config.db_path) as queue:
            runner = DiscoveryRunner(
                queue,
                sources,
                max_age_days=config.max_age_days,
                max_concurrency=max_concurrency,
                per_source_limit=per_source_limit,
                clock=clock,
                on_source_complete=on_source_complete,
            )
            return await runner.run()

    if client is not None:
        return await _run_with_client(client)

    async with httpx.AsyncClient(follow_redirects=True) as owned_client:
        return await _run_with_client(owned_client)


def format_discovery_report(report: DiscoveryReport) -> str:
    """Format a human-readable per-source discovery summary."""
    if not report.sources:
        return "No enabled job sources configured."

    lines = [
        (
            f"- {item.source_name} ({item.source_type}): "
            f"discovered={item.discovered}, "
            f"enqueued={item.enqueued}, "
            f"deduplicated={item.deduplicated}, "
            f"filtered_stale={item.filtered_stale}, "
            f"errors={1 if item.error else 0}"
            + (f" [{item.error}]" if item.error else "")
        )
        for item in report.sources
    ]
    lines.append(
        (
            f"Total: discovered={report.total_discovered}, "
            f"enqueued={report.total_enqueued}, "
            f"deduplicated={report.total_deduplicated}, "
            f"filtered_stale={report.total_filtered_stale}, "
            f"errors={report.total_errors}"
        )
    )
    return "\n".join(lines)





