"""Real filesystem coverage for local skill discovery and non-destructive installs."""

from pathlib import Path
import shlex
import sys
from types import SimpleNamespace

import pytest

from agent_browser import integration
from agent_browser.config import BrowserError
from agent_browser.integration import install_skill


BEGIN_RULES = b"<!-- agent-browser:begin -->"
END_RULES = b"<!-- agent-browser:end -->"


@pytest.fixture
def generated_instructions(tmp_path_factory):
    project = tmp_path_factory.mktemp("generated-instructions")
    result = install_skill("all", project=project)
    return {
        "command": result["command"],
        "rules": {name: (project / name).read_bytes() for name in ("CLAUDE.md", "AGENTS.md")},
        "skill": (project / ".opencode/skills/agent-browser/SKILL.md").read_bytes(),
    }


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
    rules = tmp_path / ("CLAUDE.md" if agent == "claude" else "AGENTS.md")
    assert result["event"] == "skills.installed"
    assert result["project"] == str(tmp_path.resolve())
    assert result["agents"] == [agent]
    assert result["files"] == [
        {"path": str(target), "status": "installed", "agents": [agent]},
        {"path": str(rules), "status": "installed", "agents": [agent]},
    ]
    assert result["routing"] == {
        "mode": "project_instructions", "competing_tools_disabled": False,
    }
    rules_content = rules.read_bytes()
    assert rules_content.count(BEGIN_RULES) == 1
    assert rules_content.count(END_RULES) == 1
    assert result["command"].encode("utf-8") in rules_content
    assert b"{{COMMAND}}" not in rules_content
    assert b"{{SHELL}}" not in rules_content
    assert b"Do not use Playwright MCP" in rules_content
    assert b"stop browser work and report the blocker" in rules_content
    assert b"Do not silently fall back" in rules_content
    assert b"not a technical tool-permission boundary" in rules_content
    assert isinstance(result["instructions"], str) and result["instructions"]
    assert "{{COMMAND}}" not in content
    assert f"{result['command']} status --browser brave" in content
    assert f"{result['command']} secret capture https://example.com --browser brave" in content
    assert f"{result['command']} install-skills all --project" in content
    executable = str(Path(sys.executable).absolute())
    if sys.platform == "win32":
        assert result["command"] == "& '" + executable.replace("'", "''") + "' -m agent_browser"
    else:
        assert shlex.split(result["command"]) == [executable, "-m", "agent_browser"]
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([directory, rules.name])


