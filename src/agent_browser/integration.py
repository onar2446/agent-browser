"""Install project-local browser skills and startup rules, not tool permissions."""

from dataclasses import dataclass
from importlib import resources
import os
from pathlib import Path
import shlex
import stat
import sys

from .config import BrowserError


AGENTS = ("claude", "codex", "opencode", "omp")
_SKILL_ROOTS = {
    "claude": ".claude",
    "codex": ".agents",
    "opencode": ".opencode",
    "omp": ".agents",
}
_RULE_FILES = {"claude": "CLAUDE.md", "codex": "AGENTS.md", "opencode": "AGENTS.md", "omp": "AGENTS.md"}
_RULE_START = b"<!-- agent-browser:begin -->"
_RULE_END = b"<!-- agent-browser:end -->"


@dataclass
class _PlannedFile:
    path: Path
    agents: list[str]
    before: bytes | None
    addition: bytes
    identity: tuple[int, int] | None

    @property
    def status(self) -> str:
        if not self.addition:
            return "unchanged"
        return "installed" if self.before is None else "appended"


def _command(executable: str, platform: str) -> str:
    """Preserve the venv executable, including symlinks; Windows uses PowerShell."""
    if platform == "win32":
        return "& '" + executable.replace("'", "''") + "' -m agent_browser"
    return shlex.quote(executable) + " -m agent_browser"


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _existing(root: Path, target: Path) -> tuple[bytes | None, tuple[int, int] | None]:
    """Inspect the entire destination path without accepting links or special files."""
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None, None
        if _linked(info):
            raise BrowserError(f"Refusing a linked instruction path: {current}")
        if current != target:
            if not stat.S_ISDIR(info.st_mode):
                raise BrowserError(f"Instruction directory is blocked by an existing file: {current}")
        else:
            if not stat.S_ISREG(info.st_mode):
                raise BrowserError(f"Instruction destination is not a regular file: {current}")
            if info.st_nlink != 1:
                raise BrowserError(f"Refusing a hardlinked instruction file: {current}")
            return current.read_bytes(), _identity(info)
    return None, None


def _rule_addition(existing: bytes | None, block: bytes, target: Path) -> bytes:
    if existing is None:
        return block
    newline = b"\r\n" if b"\r\n" in existing else b"\n"
    block = block.replace(b"\r\n", b"\n").replace(b"\n", newline)
    starts, ends = existing.count(_RULE_START), existing.count(_RULE_END)
    if starts or ends:
        start = existing.find(_RULE_START)
        end = existing.find(_RULE_END) + len(_RULE_END)
        if starts != 1 or ends != 1 or existing[start:end] != block.rstrip(b"\r\n"):
            raise BrowserError(f"Agent Browser instruction block was edited or malformed; kept unchanged: {target}")
        return b""
    separator = b"" if not existing else (b"" if existing.endswith(b"\n") else newline) + newline
    return separator + block


def _verify_opened(plan: _PlannedFile, output) -> os.stat_result:
    current = plan.path.lstat()
    opened = os.fstat(output.fileno())
    if (_linked(current) or current.st_nlink != 1 or _identity(current) != plan.identity
            or _identity(opened) != plan.identity or output.read() != plan.before):
        raise BrowserError(f"Instruction destination changed during installation; kept unchanged: {plan.path}")
    return opened


def _rollback(written: list[tuple[_PlannedFile, tuple[int, int]]], created_dirs: list[Path]) -> None:
    # Undo only our own writes when nobody has replaced or subsequently edited them.
    for plan, identity in reversed(written):
        try:
            info = plan.path.lstat()
            if _linked(info) or info.st_nlink != 1 or _identity(info) != identity:
                continue
            current = plan.path.read_bytes()
            before = plan.before or b""
            if not current.startswith(before) or not plan.addition.startswith(current[len(before):]):
                continue
            if plan.before is None:
                plan.path.unlink()
            else:
                with plan.path.open("r+b") as output:
                    if _identity(os.fstat(output.fileno())) == identity and output.read() == current:
                        output.truncate(len(before))
        except OSError:
            pass
    for directory in reversed(created_dirs):
        try:
            directory.rmdir()
        except OSError:
            pass


