"""Tests for Playwright Chromium browser lifecycle and setup checks."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Any

import pytest

from jobbot import (
    CHROMIUM_INSTALL_COMMAND,
    ChromiumNotInstalledError,
    HeadlessChromiumSession,
    check_chromium_available,
    open_headless_chromium,
    open_persistent_browser_context,
)
from jobbot.pdf import PlaywrightPageAdapter


class _FakeManagedPage:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def set_content(self, html: str, *, wait_until: str = "load") -> None:
        self._events.append(f"page.set_content:{wait_until}")

    async def emulate_media(self, *, media: str | None = None) -> None:
        self._events.append(f"page.emulate_media:{media}")

    async def evaluate(self, expression: str) -> float:
        return 500.0

    async def pdf(self, **kwargs: object) -> bytes:
        return b"%PDF-1.4\n<< /Type /Page >>\n%%EOF\n"

    async def close(self) -> None:
        self._events.append("page.close")


class _FakeBrowser:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.pages_created: int = 0

    async def new_page(self) -> _FakeManagedPage:
        self.pages_created += 1
        self._events.append(f"browser.new_page:{self.pages_created}")
        return _FakeManagedPage(self._events)

    async def close(self) -> None:
        self._events.append("browser.close")


class _FakePersistentBrowserContext:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.pages: list[_FakeManagedPage] = []

    async def new_page(self) -> _FakeManagedPage:
        page = _FakeManagedPage(self._events)
        self.pages.append(page)
        self._events.append("context.new_page")
        return page

    async def close(self) -> None:
        self._events.append("context.close")


class _FakeChromiumBrowserType:
    def __init__(
        self,
        executable_path: Path | str = "/usr/bin/chromium",
        *,
        events: list[str] | None = None,
        launch_error: Exception | None = None,
    ) -> None:
        self.executable_path = str(executable_path)
        self._events = events if events is not None else []
        self._launch_error = launch_error
        self.launch_calls: list[dict[str, object]] = []
        self.persistent_calls: list[tuple[str, dict[str, object]]] = []

    async def launch(self, **kwargs: object) -> _FakeBrowser:
        self.launch_calls.append(kwargs)
        self._events.append("chromium.launch")
        if self._launch_error is not None:
            raise self._launch_error
        return _FakeBrowser(self._events)

    async def launch_persistent_context(
        self,
        user_data_dir: str,
        **kwargs: object,
    ) -> _FakePersistentBrowserContext:
        self.persistent_calls.append((user_data_dir, kwargs))
        self._events.append("chromium.launch_persistent_context")
        if self._launch_error is not None:
            raise self._launch_error
        return _FakePersistentBrowserContext(self._events)


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromiumBrowserType) -> None:
        self.chromium = chromium


def _make_fake_playwright_factory(
    playwright_obj: _FakePlaywright,
    *,
    events: list[str] | None = None,
) -> Any:
    @asynccontextmanager
    async def _factory():
        if events is not None:
            events.append("playwright.enter")
        try:
            yield playwright_obj
        finally:
            if events is not None:
                events.append("playwright.exit")

    return _factory


async def test_check_chromium_available_returns_existing_executable_and_raises_when_missing(tmp_path):
    binary = tmp_path / "chromium"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    events: list[str] = []

    found = await check_chromium_available(
        playwright_factory=_make_fake_playwright_factory(
            _FakePlaywright(_FakeChromiumBrowserType(binary)),
            events=events,
        )
    )

    assert found == binary.resolve()
    assert events == ["playwright.enter", "playwright.exit"]

    missing = tmp_path / "missing-chromium"
    with pytest.raises(ChromiumNotInstalledError) as exc_info:
        await check_chromium_available(
            playwright_factory=_make_fake_playwright_factory(
                _FakePlaywright(_FakeChromiumBrowserType(missing))
            )
        )

    assert "playwright install chromium" in str(exc_info.value)

    @asynccontextmanager
    async def _import_error_cm():
        raise ModuleNotFoundError("No module named 'playwright'")
        yield  # pragma: no cover

    with pytest.raises(ChromiumNotInstalledError) as import_exc:
        await check_chromium_available(playwright_factory=_import_error_cm)

    assert "playwright install chromium" in str(import_exc.value)


async def test_open_headless_chromium_manages_pdf_page_adapter_and_teardown():
    events: list[str] = []
    chromium = _FakeChromiumBrowserType(events=events)
    factory = _make_fake_playwright_factory(_FakePlaywright(chromium), events=events)

    with pytest.raises(RuntimeError, match="render aborted"):
        async with open_headless_chromium(
            launch_args=("--no-sandbox",),
            playwright_factory=factory,
        ) as session:
            assert isinstance(session, HeadlessChromiumSession)
            async with session.pdf_page_session() as page_session:
                assert isinstance(page_session, PlaywrightPageAdapter)
                await page_session.set_content("<html></html>")
                raise RuntimeError("render aborted")

    assert chromium.launch_calls == [{"headless": True, "args": ["--no-sandbox"]}]
    assert events == [
        "playwright.enter",
        "chromium.launch",
        "browser.new_page:1",
        "page.set_content:load",
        "page.emulate_media:print",
        "page.close",
        "browser.close",
        "playwright.exit",
    ]

    launch_fail_events: list[str] = []
    broken_chromium = _FakeChromiumBrowserType(
        events=launch_fail_events,
        launch_error=RuntimeError("Executable doesn't exist at /tmp/chromium"),
    )
    with pytest.raises(ChromiumNotInstalledError) as missing_exc:
        async with open_headless_chromium(
            playwright_factory=_make_fake_playwright_factory(
                _FakePlaywright(broken_chromium),
                events=launch_fail_events,
            )
        ):
            pass  # pragma: no cover

    assert "playwright install chromium" in str(missing_exc.value)
    assert launch_fail_events == ["playwright.enter", "chromium.launch", "playwright.exit"]


async def test_pdf_page_session_initializes_printable_viewport_width():
    class _ViewportAwarePage(_FakeManagedPage):
        def __init__(self, events: list[str]) -> None:
            super().__init__(events)
            self.viewports: list[dict[str, int]] = []

        async def set_viewport_size(self, viewport_size: dict[str, int]) -> None:
            self.viewports.append(dict(viewport_size))
            self._events.append(
                f"page.set_viewport_size:{viewport_size['width']}x{viewport_size['height']}"
            )

    class _ViewportAwareBrowser(_FakeBrowser):
        async def new_page(self) -> _ViewportAwarePage:
            self.pages_created += 1
            self._events.append(f"browser.new_page:{self.pages_created}")
            return _ViewportAwarePage(self._events)

    events: list[str] = []
    browser = _ViewportAwareBrowser(events)
    session = HeadlessChromiumSession(browser)

    async with session.pdf_page_session() as page_adapter:
        assert isinstance(page_adapter, PlaywrightPageAdapter)

    assert "page.set_viewport_size:720x960" in events


async def test_open_persistent_browser_context_headed_default_and_clean_teardown(tmp_path):
    assert CHROMIUM_INSTALL_COMMAND == ("playwright", "install", "chromium")
    profile_dir = tmp_path / "browser" / "submission-profile"
    assert not profile_dir.exists()

    events: list[str] = []
    chromium = _FakeChromiumBrowserType(events=events)
    factory = _make_fake_playwright_factory(_FakePlaywright(chromium), events=events)

    with pytest.raises(RuntimeError, match="captcha interrupted"):
        async with open_persistent_browser_context(
            profile_dir,
            slow_mo_ms=50.0,
            launch_args=("--disable-blink-features=AutomationControlled",),
            playwright_factory=factory,
        ) as context:
            assert profile_dir.is_dir()
            await context.new_page()
            raise RuntimeError("captcha interrupted")

    assert chromium.persistent_calls == [
        (
            str(profile_dir.resolve()),
            {
                "headless": False,
                "slow_mo": 50.0,
                "args": ["--disable-blink-features=AutomationControlled"],
            },
        )
    ]
    assert events == [
        "playwright.enter",
        "chromium.launch_persistent_context",
        "context.new_page",
        "context.close",
        "playwright.exit",
    ]

    # Explicit headless=True override and missing binary error translation
    headless_chromium = _FakeChromiumBrowserType(
        launch_error=RuntimeError("Browser executable doesn't exist")
    )
    fail_events: list[str] = []
    headless_chromium._events = fail_events
    with pytest.raises(ChromiumNotInstalledError) as exc_info:
        async with open_persistent_browser_context(
            profile_dir,
            headless=True,
            playwright_factory=_make_fake_playwright_factory(
                _FakePlaywright(headless_chromium),
                events=fail_events,
            ),
        ):
            pass  # pragma: no cover

    assert headless_chromium.persistent_calls == [(str(profile_dir.resolve()), {"headless": True})]
    assert "playwright install chromium" in str(exc_info.value)
    assert fail_events == [
        "playwright.enter",
        "chromium.launch_persistent_context",
        "playwright.exit",
    ]


def test_install_chromium_script_exists_is_executable_and_runs_playwright_install():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "install-chromium.sh"
    assert script_path.is_file()
    assert os.access(script_path, os.X_OK)
    content = script_path.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env bash")
    assert "playwright install chromium" in content