def test_all_deduplicates_shared_codex_omp_path_and_is_byte_idempotent(tmp_path):
    first = install_skill("all", project=tmp_path)
    assert first["agents"] == ["claude", "codex", "opencode", "omp"]
    assert first["files"] == [
        {"path": str(tmp_path / ".claude/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["claude"]},
        {"path": str(tmp_path / ".agents/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["codex", "omp"]},
        {"path": str(tmp_path / ".opencode/skills/agent-browser/SKILL.md"), "status": "installed", "agents": ["opencode"]},
        {"path": str(tmp_path / "CLAUDE.md"), "status": "installed", "agents": ["claude"]},
        {"path": str(tmp_path / "AGENTS.md"), "status": "installed", "agents": ["codex", "opencode", "omp"]},
    ]
    shared = tmp_path / ".agents/skills/agent-browser/SKILL.md"
    assert next(file for file in first["files"] if file["path"] == str(shared))["agents"] == ["codex", "omp"]
    originals = {item["path"]: (Path(item["path"]).read_bytes(), Path(item["path"]).stat().st_mtime_ns) for item in first["files"]}
    second = install_skill("all", project=tmp_path)
    assert {item["status"] for item in second["files"]} == {"unchanged"}
    assert {item["path"]: (Path(item["path"]).read_bytes(), Path(item["path"]).stat().st_mtime_ns) for item in second["files"]} == originals
    for agent in ("claude", "codex", "opencode", "omp"):
        individual = install_skill(agent, project=tmp_path)
        assert len(individual["files"]) == 2
        assert all(item["status"] == "unchanged" and item["agents"] == [agent] for item in individual["files"])
    assert {path: (Path(path).read_bytes(), Path(path).stat().st_mtime_ns) for path in originals} == originals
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
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / "AGENTS.md").exists()


def test_user_edit_after_install_is_never_overwritten(tmp_path):
    result = install_skill("claude", project=tmp_path)
    target = Path(result["files"][0]["path"])
    rules = tmp_path / "CLAUDE.md"
    original_rules = (rules.read_bytes(), rules.stat().st_mtime_ns)
    custom = target.read_bytes() + b"\nUser-specific policy.\n"
    target.write_bytes(custom)
    with pytest.raises(BrowserError, match="different content"):
        install_skill("claude", project=tmp_path)
    assert target.read_bytes() == custom
    assert (rules.read_bytes(), rules.stat().st_mtime_ns) == original_rules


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
    with pytest.raises(BrowserError) as failure:
        install_skill("all", project=project)
    assert str(link) in str(failure.value)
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
    existing_rules = tmp_path / "CLAUDE.md"
    original_rules = (existing_rules.read_bytes(), existing_rules.stat().st_mtime_ns)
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
    assert (existing_rules.read_bytes(), existing_rules.stat().st_mtime_ns) == original_rules
    assert not (tmp_path / ".agents").exists()
    assert not (tmp_path / ".opencode").exists()
    assert not (tmp_path / "AGENTS.md").exists()


@pytest.mark.parametrize(("agent", "filename"), [("claude", "CLAUDE.md"), ("codex", "AGENTS.md")])
@pytest.mark.parametrize("original", [
    b"User policy without a final newline",
    "# Project policy\r\nKeep café and 日本語 unchanged.\r\n".encode("utf-8"),
    b"\xef\xbb\xbf" + "# Local rules\r\nKeep naïve text.\r\n".encode("utf-8"),
])
def test_appends_rules_without_rewriting_existing_instruction_bytes(tmp_path, agent, filename, original):
    target = tmp_path / filename
    target.write_bytes(original)
    result = install_skill(agent, project=tmp_path)
    assert result["files"][-1] == {"path": str(target), "status": "appended", "agents": [agent]}
    installed = target.read_bytes()
    assert installed[:len(original)] == original
    addition = installed[len(original):]
    assert addition.count(BEGIN_RULES) == 1
    assert addition.count(END_RULES) == 1
    assert result["command"].encode("utf-8") in addition
    mtime = target.stat().st_mtime_ns
    again = install_skill(agent, project=tmp_path)
    assert all(item["status"] == "unchanged" for item in again["files"])
    assert (target.read_bytes(), target.stat().st_mtime_ns) == (installed, mtime)


@pytest.mark.parametrize(("agent", "filename"), [("claude", "CLAUDE.md"), ("codex", "AGENTS.md")])
def test_matching_block_preserves_unrelated_instructions_on_both_sides(tmp_path, generated_instructions, agent, filename):
    target = tmp_path / filename
    block = generated_instructions["rules"][filename].replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    original = (
        b"\xef\xbb\xbf# Existing policy\r\n\r\n" + block
        + "\r\n# More user rules\r\nKeep 日本語 here.\r\n".encode("utf-8")
    )
    target.write_bytes(original)
    mtime = target.stat().st_mtime_ns
    result = install_skill(agent, project=tmp_path)
    assert result["files"][0]["status"] == "installed"
    assert result["files"][1] == {"path": str(target), "status": "unchanged", "agents": [agent]}
    assert (target.read_bytes(), target.stat().st_mtime_ns) == (original, mtime)


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md"])
@pytest.mark.parametrize("conflict", ["edited", "missing_begin", "missing_end", "reversed", "duplicate"])
def test_conflicting_managed_rules_preflight_before_any_skill_write(tmp_path, generated_instructions, filename, conflict):
    content = generated_instructions["rules"][filename]
    if conflict == "edited":
        content = content.replace(generated_instructions["command"].encode("utf-8"), b"different-browser-command")
    elif conflict == "missing_begin":
        content = content.replace(BEGIN_RULES, b"")
    elif conflict == "missing_end":
        content = content.replace(END_RULES, b"")
    elif conflict == "reversed":
        content = END_RULES + b"\n" + BEGIN_RULES
    else:
        content += b"\n" + content
    target = tmp_path / filename
    original = b"Original user policy\r\n" + content
    target.write_bytes(original)
    other = tmp_path / ("AGENTS.md" if filename == "CLAUDE.md" else "CLAUDE.md")
    other.write_bytes(b"Other project instructions\r\n")
    with pytest.raises(BrowserError):
        install_skill("all", project=tmp_path)
    assert target.read_bytes() == original
    assert other.read_bytes() == b"Other project instructions\r\n"
    assert {path.name for path in tmp_path.iterdir()} == {"CLAUDE.md", "AGENTS.md"}


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md"])
def test_directory_at_root_instruction_path_preflights_all_targets(tmp_path, filename):
    target = tmp_path / filename
    target.mkdir()
    keep = target / "keep.txt"
    keep.write_bytes(b"Keep this directory intact.")
    with pytest.raises(BrowserError):
        install_skill("all", project=tmp_path)
    assert keep.read_bytes() == b"Keep this directory intact."
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md"])
@pytest.mark.parametrize("link_kind", ["file", "dangling", "directory", "hardlink"])
def test_linked_root_instructions_never_write_outside_project(tmp_path, filename, link_kind):
    project = tmp_path / "project"
    project.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    destination = elsewhere / "user-instructions.md"
    if link_kind == "directory":
        destination.mkdir()
    elif link_kind != "dangling":
        destination.write_bytes(b"External instructions\r\n")
    target = project / filename
    try:
        if link_kind == "hardlink":
            target.hardlink_to(destination)
        else:
            target.symlink_to(destination, target_is_directory=link_kind == "directory")
    except OSError:
        pytest.skip("Creating test links requires filesystem support or Windows developer privileges.")
    with pytest.raises(BrowserError):
        install_skill("all", project=project)
    assert list(project.iterdir()) == [target]
    if link_kind == "dangling":
        assert not destination.exists()
    elif link_kind == "directory":
        assert list(destination.iterdir()) == []
    else:
        assert destination.read_bytes() == b"External instructions\r\n"


def test_hardlinked_skill_is_rejected_even_when_content_matches(tmp_path, generated_instructions):
    project = tmp_path / "project"
    project.mkdir()
    external = tmp_path / "external-skill.md"
    original = generated_instructions["skill"]
    external.write_bytes(original)
    target = project / ".opencode/skills/agent-browser/SKILL.md"
    target.parent.mkdir(parents=True)
    try:
        target.hardlink_to(external)
    except OSError:
        pytest.skip("Creating test hardlinks requires filesystem support.")
    with pytest.raises(BrowserError):
        install_skill("all", project=project)
    assert external.read_bytes() == original
    assert not (project / ".claude").exists()
    assert not (project / ".agents").exists()
    assert not (project / "CLAUDE.md").exists()
    assert not (project / "AGENTS.md").exists()


def test_rollback_does_not_truncate_instructions_changed_after_own_append(tmp_path, monkeypatch):
    first_rules = tmp_path / "CLAUDE.md"
    original = b"My original policy\r\n"
    first_rules.write_bytes(original)
    last_rules = tmp_path / "AGENTS.md"
    concurrent = b"\nUser added this during installation.\n"
    open_file = Path.open
    changed = None

    def fail_after_user_edit(path, mode="r", *args, **kwargs):
        nonlocal changed
        if path == last_rules and any(flag in mode for flag in "wax+"):
            with open_file(first_rules, "ab") as output:
                output.write(concurrent)
            changed = first_rules.read_bytes()
            raise PermissionError("installation interrupted")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_after_user_edit)
    with pytest.raises(BrowserError):
        install_skill("all", project=tmp_path)
    assert changed is not None
    assert changed.startswith(original)
    assert changed.endswith(concurrent)
    assert first_rules.read_bytes() == changed
    assert list(tmp_path.iterdir()) == [first_rules]


@pytest.mark.parametrize("existing_rules", [False, True])
def test_late_rules_write_failure_rolls_back_skills_and_only_own_instruction_changes(tmp_path, monkeypatch, existing_rules):
    original = b"\xef\xbb\xbf" + "# My policy\r\nPreserve café exactly.\r\n".encode("utf-8")
    first_rules = tmp_path / "CLAUDE.md"
    last_rules = tmp_path / "AGENTS.md"
    if existing_rules:
        first_rules.write_bytes(original)
        last_rules.write_bytes(original)
    unrelated = tmp_path / "notes.txt"
    unrelated.write_bytes(b"Not managed by the installer.")
    open_file = Path.open
    attempted = False

    def fail_last_rules(path, mode="r", *args, **kwargs):
        nonlocal attempted
        if path == last_rules and any(flag in mode for flag in "wax+"):
            attempted = True
            assert first_rules.read_bytes().count(BEGIN_RULES) == 1
            raise PermissionError("private filesystem details")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_last_rules)
    with pytest.raises(BrowserError, match="Check directory permissions") as failure:
        install_skill("all", project=tmp_path)
    assert attempted
    assert "private filesystem details" not in str(failure.value)
    assert unrelated.read_bytes() == b"Not managed by the installer."
    if existing_rules:
        assert first_rules.read_bytes() == original
        assert last_rules.read_bytes() == original
        assert {path.name for path in tmp_path.iterdir()} == {"CLAUDE.md", "AGENTS.md", "notes.txt"}
    else:
        assert list(tmp_path.iterdir()) == [unrelated]


def test_defaults_to_current_project_without_home_configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = install_skill("codex")
    assert Path(result["project"]) == tmp_path.resolve()
    assert Path(result["files"][0]["path"]).is_relative_to(tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == [".agents", "AGENTS.md"]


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
    rules = Path(result["files"][1]["path"]).read_text(encoding="utf-8")
    assert "**PowerShell**" in rules
    assert result["command"] + " --help" in rules
    assert "{{COMMAND}}" not in rules
    assert "{{SHELL}}" not in rules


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
