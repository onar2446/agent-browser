"""Per-user agent profiles; never reuse the personal browser profile."""

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
from typing import Iterator, Literal

from filelock import FileLock, Timeout
from platformdirs import user_data_path

BrowserName = Literal["chrome", "brave", "chromium", "firefox"]


class BrowserError(Exception):
    """An actionable browser error that is safe to print."""


def _validate_browser(browser: str) -> None:
    if browser not in ("chrome", "brave", "chromium", "firefox"):
        raise BrowserError("Choose chrome, brave, chromium, or firefox.")


@dataclass(frozen=True)
class BrowserPaths:
    home: Path
    browser: BrowserName

    def __post_init__(self) -> None:
        _validate_browser(self.browser)

    @classmethod
    def load(cls, browser: BrowserName) -> "BrowserPaths":
        override = os.environ.get("AGENT_BROWSER_HOME")
        home = Path(override).expanduser() if override else user_data_path(
            "AgentBrowser", appauthor=False, roaming=False
        )
        return cls(home.resolve(), browser)

    @property
    def profile(self) -> Path:
        return self.home / "profiles" / self.browser

    @contextmanager
    def lease(self) -> Iterator[None]:
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = FileLock(self.home / f"{self.browser}.lock", timeout=0, mode=0o600)
        try:
            lock.acquire()
        except Timeout:
            raise BrowserError(
                f"The {self.browser} agent profile is already in use. "
                "Close its current agent-browser session before opening another."
            ) from None
        try:
            yield
        finally:
            lock.release()


def browser_executable(browser: BrowserName, override: Path | None = None) -> Path | None:
    """Resolve installed Brave or an override; providers resolve their own defaults."""
    _validate_browser(browser)
    if override is not None:
        path = override.expanduser().resolve()
        if not path.is_file():
            raise BrowserError("The supplied browser executable does not exist.")
        return path
    if browser != "brave":
        return None
    if sys.platform == "win32":
        candidates = [
            Path(root) / "BraveSoftware/Brave-Browser/Application/brave.exe"
            for key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)")
            if (root := os.environ.get(key))
        ]
        candidates.extend([
            Path.home() / "AppData/Local/BraveSoftware/Brave-Browser/Application/brave.exe",
            Path.home() / ".local/bin/brave.exe",
        ])
    elif sys.platform == "darwin":
        candidates = [
            Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            Path.home() / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    else:
        names = ("brave-browser", "brave-browser-stable", "brave")
        candidates = [Path(path) for name in names if (path := shutil.which(name))]
        candidates.extend(Path.home() / ".local/bin" / name for name in names)
        candidates.extend([
            Path("/usr/bin/brave-browser"),
            Path("/usr/bin/brave"),
            Path("/opt/brave.com/brave/brave"),
            Path.home() / ".local/share/brave/brave",
            Path.home() / ".local/share/brave.com/brave/brave",
        ])
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise BrowserError("Brave was not found. Supply its path using --executable.")
