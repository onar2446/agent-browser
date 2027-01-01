"""Real filesystem coverage for local skill discovery and non-destructive installs."""

from pathlib import Path
import shlex
import sys
from types import SimpleNamespace

import pytest

from agent_browser import integration
from agent_browser.config import BrowserError
from agent_browser.integration import install_skill


@pytest.mark.parametrize(("agent", "directory"), [
    ("claude", ".claude"),
    ("codex", ".agents"),
    ("opencode", ".opencode"),
    ("omp", ".agents"),
])
def test_installs_discoverable_skill_with_bound_interpreter(tmp_path, agent, directory):
    result = install_skill(agent, project=tmp_path)
    target = tmp_path / directory / "skills" / "agent-browser" / "SKILL.md"
    content = target.read_text(encoding="utf-8")
    assert result["files"] == [{"path": str(target), "status": "installed", "agents": [agent]}]
    assert "{{COMMAND}}" not in content
    assert f"{result['command']} status --browser brave" in content
    assert f"{result['command']} secret capture https://example.com --browser brave" in content
    assert f"{result['command']} install-skills all --project" in content
    executable = str(Path(sys.executable).absolute())
    if sys.platform == "win32":
        assert result["command"] == "& '" + executable.replace("'", "''") + "' -m agent_browser"
    else:
        assert shlex.split(result["command"]) == [executable, "-m", "agent_browser"]
    assert sorted(path.name for path in tmp_path.iterdir()) == [directory]


def test_all_deduplicates_shared_codex_omp_path_and_is_byte_idempotent(tmp_path):
    first = install_skill("all", project=tmp_path)
    assert first["agents"] == ["claude", "codex", "opencode", "omp"]
    shared = tmp_path / ".agents/skills/agent-browser/SKILL.md"
    assert next(file for file in first["files"] if file["path"] == str(shared))["agents"] == ["codex", "omp"]
    originals = {item["path"]: (Path(item["path"]).read_bytes(), Path(item["path"]).stat().st_mtime_ns) for item in first["files"]}
    second = install_skill("all", project=tmp_path)
    assert {item["status"] for item in second["files"]} == {"unchanged"}
    assert {item["path"]: (Path(item["path"]).read_bytes(), Path(item["path"]).stat().st_mtime_ns) for item in second["files"]} == originals
    assert install_skill("omp", project=tmp_path)["files"][0]["status"] == "unchanged"
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("SKILL.md")} == {
        Path(".claude/skills/agent-browser/SKILL.md"),
        Path(".agents/skills/agent-browser/SKILL.md"),
        Path(".opencode/skills/agent-browser/SKILL.md"),
    }


def test_late_conflict_is_preflighted_before_any_other_target_changes(tmp_path):
    conflict = tmp_path / ".opencode/skills/agent-browser/SKILL.md"
    conflict.parent.mkdir(parents=True)
    existing = b"User-authored skill\r\nKeep my instructions.\r\n"
    conflict.write_bytes(existing)
    with pytest.raises(BrowserError, match="different content") as failure:
        install_skill("all", project=tmp_path)
    assert str(conflict) in str(failure.value)
    assert conflict.read_bytes() == existing
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / ".agents").exists()


def test_user_edit_after_install_is_never_overwritten(tmp_path):
    result = install_skill("claude", project=tmp_path)
    target = Path(result["files"][0]["path"])
    custom = target.read_bytes() + b"\nUser-specific policy.\n"
    target.write_bytes(custom)
    with pytest.raises(BrowserError, match="different content"):
        install_skill("claude", project=tmp_path)
    assert target.read_bytes() == custom


@pytest.mark.parametrize("blocker", [".opencode", ".opencode/skills", ".opencode/skills/agent-browser"])
def test_blocked_parent_preflights_all_targets(tmp_path, blocker):
    target = tmp_path / blocker
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("unrelated file", encoding="utf-8")
    with pytest.raises(BrowserError, match="blocked"):
        install_skill("all", project=tmp_path)
    assert target.read_text(encoding="utf-8") == "unrelated file"
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / ".agents").exists()


def test_existing_directory_at_skill_filename_is_not_removed(tmp_path):
    target = tmp_path / ".opencode/skills/agent-browser/SKILL.md"
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(BrowserError, match="not a regular file"):
        install_skill("all", project=tmp_path)
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / ".claude").exists()


