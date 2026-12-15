"""Shared async Playwright Chromium helpers for PDF rendering and submission."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
import logging
from pathlib import Path
import sys
from typing import Any, Protocol

from jobbot.pdf import (
    _DEFAULT_MARGIN_INCHES,
    PageSize,
    PlaywrightPageAdapter,
    PlaywrightPageLike,
    printable_viewport_size,
)


CHROMIUM_INSTALL_COMMAND: tuple[str, ...] = ("playwright", "install", "chromium")
_INSTALL_HINT = (
    "Playwright Chromium is not available. "
    "Install dependencies (`pip install -e .`) and run `playwright install chromium` "
    "(or `./scripts/install-chromium.sh`)."
)
logger = logging.getLogger(__name__)


async def _safe_close_async(resource: Any, label: str, *, active_exc: BaseException | None) -> None:
    try:
        await resource.close()
    except Exception:
        logger.warning("Failed to close %s during teardown", label, exc_info=True)
        if active_exc is None:
            raise


async def _safe_exit_playwright(
    cm: AbstractAsyncContextManager[PlaywrightLike],
    *,
    active_exc: BaseException | None,
) -> None:
    try:
        if active_exc is not None:
            await cm.__aexit__(type(active_exc), active_exc, active_exc.__traceback__)
        else:
            await cm.__aexit__(None, None, None)
    except Exception:
        logger.warning("Failed to exit Playwright context during teardown", exc_info=True)
        if active_exc is None:
            raise


class ChromiumNotInstalledError(RuntimeError):
    """Raised when Playwright or the Chromium executable binary is missing."""


class PlaywrightManagedPageLike(PlaywrightPageLike, Protocol):
    """Playwright async Page protocol extended with close() lifecycle."""

    async def close(self) -> None: ...


class PlaywrightBrowserLike(Protocol):
    """Minimal subset of Playwright's async Browser interface."""

    async def new_page(self) -> PlaywrightManagedPageLike: ...

    async def close(self) -> None: ...


class PlaywrightBrowserContextLike(Protocol):
    """Minimal subset of Playwright's persistent async BrowserContext interface."""

    @property
    def pages(self) -> Sequence[Any]: ...

    async def new_page(self) -> Any: ...

    async def close(self) -> None: ...


class PlaywrightChromiumTypeLike(Protocol):
    """Minimal subset of Playwright's async Chromium BrowserType interface."""

    @property
    def executable_path(self) -> str: ...

    async def launch(self, **kwargs: Any) -> PlaywrightBrowserLike: ...

    async def launch_persistent_context(
        self,
        user_data_dir: str,
        **kwargs: Any,
    ) -> PlaywrightBrowserContextLike: ...


class PlaywrightLike(Protocol):
    """Minimal subset of Playwright's root async Playwright object."""

    @property
    def chromium(self) -> Any: ...


AsyncPlaywrightFactory = Callable[[], AbstractAsyncContextManager[PlaywrightLike]]


def _default_playwright_factory() -> AbstractAsyncContextManager[PlaywrightLike]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ChromiumNotInstalledError(f"{_INSTALL_HINT} ({exc})") from exc
    return async_playwright()


async def _enter_playwright(
    playwright_factory: AsyncPlaywrightFactory | None,
) -> tuple[AbstractAsyncContextManager[PlaywrightLike], PlaywrightLike]:
    factory = _default_playwright_factory if playwright_factory is None else playwright_factory
    try:
        cm = factory()
        playwright = await cm.__aenter__()
    except ChromiumNotInstalledError:
        raise
    except ImportError as exc:
        raise ChromiumNotInstalledError(f"{_INSTALL_HINT} ({exc})") from exc
    return cm, playwright


def _is_missing_browser_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return (
        "executable doesn't exist" in message
        or "playwright install" in message
        or "browser executable" in message
    )


