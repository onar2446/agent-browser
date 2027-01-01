"""Backend unit tests: local configuration and injected startup failures only."""

import asyncio
from contextlib import asynccontextmanager
from enum import Enum
from importlib.metadata import PackageNotFoundError
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_browser import browser, config
from agent_browser.config import BrowserError, BrowserPaths, browser_executable


@pytest.mark.parametrize("name", ["chrome", "brave", "chromium", "firefox"])
def test_profiles_are_separate_and_leases_exclude_same_browser(tmp_path, name):
    paths = BrowserPaths(tmp_path, name)
    assert paths.profile == tmp_path / "profiles" / name
    other = BrowserPaths(tmp_path, "chrome" if name != "chrome" else "firefox")
    with paths.lease():
        with pytest.raises(BrowserError, match="already in use"):
            with BrowserPaths(tmp_path, name).lease():
                pytest.fail("A second process must not acquire the profile lease")
        with other.lease():
            assert other.profile != paths.profile
    with paths.lease():
        pass


@pytest.mark.parametrize("name", ["safari", "../brave", "", "Firefox"])
def test_invalid_browser_is_rejected_before_profile_creation(tmp_path, name):
    with pytest.raises(BrowserError, match="Choose chrome"):
        BrowserPaths(tmp_path / "data", name)
    with pytest.raises(BrowserError, match="Choose chrome"):
        browser_executable(name)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("name", ["chrome", "chromium", "firefox"])
def test_provider_defaults_do_not_discover_brave(monkeypatch, name):
    monkeypatch.setattr(config.shutil, "which", Mock(side_effect=AssertionError("No PATH search")))
    assert browser_executable(name) is None


@pytest.mark.parametrize("name", ["chrome", "brave", "chromium", "firefox"])
def test_executable_override_must_be_a_file(tmp_path, name):
    with pytest.raises(BrowserError, match="does not exist"):
        browser_executable(name, tmp_path / "missing")
    with pytest.raises(BrowserError, match="does not exist"):
        browser_executable(name, tmp_path)
    executable = tmp_path / "custom-browser"
    executable.touch()
    assert browser_executable(name, executable) == executable.resolve()


@pytest.mark.parametrize(
    ("platform", "location"),
    [
        ("win32", "local/BraveSoftware/Brave-Browser/Application/brave.exe"),
        ("win32", "programs/BraveSoftware/Brave-Browser/Application/brave.exe"),
        ("win32", "programs64/BraveSoftware/Brave-Browser/Application/brave.exe"),
        ("win32", "programs32/BraveSoftware/Brave-Browser/Application/brave.exe"),
        ("win32", ".local/bin/brave.exe"),
        ("darwin", "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
        ("linux", ".local/bin/brave-browser"),
        ("linux", ".local/share/brave/brave"),
        ("linux", ".local/share/brave.com/brave/brave"),
    ],
)
def test_brave_installed_locations(monkeypatch, tmp_path, platform, location):
    expected = tmp_path / location
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(Path, "is_file", lambda path: path == expected)
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    for key, directory in [
        ("LOCALAPPDATA", "local"),
        ("PROGRAMFILES", "programs"),
        ("PROGRAMW6432", "programs64"),
        ("PROGRAMFILES(X86)", "programs32"),
    ]:
        monkeypatch.setenv(key, str(tmp_path / directory))
    assert browser_executable("brave") == expected.resolve()


@pytest.mark.parametrize("command", ["brave-browser", "brave-browser-stable", "brave"])
def test_brave_linux_path_search(monkeypatch, tmp_path, command):
    expected = tmp_path / command
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(config.shutil, "which", lambda name: str(expected) if name == command else None)
    monkeypatch.setattr(Path, "is_file", lambda path: path == expected)
    assert browser_executable("brave") == expected.resolve()


def test_missing_brave_has_no_browser_fallback(monkeypatch):
    monkeypatch.setattr(Path, "is_file", lambda path: False)
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    with pytest.raises(BrowserError, match="Brave was not found.*--executable"):
        browser_executable("brave")


@pytest.mark.parametrize("name", ["chrome", "brave", "chromium"])
@pytest.mark.parametrize("custom_executable", [False, True])
def test_chromium_startup_options_and_errors(monkeypatch, tmp_path, name, custom_executable):
    executable = tmp_path / "browser"
    executable.touch()
    # Brave discovery is tested separately; do not depend on the host installation.
    supplied = executable if custom_executable or name == "brave" else None
    launch = AsyncMock(side_effect=browser.Error("Injected startup failure"))

    @asynccontextmanager
    async def driver():
        yield SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))

    monkeypatch.setattr(browser, "async_playwright", driver)
    paths = BrowserPaths(tmp_path / "data", name)

    async def exercise():
        async with browser.browser_session(paths, executable=supplied):
            pytest.fail("The injected startup failure must not yield a context")

    message = "patchright install chromium" if name == "chromium" and supplied is None else "compatible Chromium-family"
    with pytest.raises(BrowserError, match=message):
        asyncio.run(exercise())
    options = launch.call_args.kwargs
    assert options["user_data_dir"] == str(paths.profile)
    assert options["headless"] is False
    assert options["accept_downloads"] is True
    assert options["no_viewport"] is True
    if supplied is not None:
        assert options["executable_path"] == str(executable.resolve())
        assert "channel" not in options
    elif name == "chrome":
        assert options["channel"] == "chrome"
    else:
        assert "channel" not in options
        assert "executable_path" not in options
    with paths.lease():
        pass


