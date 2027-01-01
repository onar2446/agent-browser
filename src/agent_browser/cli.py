"""CLI clients of the dedicated local browser and its private credential interface."""

import argparse
import json
import os
from pathlib import Path
import sys

from . import client
from .browser import validate_url
from .config import BrowserError, BrowserPaths
from .integration import install_skill
from .protocol import validate_operation
from .runtime import runtime_dir
from .vault import normalize_origin


def _url(value: str) -> str:
    try:
        return validate_url(value)
    except BrowserError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _emit(**result) -> None:
    print(json.dumps(result, ensure_ascii=False), flush=True)


def _browser(command, *, tab=False):
    command.add_argument(
        "--browser", choices=("chrome", "brave", "chromium", "firefox"),
        help="Browser to use; overrides AGENT_BROWSER_BROWSER (default: chrome).",
    )
    if tab:
        command.add_argument("--tab", required=True, help="Tab ID from open or tabs.")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="agent-browser", description="A dedicated local browser for CLI agents."
    )
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "paths": "Show local data locations without creating them.",
        "start": "Start or reuse a compatible background daemon.",
        "status": "Inspect daemon state without starting a browser.",
        "stop": "Save the profile and stop the daemon.",
        "open": "Open a URL, starting the daemon when necessary.",
        "tabs": "List tab IDs and redacted URLs.",
    }.items():
        command = commands.add_parser(name, help=help_text)
        _browser(command)
        if name in ("start", "open"):
            command.add_argument("--executable", type=Path)
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--headless", dest="headless", action="store_true")
            mode.add_argument("--headed", dest="headless", action="store_false")
            command.set_defaults(headless=None)
        if name == "open":
            command.add_argument("url", nargs="?", default="about:blank", type=_url)
            command.add_argument("--tab")
    for name in ("click", "fill", "press", "select", "check", "wait", "back", "forward",
                 "reload", "close", "snapshot", "screenshot"):
        command = commands.add_parser(name, help=f"Run {name} on an existing daemon tab.")
        _browser(command, tab=True)
        command.set_defaults(operation=name)
        if name in ("click", "fill", "press", "select", "check", "wait"):
            command.add_argument("selector")
        if name == "click":
            command.add_argument("--button", choices=("left", "right", "middle"), default="left")
        elif name == "fill":
            command.add_argument("text", help="Non-sensitive text only; credentials use secret fill.")
        elif name == "press":
            command.add_argument("key", help="Keyboard key/shortcut, not literal text.")
        elif name == "select":
            command.add_argument("values", nargs="+")
        elif name == "check":
            command.add_argument("--uncheck", dest="checked", action="store_false", default=True)
        elif name == "wait":
            command.add_argument("--state", choices=("visible", "hidden", "attached", "detached"), default="visible")
            command.add_argument("--timeout", type=int, default=10000, metavar="MS")
        elif name == "screenshot":
            command.add_argument("--full-page", action="store_true")
    files = commands.add_parser("file", help="Explicit file upload or download.")
    file_commands = files.add_subparsers(dest="file_command", required=True)
    for name in ("upload", "download"):
        command = file_commands.add_parser(name)
        _browser(command, tab=True)
        command.add_argument("selector")
        command.set_defaults(operation=f"file.{name}")
        if name == "upload":
            command.add_argument("paths", nargs="+")
    secrets = commands.add_parser("secret", help="Credentials via a local isolated Secret Box only.")
    secret_commands = secrets.add_subparsers(dest="secret_command", required=True)
    for name in ("capture", "fill", "list", "delete"):
        command = secret_commands.add_parser(name)
        _browser(command, tab=name == "fill")
        command.set_defaults(operation=f"secret.{name}" if name in ("capture", "fill") else f"vault.{name}")
        if name == "capture":
            command.add_argument("origin", help="HTTPS site URL, or loopback HTTP for local testing.")
        if name in ("fill", "delete"):
            command.add_argument("ref", help="Opaque secret_ reference, never a password.")
        if name == "fill":
            command.add_argument("--email-selector", required=True)
            command.add_argument("--password-selector", required=True)
    login = commands.add_parser("login", help="Reuse a session or saved reference; require a success selector.")
    _browser(login, tab=True)
    login.set_defaults(operation="login")
    for name in ("email-selector", "password-selector", "submit-selector", "success-selector"):
        login.add_argument("--" + name, required=True)
    login.add_argument("--ref", help="Choose saved credentials if this site has several references.")
    skills = commands.add_parser("install-skills", help="Install browser skills and CLI-only project rules; preserve user edits.")
    skills.add_argument("agent", choices=("claude", "codex", "opencode", "omp", "all"))
    skills.add_argument("--project", type=Path)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "install-skills":
            _emit(**install_skill(args.agent, project=args.project))
            return 0
        args.browser = args.browser or os.environ.get("AGENT_BROWSER_BROWSER") or "chrome"
        paths = BrowserPaths.load(args.browser)
        if args.command == "paths":
            result = {"browser": args.browser, "home": str(paths.home),
                      "profile": str(paths.profile), "runtime": str(runtime_dir(paths))}
        elif args.command == "start":
            result = client.start(paths, headless=args.headless, executable=args.executable)
        elif args.command == "status":
            result = client.status(paths)
        elif args.command == "stop":
            result = client.stop(paths)
        elif args.command == "tabs":
            result = client.request(paths, "tabs")
        elif args.command == "open":
            client.start(paths, headless=args.headless, executable=args.executable)
            params = {"url": args.url}
            if args.tab is not None:
                params["tab"] = args.tab
            result = client.request(paths, "open", params)
        else:
            reserved = {"command", "browser", "operation", "file_command", "secret_command"}
            params = {key: value for key, value in vars(args).items() if key not in reserved and value is not None}
            if args.operation == "secret.capture":
                params["origin"] = normalize_origin(params["origin"])
            operation, params = validate_operation(args.operation, params)
            result = client.request(paths, operation, params)
        _emit(**result)
        return 1 if result.get("state") in ("unresponsive", "invalid") else 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "Client interrupted; use status to check the daemon."}), file=sys.stderr, flush=True)
        return 130
    except (BrowserError, OSError) as error:
        message = str(error) if isinstance(error, BrowserError) else (
            "Could not access the local daemon or data directory. Check file permissions."
        )
        print(json.dumps({"error": message}), file=sys.stderr, flush=True)
        return 1
