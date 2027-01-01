"""Input, isolation and profile ownership cases visible through the CLI."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from agent_browser import cli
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


def test_install_skills_emits_project_routing_without_starting_browser_or_daemon(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))

    monkeypatch.setenv("AGENT_BROWSER_BROWSER", "invalid-browser")

    def unexpected_runtime(*args, **kwargs):
        pytest.fail("Installing instructions must not load a browser profile or contact/start a daemon.")

    monkeypatch.setattr(BrowserPaths, "load", unexpected_runtime)
    monkeypatch.setattr(cli.client, "start", unexpected_runtime)
    monkeypatch.setattr(cli.client, "request", unexpected_runtime)
    assert main(["install-skills", "all", "--project", str(project)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    assert result["event"] == "skills.installed"
    assert result["project"] == str(project.resolve())
    assert result["agents"] == ["claude", "codex", "opencode", "omp"]
    assert result["routing"] == {
        "mode": "project_instructions", "competing_tools_disabled": False,
    }
    assert result["files"] == [
        {"path": str(project / ".claude/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["claude"]},
        {"path": str(project / ".agents/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["codex", "omp"]},
        {"path": str(project / ".opencode/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["opencode"]},
        {"path": str(project / "CLAUDE.md"), "status": "installed", "agents": ["claude"]},
        {"path": str(project / "AGENTS.md"), "status": "installed", "agents": ["codex", "opencode", "omp"]},
    ]
    for item in result["files"]:
        assert result["command"] in Path(item["path"]).read_text(encoding="utf-8")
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


_BROWSER_COMMANDS = [
    ["paths"], ["start"], ["status"], ["stop"], ["open"], ["tabs"],
    ["click", "--tab", "tab_1", "button"],
    ["fill", "--tab", "tab_1", "input", "text"],
    ["press", "--tab", "tab_1", "input", "Enter"],
    ["select", "--tab", "tab_1", "select", "value"],
    ["check", "--tab", "tab_1", "input"],
    ["wait", "--tab", "tab_1", "body"],
    ["back", "--tab", "tab_1"], ["forward", "--tab", "tab_1"],
    ["reload", "--tab", "tab_1"], ["close", "--tab", "tab_1"],
    ["snapshot", "--tab", "tab_1"], ["screenshot", "--tab", "tab_1"],
    ["file", "upload", "--tab", "tab_1", "input", "example.txt"],
    ["file", "download", "--tab", "tab_1", "a"],
    ["secret", "capture", "https://example.com"],
    ["secret", "fill", "--tab", "tab_1", "secret_1",
     "--email-selector", "#email", "--password-selector", "#password"],
    ["secret", "list"], ["secret", "delete", "secret_1"],
    ["login", "--tab", "tab_1", "--email-selector", "#email",
     "--password-selector", "#password", "--submit-selector", "button",
     "--success-selector", "#account"],
]


@pytest.mark.parametrize("argv", _BROWSER_COMMANDS)
@pytest.mark.parametrize("explicit", [False, True], ids=["environment", "explicit-override"])
def test_browser_selection_for_every_command(argv, explicit, tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    monkeypatch.setenv("AGENT_BROWSER_BROWSER", "invalid-browser" if explicit else "firefox")
    calls = []

    def browser_result(paths, *args, **kwargs):
        calls.append(paths.browser)
        return {"browser": paths.browser}

    for name in ("start", "status", "stop", "request"):
        monkeypatch.setattr(cli.client, name, browser_result)
    arguments = [*argv, "--browser", "brave"] if explicit else argv
    assert main(arguments) == 0
    captured = capsys.readouterr()
    expected = "brave" if explicit else "firefox"
    assert json.loads(captured.out)["browser"] == expected
    assert captured.err == ""
    assert calls == ([] if argv[0] == "paths" else [expected] * (2 if argv[0] == "open" else 1))
    assert not home.exists()


@pytest.mark.parametrize("browser", [None, "", "chrome", "brave", "chromium", "firefox"])
def test_browser_environment_defaults(browser, tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    if browser is None:
        monkeypatch.delenv("AGENT_BROWSER_BROWSER", raising=False)
    else:
        monkeypatch.setenv("AGENT_BROWSER_BROWSER", browser)
    assert main(["paths"]) == 0
    result = json.loads(capsys.readouterr().out)
    expected = browser or "chrome"
    assert result["browser"] == expected
    assert Path(result["profile"]) == home / "profiles" / expected
    assert not home.exists()


@pytest.mark.parametrize("argv", _BROWSER_COMMANDS)
def test_invalid_browser_environment_is_safe_and_has_no_side_effects(argv, tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    monkeypatch.setenv("AGENT_BROWSER_BROWSER", "../../private-token\n\x1b[31m")

    def unexpected_runtime(*args, **kwargs):
        pytest.fail("An invalid browser must not contact or start a daemon.")

    for name in ("start", "status", "stop", "request"):
        monkeypatch.setattr(cli.client, name, unexpected_runtime)
    monkeypatch.setattr(cli, "runtime_dir", unexpected_runtime)
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {"error": "Choose chrome, brave, chromium, or firefox."}
    assert not home.exists()


@pytest.mark.parametrize("argv", [[], ["open"], ["file", "upload"], ["secret", "capture"], ["login"]])
def test_help_ignores_invalid_browser_environment(argv, tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    monkeypatch.setenv("AGENT_BROWSER_BROWSER", "private-invalid-browser")

    def unexpected_runtime(*args, **kwargs):
        pytest.fail("Help must not load a browser profile or contact/start a daemon.")

    monkeypatch.setattr(BrowserPaths, "load", unexpected_runtime)
    for name in ("start", "status", "stop", "request"):
        monkeypatch.setattr(cli.client, name, unexpected_runtime)
    with pytest.raises(SystemExit) as exit_info:
        main([*argv, "--help"])
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "private-invalid-browser" not in captured.out
    if argv:
        assert "AGENT_BROWSER_BROWSER" in captured.out
    assert not home.exists()


def test_browser_environment_is_reread_for_each_main_call(tmp_path, monkeypatch, capsys):
    home = tmp_path / "agent-data"
    monkeypatch.setenv("AGENT_BROWSER_HOME", str(home))
    for browser in ("brave", "firefox", "invalid-browser", "", None):
        if browser is None:
            monkeypatch.delenv("AGENT_BROWSER_BROWSER", raising=False)
        else:
            monkeypatch.setenv("AGENT_BROWSER_BROWSER", browser)
        assert main(["paths"]) == (1 if browser == "invalid-browser" else 0)
        captured = capsys.readouterr()
        if browser == "invalid-browser":
            assert captured.out == ""
            assert json.loads(captured.err) == {"error": "Choose chrome, brave, chromium, or firefox."}
        else:
            assert json.loads(captured.out)["browser"] == (browser or "chrome")
            assert captured.err == ""
    assert not home.exists()
