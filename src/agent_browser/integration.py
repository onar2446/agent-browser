"""Install project-local agent instructions without changing agent configuration."""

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


def _preflight(root: Path, target: Path, content: bytes) -> bool:
    """Check every component before creating anything; return whether unchanged."""
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return False
        if _linked(info):
            raise BrowserError(f"Refusing a linked skill path: {current}")
        if current != target:
            if not stat.S_ISDIR(info.st_mode):
                raise BrowserError(f"Skill directory is blocked by an existing file: {current}")
        elif not stat.S_ISREG(info.st_mode):
            raise BrowserError(f"Skill destination is not a regular file: {current}")
        elif info.st_size != len(content) or current.read_bytes() != content:
            raise BrowserError(f"Skill already exists with different content; kept unchanged: {current}")
        else:
            return True
    return False


def install_skill(agent: str, *, project: Path | None = None) -> dict:
    """Install a rendered SKILL.md; all targets are preflighted before any write.

    ``project=None`` means the current directory, never the user's home. Codex
    and omp share one physical file. Existing identical content is left intact;
    edited content, symlinks and blocked parents are errors, with no overwrite.
    """
    if agent not in (*AGENTS, "all"):
        raise BrowserError("Choose a skill target: claude, codex, opencode, omp, or all.")
    try:
        root = (Path.cwd() if project is None else Path(project).expanduser()).resolve()
        if not root.is_dir():
            raise BrowserError("The skill project must be an existing directory.")
        command = _command(os.path.abspath(sys.executable), sys.platform)
        shell = "PowerShell" if sys.platform == "win32" else "POSIX shell (sh/bash/zsh)"
        template = resources.files("agent_browser").joinpath("integrations", "SKILL.md").read_text(
            encoding="utf-8"
        )
        content = template.replace("{{COMMAND}}", command).replace("{{SHELL}}", shell).encode("utf-8")
        selected = list(AGENTS) if agent == "all" else [agent]
        targets: dict[Path, list[str]] = {}
        for name in selected:
            target = root / _SKILL_ROOTS[name] / "skills" / "agent-browser" / "SKILL.md"
            targets.setdefault(target, []).append(name)
        unchanged = {target: _preflight(root, target, content) for target in targets}
    except OSError:
        raise BrowserError("Could not read the skill template or project. Check permissions.") from None

    created_files: list[tuple[Path, int, int]] = []
    created_dirs: list[Path] = []
    try:
        for target in targets:
            if unchanged[target]:
                continue
            current = root
            for part in target.parent.relative_to(root).parts:
                current = current / part
                try:
                    current.mkdir()
                except FileExistsError:
                    info = current.lstat()
                    if _linked(info) or not stat.S_ISDIR(info.st_mode):
                        raise BrowserError(f"Skill directory changed during installation: {current}") from None
                else:
                    created_dirs.append(current)
            try:
                with target.open("xb") as output:
                    info = os.fstat(output.fileno())
                    created_files.append((target, info.st_dev, info.st_ino))
                    output.write(content)
            except FileExistsError:
                raise BrowserError(f"Skill destination changed during installation; kept unchanged: {target}") from None
    except (OSError, BrowserError) as error:
        # Only remove files this invocation created, never pre-existing skills.
        for path, device, inode in reversed(created_files):
            try:
                info = path.lstat()
                if info.st_dev == device and info.st_ino == inode and not _linked(info):
                    written = path.read_bytes()
                    if content.startswith(written):
                        path.unlink()
            except OSError:
                pass
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass
        if isinstance(error, BrowserError):
            raise
        raise BrowserError("Could not install project skills. Check directory permissions and retry.") from None

    instructions = (
        "Reload or restart the agent and select agent-browser. "
        "In omp, the Agents project skill provider must be enabled; use "
        "skill://agent-browser or /skill:agent-browser when supported. "
        "If discovery is disabled, explicitly ask the agent to read the installed SKILL.md. "
        "No agent configuration or execution permissions were changed."
    )
    return {
        "event": "skills.installed",
        "project": str(root),
        "agents": selected,
        "files": [
            {"path": str(target), "status": "unchanged" if unchanged[target] else "installed", "agents": names}
            for target, names in targets.items()
        ],
        "command": command,
        "shell": shell,
        "instructions": instructions,
    }