def install_skill(agent: str, *, project: Path | None = None) -> dict:
    """Install skills and project startup rules after preflighting every destination.

    Existing skill edits and edited/malformed managed blocks are conflicts. Root
    instructions are appended, never replaced; matching blocks are left intact.
    This is instruction-level routing, not permission enforcement on other tools.
    """
    if agent not in (*AGENTS, "all"):
        raise BrowserError("Choose a skill target: claude, codex, opencode, omp, or all.")
    try:
        root = (Path.cwd() if project is None else Path(project).expanduser()).resolve()
        if not root.is_dir():
            raise BrowserError("The skill project must be an existing directory.")
        command = _command(os.path.abspath(sys.executable), sys.platform)
        shell = "PowerShell" if sys.platform == "win32" else "POSIX shell (sh/bash/zsh)"
        templates = resources.files("agent_browser").joinpath("integrations")

        def render(name: str) -> bytes:
            return templates.joinpath(name).read_text(encoding="utf-8").replace(
                "{{COMMAND}}", command
            ).replace("{{SHELL}}", shell).encode("utf-8")

        skill_content = render("SKILL.md")
        rule_content = render("PROJECT_RULES.md")
        selected = list(AGENTS) if agent == "all" else [agent]
        skills: dict[Path, list[str]] = {}
        rules: dict[Path, list[str]] = {}
        for name in selected:
            target = root / _SKILL_ROOTS[name] / "skills" / "agent-browser" / "SKILL.md"
            skills.setdefault(target, []).append(name)
            rules.setdefault(root / _RULE_FILES[name], []).append(name)
        plans: list[_PlannedFile] = []
        for target, names in skills.items():
            before, identity = _existing(root, target)
            if before is not None and before != skill_content:
                raise BrowserError(f"Skill already exists with different content; kept unchanged: {target}")
            plans.append(_PlannedFile(target, names, before, skill_content if before is None else b"", identity))
        for target, names in rules.items():
            before, identity = _existing(root, target)
            plans.append(_PlannedFile(target, names, before, _rule_addition(before, rule_content, target), identity))
    except OSError:
        raise BrowserError("Could not read instruction templates or project. Check permissions.") from None

    written: list[tuple[_PlannedFile, tuple[int, int]]] = []
    created_dirs: list[Path] = []
    try:
        for plan in plans:
            if plan.status == "unchanged":
                continue
            current = root
            for part in plan.path.parent.relative_to(root).parts:
                current = current / part
                try:
                    current.mkdir()
                except FileExistsError:
                    info = current.lstat()
                    if _linked(info) or not stat.S_ISDIR(info.st_mode):
                        raise BrowserError(f"Instruction directory changed during installation: {current}") from None
                else:
                    created_dirs.append(current)
            try:
                with plan.path.open("xb" if plan.before is None else "r+b") as output:
                    info = os.fstat(output.fileno()) if plan.before is None else _verify_opened(plan, output)
                    written.append((plan, _identity(info)))
                    if plan.before is not None:
                        output.seek(0, os.SEEK_END)
                    output.write(plan.addition)
            except FileExistsError:
                raise BrowserError(f"Instruction destination changed during installation; kept unchanged: {plan.path}") from None
    except (OSError, BrowserError) as error:
        _rollback(written, created_dirs)
        if isinstance(error, BrowserError):
            raise
        raise BrowserError("Could not install project instructions. Check directory permissions and retry.") from None

    return {
        "event": "skills.installed",
        "project": str(root),
        "agents": selected,
        "files": [{"path": str(plan.path), "status": plan.status, "agents": plan.agents} for plan in plans],
        "command": command,
        "shell": shell,
        "routing": {"mode": "project_instructions", "competing_tools_disabled": False},
        "instructions": (
            "Reload the agent in this project and verify its root instructions are loaded. "
            "Browser work must use Agent Browser CLI; stop and report errors rather than falling back to another browser tool. "
            "Skills contain detailed commands; enable skill discovery or explicitly read the installed SKILL.md. "
            "Project rules are instructions only: no MCP servers, agent configuration, or execution permissions were changed. "
            "For technical enforcement, disable/remove competing browser tools in the host or deny them using its supported permissions, "
            "reload, and verify the available tool list."
        ),
    }