async def check_chromium_available(
    *,
    playwright_factory: AsyncPlaywrightFactory | None = None,
) -> Path:
    """Verify Playwright's Chromium binary exists on disk and return its path."""
    cm, playwright = await _enter_playwright(playwright_factory)
    try:
        raw_path = playwright.chromium.executable_path
        if not raw_path:
            raise ChromiumNotInstalledError(_INSTALL_HINT)
        executable = Path(raw_path).expanduser().resolve()
        if not executable.is_file():
            raise ChromiumNotInstalledError(
                f"{_INSTALL_HINT} Missing executable at: {executable}"
            )
        return executable
    except ChromiumNotInstalledError:
        raise
    except Exception as exc:
        if _is_missing_browser_error(exc):
            raise ChromiumNotInstalledError(f"{_INSTALL_HINT} ({exc})") from exc
        raise
    finally:
        await _safe_exit_playwright(cm, active_exc=sys.exc_info()[1])


class HeadlessChromiumSession:
    """Shared headless Chromium browser session for creating isolated PDF page adapters."""

    def __init__(self, browser: PlaywrightBrowserLike) -> None:
        self._browser = browser

    @property
    def browser(self) -> PlaywrightBrowserLike:
        """Return the underlying headless Playwright browser instance."""
        return self._browser

    @asynccontextmanager
    async def pdf_page_session(self) -> AsyncIterator[PlaywrightPageAdapter]:
        """Open an isolated Playwright page wrapped in PlaywrightPageAdapter and close on exit."""
        page = await self._browser.new_page()
        try:
            set_viewport = getattr(page, "set_viewport_size", None)
            if callable(set_viewport):
                await set_viewport(printable_viewport_size(PageSize.LETTER, _DEFAULT_MARGIN_INCHES))
            yield PlaywrightPageAdapter(page)
        finally:
            await _safe_close_async(page, "Playwright PDF page", active_exc=sys.exc_info()[1])


def _translate_launch_error(exc: Exception) -> Exception:
    if isinstance(exc, ChromiumNotInstalledError):
        return exc
    if _is_missing_browser_error(exc):
        return ChromiumNotInstalledError(f"{_INSTALL_HINT} ({exc})")
    return exc


@asynccontextmanager
async def open_headless_chromium(
    *,
    launch_args: Sequence[str] = (),
    playwright_factory: AsyncPlaywrightFactory | None = None,
) -> AsyncIterator[HeadlessChromiumSession]:
    """Launch headless Chromium for PDF rendering and close browser + driver cleanly."""
    cm, playwright = await _enter_playwright(playwright_factory)
    browser: PlaywrightBrowserLike | None = None
    try:
        launch_kwargs: dict[str, Any] = {"headless": True}
        if launch_args:
            launch_kwargs["args"] = list(launch_args)
        try:
            browser = await playwright.chromium.launch(**launch_kwargs)
        except Exception as exc:
            raise _translate_launch_error(exc) from exc

        yield HeadlessChromiumSession(browser)
    finally:
        active_exc = sys.exc_info()[1]
        try:
            if browser is not None:
                await _safe_close_async(
                    browser, "headless Chromium browser", active_exc=active_exc
                )
        finally:
            await _safe_exit_playwright(cm, active_exc=active_exc or sys.exc_info()[1])


@asynccontextmanager
async def open_persistent_browser_context(
    user_data_dir: Path | str,
    *,
    headless: bool = False,
    slow_mo_ms: float | None = None,
    launch_args: Sequence[str] = (),
    playwright_factory: AsyncPlaywrightFactory | None = None,
) -> AsyncIterator[PlaywrightBrowserContextLike]:
    """Launch a persistent Chromium context for Stage.SUBMISSION and close cleanly."""
    resolved_profile_dir = Path(user_data_dir).expanduser().resolve()
    resolved_profile_dir.mkdir(parents=True, exist_ok=True)

    cm, playwright = await _enter_playwright(playwright_factory)
    context: PlaywrightBrowserContextLike | None = None
    try:
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if slow_mo_ms is not None:
            launch_kwargs["slow_mo"] = slow_mo_ms
        if launch_args:
            launch_kwargs["args"] = list(launch_args)
        try:
            context = await playwright.chromium.launch_persistent_context(
                str(resolved_profile_dir),
                **launch_kwargs,
            )
        except Exception as exc:
            raise _translate_launch_error(exc) from exc

        yield context
    finally:
        active_exc = sys.exc_info()[1]
        try:
            if context is not None:
                await _safe_close_async(
                    context, "persistent Chromium context", active_exc=active_exc
                )
        finally:
            await _safe_exit_playwright(cm, active_exc=active_exc or sys.exc_info()[1])
