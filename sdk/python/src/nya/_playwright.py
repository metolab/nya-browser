from __future__ import annotations

import importlib
import logging
from typing import TYPE_CHECKING, Any, Optional

from ._errors import CdpClientLimitError, NyaError

if TYPE_CHECKING:
    from ._models import CdpEndpoint
    from ._session import AsyncSession, Session

log = logging.getLogger("nya.playwright")

_DRIVERS = ("patchright", "playwright")


def load_driver(driver: str, is_async: bool) -> Any:
    """Return ``sync_playwright``/``async_playwright`` from Patchright or Playwright."""
    names = _DRIVERS if driver == "auto" else (driver,)
    api = "async_api" if is_async else "sync_api"
    for name in names:
        try:
            module = importlib.import_module(f"{name}.{api}")
        except ImportError:
            continue
        return module.async_playwright if is_async else module.sync_playwright
    raise NyaError(
        f"{' or '.join(names)} is not installed. Install one with: "
        'pip install "nya-browser[patchright]" or pip install "nya-browser[playwright]"'
    )


def _persistent_context(browser: Any) -> Any:
    if not browser.contexts:
        raise NyaError("Browser has no default context")
    return browser.contexts[0]


def _translate_connect_error(err: Exception, endpoint: "CdpEndpoint") -> Exception:
    msg = str(err)
    if "429" in msg or "CDP_CLIENT_LIMIT" in msg or "Too many CDP clients" in msg:
        return CdpClientLimitError(
            f"CDP connection rejected (client limit reached) for session {endpoint.session_id}: {msg}",
            status=429,
            code="CDP_CLIENT_LIMIT",
        )
    return err


def _connect_browser(playwright: Any, endpoint: "CdpEndpoint", timeout: float) -> Any:
    return playwright.chromium.connect_over_cdp(
        endpoint.ws_url,
        headers=endpoint.headers,
        timeout=timeout * 1000,
    )


def connect_context(
    session: "Session",
    playwright: Any,
    timeout: float,
    *,
    url: Optional[str] = None,
) -> Any:
    endpoint = session.ensure_running(url=url, timeout=timeout)
    try:
        browser = _connect_browser(playwright, endpoint, timeout)
    except Exception as err:
        translated = _translate_connect_error(err, endpoint)
        if translated is not err:
            raise translated from err
        raise
    return _persistent_context(browser)


async def connect_context_async(
    session: "AsyncSession",
    playwright: Any,
    timeout: float,
    *,
    url: Optional[str] = None,
) -> Any:
    endpoint = await session.ensure_running(url=url, timeout=timeout)
    try:
        browser = await _connect_browser(playwright, endpoint, timeout)
    except Exception as err:
        translated = _translate_connect_error(err, endpoint)
        if translated is not err:
            raise translated from err
        raise
    return _persistent_context(browser)


class BrowserSession:
    """Synchronous ``with session.browser() as context`` manager."""

    def __init__(
        self,
        session: "Session",
        *,
        driver: str,
        timeout: float,
        url: Optional[str] = None,
    ) -> None:
        self._session = session
        self._driver = driver
        self._timeout = timeout
        self._url = url
        self._manager: Any = None
        self._playwright: Any = None
        self.endpoint: Optional[CdpEndpoint] = None
        self.browser: Optional[Any] = None

    def _safe_stop_playwright(self) -> None:
        if self._playwright is None:
            return
        try:
            self._playwright.stop()
        except Exception as err:  # noqa: BLE001
            log.debug("ignoring playwright.stop() error during cleanup: %s", err)

    def __enter__(self) -> Any:
        endpoint = self._session.ensure_running(url=self._url, timeout=self._timeout)
        self.endpoint = endpoint
        self._manager = load_driver(self._driver, False)()
        self._playwright = self._manager.start()
        try:
            self.browser = _connect_browser(self._playwright, endpoint, self._timeout)
            return _persistent_context(self.browser)
        except Exception as err:
            self._safe_stop_playwright()
            translated = _translate_connect_error(err, endpoint)
            if translated is not err:
                raise translated from err
            raise
        except BaseException:
            self._safe_stop_playwright()
            raise

    def __exit__(self, *exc: Any) -> None:
        has_exc = bool(exc and exc[0] is not None)
        try:
            if self.browser is not None:
                try:
                    self.browser.close()
                except Exception as err:  # noqa: BLE001
                    log.debug("ignoring browser.close() error during cleanup: %s", err)
        finally:
            if self._playwright is not None:
                if has_exc:
                    self._safe_stop_playwright()
                else:
                    self._playwright.stop()


class AsyncBrowserSession:
    """Asynchronous ``async with session.browser() as context`` manager."""

    def __init__(
        self,
        session: "AsyncSession",
        *,
        driver: str,
        timeout: float,
        url: Optional[str] = None,
    ) -> None:
        self._session = session
        self._driver = driver
        self._timeout = timeout
        self._url = url
        self._manager: Any = None
        self._playwright: Any = None
        self.endpoint: Optional[CdpEndpoint] = None
        self.browser: Optional[Any] = None

    async def _safe_stop_playwright(self) -> None:
        if self._playwright is None:
            return
        try:
            await self._playwright.stop()
        except Exception as err:  # noqa: BLE001
            log.debug("ignoring playwright.stop() error during cleanup: %s", err)

    async def __aenter__(self) -> Any:
        endpoint = await self._session.ensure_running(url=self._url, timeout=self._timeout)
        self.endpoint = endpoint
        self._manager = load_driver(self._driver, True)()
        self._playwright = await self._manager.start()
        try:
            self.browser = await _connect_browser(self._playwright, endpoint, self._timeout)
            return _persistent_context(self.browser)
        except Exception as err:
            await self._safe_stop_playwright()
            translated = _translate_connect_error(err, endpoint)
            if translated is not err:
                raise translated from err
            raise
        except BaseException:
            await self._safe_stop_playwright()
            raise

    async def __aexit__(self, *exc: Any) -> None:
        has_exc = bool(exc and exc[0] is not None)
        try:
            if self.browser is not None:
                try:
                    await self.browser.close()
                except Exception as err:  # noqa: BLE001
                    log.debug("ignoring browser.close() error during cleanup: %s", err)
        finally:
            if self._playwright is not None:
                if has_exc:
                    await self._safe_stop_playwright()
                else:
                    await self._playwright.stop()