@pytest.mark.parametrize("link_kind", ["directory", "file", "dangling"])
def test_symlinks_cannot_redirect_or_overwrite_installation(tmp_path, link_kind):
    project = tmp_path / "project"
    project.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if link_kind == "directory":
        link = project / ".opencode"
        destination = elsewhere
    else:
        link = project / ".opencode/skills/agent-browser/SKILL.md"
        link.parent.mkdir(parents=True)
        destination = elsewhere / "user-skill.md"
        if link_kind == "file":
            destination.write_text("user content", encoding="utf-8")
    try:
        link.symlink_to(destination, target_is_directory=link_kind == "directory")
    except OSError:
        pytest.skip("Creating test symlinks requires OS support or Windows developer privileges.")
    with pytest.raises(BrowserError, match="linked skill path"):
        install_skill("all", project=project)
    assert link.is_symlink()
    assert not (project / ".claude").exists()
    if link_kind == "file":
        assert destination.read_text(encoding="utf-8") == "user content"
    else:
        assert list(elsewhere.iterdir()) == []


def test_io_failure_rolls_back_only_files_this_install_created(tmp_path, monkeypatch):
    existing = install_skill("claude", project=tmp_path)
    keep = Path(existing["files"][0]["path"])
    original = keep.read_bytes()
    open_file = Path.open

    def fail_final_target(path, mode="r", *args, **kwargs):
        if mode == "xb" and ".opencode" in path.parts:
            raise PermissionError("private OS error should not reach the user")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_final_target)
    with pytest.raises(BrowserError, match="Check directory permissions") as failure:
        install_skill("all", project=tmp_path)
    assert "private OS error" not in str(failure.value)
    assert keep.read_bytes() == original
    assert not (tmp_path / ".agents").exists()
    assert not (tmp_path / ".opencode").exists()


def test_defaults_to_current_project_without_home_configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = install_skill("codex")
    assert Path(result["project"]) == tmp_path.resolve()
    assert Path(result["files"][0]["path"]).is_relative_to(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == [".agents"]


@pytest.mark.parametrize("project_kind", ["missing", "file"])
def test_requires_existing_project_directory(tmp_path, project_kind):
    project = tmp_path / project_kind
    if project_kind == "file":
        project.write_text("not a directory", encoding="utf-8")
    with pytest.raises(BrowserError, match="existing directory"):
        install_skill("all", project=project)
    assert not project.is_dir()


def test_invalid_agent_does_not_create_any_files(tmp_path):
    with pytest.raises(BrowserError, match="Choose a skill target"):
        install_skill("unsupported", project=tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("platform", "executable", "expected"), [
    ("win32", "C:\\Agent's $tools` & stuff\\.venv\\Scripts\\python.exe", "& 'C:\\Agent''s $tools` & stuff\\.venv\\Scripts\\python.exe' -m agent_browser"),
    ("linux", "/home/person/agent's browser/.venv/bin/python", "'/home/person/agent'\"'\"'s browser/.venv/bin/python' -m agent_browser"),
    ("darwin", "/Users/person/Agent Browser/.venv/bin/python", "'/Users/person/Agent Browser/.venv/bin/python' -m agent_browser"),
])
def test_platform_command_quoting_handles_spaces_and_shell_characters(platform, executable, expected):
    command = integration._command(executable, platform)
    assert command == expected
    if platform != "win32":
        assert shlex.split(command) == [executable, "-m", "agent_browser"]


def test_windows_generated_skill_declares_powershell_and_escaped_command(tmp_path, monkeypatch):
    executable = str(tmp_path / "Agent's $tools` & stuff" / ".venv" / "python.exe")
    monkeypatch.setattr(integration, "sys", SimpleNamespace(executable=executable, platform="win32"))
    result = install_skill("omp", project=tmp_path)
    text = Path(result["files"][0]["path"]).read_text(encoding="utf-8")
    assert result["shell"] == "PowerShell"
    assert "**PowerShell**" in text
    assert result["command"] == "& '" + str(Path(executable).absolute()).replace("'", "''") + "' -m agent_browser"
    assert result["command"] + " open https://example.com --browser brave --headed" in text


def test_interpreter_symlink_is_not_resolved_out_of_venv(tmp_path, monkeypatch):
    # A venv's bin/python is commonly a symlink to the system interpreter.
    venv = tmp_path / ".venv/bin"
    venv.mkdir(parents=True)
    executable = venv / "python"
    try:
        executable.symlink_to(sys.executable)
    except OSError:
        pytest.skip("Creating test symlinks requires OS support or Windows developer privileges.")
    monkeypatch.setattr(integration, "sys", SimpleNamespace(executable=str(executable), platform="linux"))
    project = tmp_path / "project"
    project.mkdir()
    result = install_skill("claude", project=project)
    assert shlex.split(result["command"]) == [str(executable), "-m", "agent_browser"]
