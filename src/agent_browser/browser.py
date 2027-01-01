"""Explicit Patchright/Camoufox backends with one lease per persistent profile."""

from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import sys
from typing import AsyncIterator
from urllib.parse import urlsplit

from patchright.async_api import BrowserContext, Error, async_playwright

from .config import BrowserError, BrowserPaths, browser_executable


def browser_errors() -> tuple[type[Exception], ...]:
    """Include the optional provider only after its backend has loaded it."""
    provider = sys.modules.get("playwright.async_api")
    optional = getattr(provider, "Error", None)
    return (Error, optional) if optional is not None else (Error,)

def validate_url(value: str) -> str:
    if value == "about:blank":
        return value
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in ("http", "https")
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not any(char.isspace() or ord(char) < 32 for char in value)
            and "\\" not in value
        )
        parsed.port  # Reject malformed or out-of-range ports before launching.
    except ValueError:
        valid = False
    if not valid:
        raise BrowserError(
            "Use an http:// or https:// URL without embedded credentials, "
            "or about:blank."
        )
    return value


@asynccontextmanager
async def _firefox_session(
    profile: Path, executable: Path | None, headless: bool
) -> AsyncIterator[BrowserContext]:
    # Newer packages named camoufox can redirect to a different provider.
    try:
        installed = version("camoufox")
    except PackageNotFoundError:
        raise BrowserError(
            'Firefox requires the optional backend. Install it with '
            '`python -m pip install "agent-browser-local[firefox]"`, then run '
            '`python -m camoufox fetch` explicitly.'
        ) from None
    if installed != "0.4.11":
        raise BrowserError(
            'This Firefox backend requires camoufox==0.4.11, not a rebranded shim. '
            'Run `python -m pip install "agent-browser-local[firefox]"`.'
        )
    try:
        from camoufox.addons import DefaultAddons
        from camoufox.async_api import AsyncNewBrowser
        from camoufox.exceptions import UnsupportedVersion
        from camoufox.pkgman import LAUNCH_FILE, OS_NAME, camoufox_path
        from playwright.async_api import Error as FirefoxError
        from playwright.async_api import async_playwright as firefox_playwright
    except ImportError:
        raise BrowserError(
            'The Firefox backend dependencies are incomplete. Run '
            '`python -m pip install "agent-browser-local[firefox]"`.'
        ) from None

    # Camoufox normally fetches missing binaries during launch. Check locally and
    # pass an explicit path instead; never invoke its auto-downloading launch_path.
    try:
        root = camoufox_path(download_if_missing=False)
    except (OSError, UnsupportedVersion):
        raise BrowserError(
            "A compatible Camoufox installation is missing. Run "
            "`python -m camoufox fetch` explicitly, then retry Firefox. "
            "An executable override still requires Camoufox's installed version data."
        ) from None
    if executable is None:
        base = root / "Camoufox.app/Contents/Resources" if OS_NAME == "mac" else root
        executable = (base / LAUNCH_FILE[OS_NAME]).resolve()
    if not executable.is_file():
        raise BrowserError(
            "The Camoufox executable is missing. Run `python -m camoufox fetch` "
            "explicitly, or use --executable with a compatible Camoufox binary, "
            "not stock Firefox."
        )

    async with firefox_playwright() as driver:
        try:
            context = await AsyncNewBrowser(
                driver,
                persistent_context=True,
                user_data_dir=str(profile),
                executable_path=str(executable),
                headless=headless,
                no_viewport=True,
                accept_downloads=True,
                # The provider otherwise downloads its default addon on first use.
                exclude_addons=list(DefaultAddons),
            )
        except (FirefoxError, OSError, UnsupportedVersion):
            raise BrowserError(
                "Could not start Camoufox. Run `python -m camoufox fetch` "
                "explicitly to install a compatible binary; --executable must "
                "point to Camoufox, not stock Firefox. On Linux, ensure the "
                "Firefox system libraries and a display for headed mode are available. "
                "Do not use your personal browser profile."
            ) from None
        try:
            if context.browser is None:
                raise BrowserError(
                    "This Playwright version does not expose Firefox's persistent "
                    "browser, which Secret Box requires. Reinstall the Firefox extra "
                    "with `python -m pip install --upgrade "
                    '\"agent-browser-local[firefox]\"`.'
                )
            yield context
        finally:
            await context.close()


@asynccontextmanager
async def browser_session(
    paths: BrowserPaths,
    *,
    executable: Path | None = None,
    headless: bool = False,
) -> AsyncIterator[BrowserContext]:
    resolved = browser_executable(paths.browser, executable)
    with paths.lease():
        if paths.browser == "firefox":
            async with _firefox_session(paths.profile, resolved, headless) as context:
                yield context
            return
        async with async_playwright() as driver:
            options = {}
            if resolved is not None:
                options["executable_path"] = str(resolved)
            elif paths.browser == "chrome":
                options["channel"] = "chrome"
            try:
                context = await driver.chromium.launch_persistent_context(
                    user_data_dir=str(paths.profile),
                    headless=headless,
                    no_viewport=True,
                    accept_downloads=True,
                    **options,
                )
            except Error:
                if paths.browser == "chromium" and resolved is None:
                    message = (
                        "Bundled Chromium could not start. Install it explicitly with "
                        "`python -m patchright install chromium`. On Linux, also "
                        "install the browser's required system libraries."
                    )
                else:
                    message = (
                        "Could not start the selected browser. Check that it is installed "
                        "and that --executable points to a compatible Chromium-family binary. "
                        "Do not use your personal browser profile."
                    )
                raise BrowserError(message) from None
            try:
                yield context
            finally:
                await context.close()