def test_firefox_missing_optional_package_is_actionable(monkeypatch, tmp_path):
    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(browser, "version", missing)
    paths = BrowserPaths(tmp_path, "firefox")

    async def exercise():
        async with browser.browser_session(paths):
            pytest.fail("A missing provider must never yield a context")

    with pytest.raises(BrowserError, match=r"agent-browser-local\[firefox\].*camoufox fetch"):
        asyncio.run(exercise())
    with paths.lease():
        pass


def test_firefox_rebranded_shim_is_not_silently_used(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "version", lambda name: "0.5.11")

    async def exercise():
        async with browser.browser_session(BrowserPaths(tmp_path, "firefox")):
            pytest.fail("An incompatible provider must never yield a context")

    with pytest.raises(BrowserError, match="camoufox==0.4.11"):
        asyncio.run(exercise())


@pytest.fixture
def firefox_api(monkeypatch, tmp_path):
    """Inject a provider API for option/error tests, never a real Firefox session."""
    class FirefoxError(Exception):
        pass

    class UnsupportedVersion(Exception):
        pass

    class DefaultAddons(Enum):
        UBO = "test-default-addon"

    root = tmp_path / "camoufox-cache"
    root.mkdir()
    binary = root / "camoufox-test"
    binary.touch()
    local_path = Mock(return_value=root)
    launch = AsyncMock(side_effect=FirefoxError("Injected startup failure"))
    driver_object = object()

    @asynccontextmanager
    async def driver():
        yield driver_object

    modules = {
        "camoufox.addons": {"DefaultAddons": DefaultAddons},
        "camoufox.async_api": {"AsyncNewBrowser": launch},
        "camoufox.exceptions": {"UnsupportedVersion": UnsupportedVersion},
        "camoufox.pkgman": {
            "camoufox_path": local_path,
            "LAUNCH_FILE": {"win": binary.name, "mac": "../MacOS/camoufox"},
            "OS_NAME": "win",
        },
        "playwright.async_api": {"Error": FirefoxError, "async_playwright": driver},
    }
    for package in ("camoufox", "playwright"):
        module = ModuleType(package)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, package, module)
    for name, attributes in modules.items():
        module = ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(browser, "version", lambda name: "0.4.11")
    return SimpleNamespace(
        root=root, binary=binary, local_path=local_path, launch=launch,
        driver=driver_object, addons=DefaultAddons,
        unsupported_version=UnsupportedVersion,
    )


@pytest.mark.parametrize("headless", [False, True])
def test_firefox_persistent_options_and_startup_failure(tmp_path, firefox_api, headless):
    paths = BrowserPaths(tmp_path / "data", "firefox")

    async def exercise():
        async with browser.browser_session(paths, headless=headless):
            pytest.fail("The injected startup failure must not yield a context")

    with pytest.raises(BrowserError, match="Could not start Camoufox.*not stock Firefox"):
        asyncio.run(exercise())
    firefox_api.local_path.assert_called_once_with(download_if_missing=False)
    firefox_api.launch.assert_awaited_once_with(
        firefox_api.driver,
        persistent_context=True,
        user_data_dir=str(paths.profile),
        executable_path=str(firefox_api.binary.resolve()),
        headless=headless,
        no_viewport=True,
        accept_downloads=True,
        exclude_addons=list(firefox_api.addons),
    )
    with paths.lease():
        pass


@pytest.mark.parametrize("outdated", [False, True])
def test_firefox_missing_or_outdated_binary_never_launches(tmp_path, firefox_api, outdated):
    error = firefox_api.unsupported_version("old") if outdated else FileNotFoundError("missing")
    firefox_api.local_path.side_effect = error

    async def exercise():
        async with browser.browser_session(BrowserPaths(tmp_path / "data", "firefox")):
            pytest.fail("An unavailable binary must never yield a context")

    with pytest.raises(BrowserError, match="camoufox fetch"):
        asyncio.run(exercise())
    firefox_api.local_path.assert_called_once_with(download_if_missing=False)
    firefox_api.launch.assert_not_awaited()


def test_firefox_missing_executable_never_launches(tmp_path, firefox_api):
    firefox_api.binary.unlink()

    async def exercise():
        async with browser.browser_session(BrowserPaths(tmp_path / "data", "firefox")):
            pytest.fail("An unavailable executable must never yield a context")

    with pytest.raises(BrowserError, match="Camoufox executable is missing"):
        asyncio.run(exercise())
    firefox_api.launch.assert_not_awaited()


def test_firefox_browser_link_required_for_secret_box(tmp_path, firefox_api):
    context = SimpleNamespace(browser=None, close=AsyncMock())
    firefox_api.launch.side_effect = None
    firefox_api.launch.return_value = context

    async def exercise():
        async with browser.browser_session(BrowserPaths(tmp_path / "data", "firefox")):
            pytest.fail("A context incompatible with Secret Box must not be yielded")

    with pytest.raises(BrowserError, match="Secret Box requires"):
        asyncio.run(exercise())
    context.close.assert_awaited_once()


def test_firefox_session_failure_closes_context_without_masking_caller(tmp_path, firefox_api):
    context = SimpleNamespace(browser=object(), close=AsyncMock())
    firefox_api.launch.side_effect = None
    firefox_api.launch.return_value = context
    paths = BrowserPaths(tmp_path / "data", "firefox")

    async def exercise():
        async with browser.browser_session(paths):
            raise ValueError("Caller error")

    with pytest.raises(ValueError, match="Caller error"):
        asyncio.run(exercise())
    context.close.assert_awaited_once()
    with paths.lease():
        pass
