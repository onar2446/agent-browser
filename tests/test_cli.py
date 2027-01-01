"""Input, isolation and profile ownership cases visible through the CLI."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from agent_browser.browser import validate_url
from agent_browser.cli import main
from agent_browser.config import BrowserError, BrowserPaths


@pytest.mark.parametrize("value", [
    "javascript:alert(1)", "file:///private.txt", "data:text/html,hello",
    "https://name:password@example.com", "https://example.com:99999",
    "https://", "https://example.com/has space", "https://example.com\\other",
])
def test_rejects_unsafe_navigation_before_starting_browser(value):
    with pytest.raises(BrowserError, match="without embedded credentials"):
        validate_url(value)


@pytest.mark.parametrize("value", [
    "about:blank", "https://example.com/login", "http://127.0.0.1:8000/",
])
def test_accepts_browser_navigation(value):
    assert validate_url(value) == value


def test_paths_are_stable_and_do_not_create_or_reuse_personal_profile(tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    assert main(["paths", "--browser", "brave"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert main(["paths", "--browser", "brave"]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert Path(first["profile"]) == home / "profiles" / "brave"
    assert not home.exists()
    assert BrowserPaths.load("chrome").profile != BrowserPaths.load("brave").profile


def test_status_does_not_start_browser_or_create_runtime(tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    assert main(["status", "--browser", "brave"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["running"] is False
    assert result["state"] == "stopped"
    assert not home.exists()


def test_tabs_without_daemon_returns_actionable_json_error(tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    assert main(["tabs", "--browser", "brave"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert isinstance(json.loads(captured.err)["error"], str)
    assert not home.exists()


def test_profile_lock_rejects_a_second_cli_process_then_releases(tmp_path):
    paths = BrowserPaths(tmp_path, "brave")
    script = (
        "from pathlib import Path; from agent_browser.config import BrowserPaths; "
        f"p = BrowserPaths(Path({str(tmp_path)!r}), 'brave'); "
        "\nwith p.lease(): pass\n"
    )
    with paths.lease():
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=5,
        )
        assert result.returncode != 0
        assert "already in use" in result.stderr
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_missing_executable_is_actionable_without_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(tmp_path / "agent-data"))
    result = main(["open", "--browser", "brave", "--executable", str(tmp_path / "missing.exe")])
    assert result == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "The supplied browser executable does not exist."
    assert not (tmp_path / "agent-data").exists()
