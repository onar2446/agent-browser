"""Synchronous authenticated local RPC and serialized daemon lifecycle."""

from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
import threading
from typing import Iterator

from filelock import FileLock, Timeout

from .config import BrowserError, BrowserPaths, browser_executable
from .runtime import (
    PROTOCOL_VERSION,
    RuntimeState,
    RuntimeStateError,
    _check_path,
    _discard_stale_state,
    load_state,
    prepare_runtime,
    runtime_dir,
)

_RPC_TIMEOUT = 50
_PROBE_TIMEOUT = 2
_READY_TIMEOUT = 45
_MAX_REPLY = 65536
_MAX_READY = 1024


class _Unavailable(BrowserError):
    """The authenticated daemon could not be contacted reliably."""


_ERROR_MESSAGES = {
    "invalid_url": "The URL must be an absolute HTTP or HTTPS URL without credentials.",
    "unknown_tab": "That tab is no longer available; list tabs and try again.",
    "busy": "The browser is busy; retry the command.",
    "stopping": "The daemon is stopping; wait for stop to complete before starting it.",
    "navigation_failed": "Browser navigation failed; the daemon and other tabs remain available.",
    "action_failed": "The action was refused. Check the tab, fields and origin; Secret Box requires --headed. Use secret references for credentials.",
}


def _rpc(state: RuntimeState, operation: str, params: dict | None = None, *, timeout: float = _RPC_TIMEOUT) -> dict:
    if not isinstance(operation, str) or not isinstance(params if params is not None else {}, dict):
        raise BrowserError("Invalid daemon request.")
    try:
        body = json.dumps({
            "version": PROTOCOL_VERSION,
            "instance_id": state.instance_id,
            "operation": operation,
            "params": params if params is not None else {},
        }, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise BrowserError("Invalid daemon request.") from None
    if len(body) > 16384:
        raise BrowserError("Daemon request exceeds the safe size limit.")
    connection = http.client.HTTPConnection("127.0.0.1", state.port, timeout=timeout)
    try:
        connection.request("POST", "/rpc", body=body, headers={
            "Authorization": f"Bearer {state.token}",
            "Content-Type": "application/json",
            "Host": f"127.0.0.1:{state.port}",
        })
        response = connection.getresponse()
        payload = response.read(_MAX_REPLY + 1)
        if len(payload) > _MAX_REPLY:
            raise _Unavailable("The daemon returned an invalid response; use status or stop to recover safely.")
        reply = json.loads(payload)
        if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
            raise _Unavailable("The daemon returned an invalid response; use status or stop to recover safely.")
        if reply["ok"] is not True:
            error = reply.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            # A server error message is never reflected: it could include a URL,
            # token, page content, or an underlying exception.
            message = _ERROR_MESSAGES.get(code) if isinstance(code, str) else None
            raise BrowserError(message or "The daemon rejected the request; check status and retry.")
        if response.status != 200 or not isinstance(reply.get("result"), dict):
            raise _Unavailable("The daemon returned an invalid response; use status or stop to recover safely.")
        return reply["result"]
    except (OSError, http.client.HTTPException, ValueError, UnicodeError, RecursionError):
        raise _Unavailable("The daemon is unreachable; use start or stop to recover safely.") from None
    finally:
        connection.close()


def _running_status(state: RuntimeState, *, timeout: float = _PROBE_TIMEOUT) -> dict:
    result = _rpc(state, "status", timeout=timeout)
    if (result.get("state") != "running" or result.get("running") is not True
            or result.get("browser") != state.browser
            or result.get("instance_id") != state.instance_id
            or type(result.get("pid")) is not int or result["pid"] != state.pid
            or type(result.get("headless")) is not bool or result["headless"] != state.headless):
        raise _Unavailable("The daemon identity is inconsistent; use stop to recover safely.")
    return result


def status(paths: BrowserPaths) -> dict:
    try:
        state = load_state(paths)
    except BrowserError:
        return {"state": "invalid", "running": None, "browser": paths.browser}
    if state is None:
        return {"state": "stopped", "running": False, "browser": paths.browser}
    try:
        return _running_status(state)
    except BrowserError:
        return {"state": "unresponsive", "running": None, "browser": paths.browser}


def request(paths: BrowserPaths, operation: str, params: dict | None = None) -> dict:
    state = load_state(paths)
    if state is None:
        raise BrowserError("The browser daemon is not running; use start first.")
    timeout = 240 if operation == "login" else (195 if operation == "secret.capture" else _RPC_TIMEOUT)
    return _rpc(state, operation, params, timeout=timeout)


@contextmanager
def _lifecycle_lock(paths: BrowserPaths) -> Iterator[None]:
    prepare_runtime(paths)
    lock_path = runtime_dir(paths) / "lifecycle.lock"
    if lock_path.exists() or lock_path.is_symlink():
        _check_path(lock_path, directory=False)
    try:
        with FileLock(lock_path, timeout=60, mode=0o600):
            yield
    except Timeout:
        raise BrowserError("Another browser start or stop is in progress; retry when it completes.") from None
    except OSError:
        raise BrowserError("Cannot lock the browser daemon lifecycle safely.") from None


def _clear_stale(paths: BrowserPaths) -> None:
    # Use the very same ownership primitive as browser_session. Holding it
    # through removal prevents a delayed publisher from racing our cleanup.
    with paths.lease():
        _discard_stale_state(paths)


def _compatible(state: RuntimeState, headless: bool | None, executable: Path | None, *, explicit_executable: bool) -> None:
    if headless is not None and state.headless != headless:
        raise BrowserError("The running daemon uses a different display mode; stop it before changing mode.")
    if explicit_executable:
        requested = os.path.normcase(str(executable)) if executable is not None else None
        current = os.path.normcase(state.executable) if state.executable is not None else None
        if requested != current:
            raise BrowserError("The running daemon uses a different executable; stop it before changing executable.")


def _terminate_child(child: subprocess.Popen) -> None:
    """Only a Popen object created by this invocation is ever signaled."""
    if child.poll() is None:
        try:
            child.terminate()
        except OSError:
            pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            child.kill()
        except OSError:
            pass
        try:
            child.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            raise BrowserError("The new daemon did not exit; its profile remains protected. Retry status or stop.") from None
    except OSError:
        raise BrowserError("Cannot confirm the new daemon exited; retry status or stop safely.") from None


def _spawn(paths: BrowserPaths, headless: bool, executable: Path | None) -> subprocess.Popen:
    command = [sys.executable, "-m", "agent_browser.daemon", "--browser", paths.browser, "--home", str(paths.home)]
    if headless:
        command.append("--headless")
    if executable is not None:
        command.extend(("--executable", str(executable)))
    options = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        # Raw FileIO avoids a buffered reader lock making close() block if a
        # failed child's descendant still holds the readiness pipe open.
        "bufsize": 0,
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    try:
        return subprocess.Popen(command, **options)
    except OSError:
        raise BrowserError("Cannot launch the browser daemon; check the Python installation and executable.") from None


def _await_ready(child: subprocess.Popen) -> tuple[str, int]:
    lines: Queue[bytes | None] = Queue(maxsize=1)

    def read_line() -> None:
        try:
            line = child.stdout.readline(_MAX_READY + 1)
        except (OSError, ValueError):
            line = None
        lines.put(line)

    worker = threading.Thread(target=read_line, name="browser-daemon-readiness", daemon=True)
    worker.start()
    try:
        line = lines.get(timeout=_READY_TIMEOUT)
    except Empty:
        raise BrowserError("The browser daemon did not become ready in time; check its executable and retry.") from None
    try:
        if line is None or len(line) > _MAX_READY or not line.endswith(b"\n"):
            raise ValueError
        reply = json.loads(line)
        if (not isinstance(reply, dict) or reply.get("ready") is not True
                or set(reply) != {"ready", "instance_id", "pid"}
                or not isinstance(reply["instance_id"], str)
                or re.fullmatch(r"[0-9a-f]{32}", reply["instance_id"]) is None
                or type(reply["pid"]) is not int or not 0 < reply["pid"] <= 0xFFFFFFFF):
            raise ValueError
        return reply["instance_id"], reply["pid"]
    except (ValueError, UnicodeError, RecursionError):
        raise BrowserError(
            "The browser daemon could not start; check its executable and profile availability. "
            "For Chromium run `python -m patchright install chromium`. For Firefox install "
            '`python -m pip install "agent-browser-local[firefox]"` then run '
            "`python -m camoufox fetch`. Browser downloads are explicit, never automatic."
        ) from None


def start(paths: BrowserPaths, *, headless: bool | None = None, executable: Path | None = None) -> dict:
    if headless is not None and type(headless) is not bool:
        raise BrowserError("The requested display mode is invalid.")
    # A missing executable must fail before any runtime/profile directory exists.
    resolved = browser_executable(paths.browser, executable)
    with _lifecycle_lock(paths):
        try:
            state = load_state(paths)
        except RuntimeStateError:
            state = None
        if state is not None:
            try:
                running = _running_status(state)
            except BrowserError:
                _clear_stale(paths)
            else:
                _compatible(state, headless, resolved, explicit_executable=executable is not None)
                return {**running, "event": "already_running"}
        else:
            # Also refuse an owner with no published metadata yet.
            _clear_stale(paths)
        child = _spawn(paths, headless if headless is not None else False, resolved)
        ready_identity = None
        try:
            ready_identity = _await_ready(child)
            published = load_state(paths)
            # Windows venv python.exe can be a redirector: Popen.pid identifies
            # its launcher, not the Python worker. Match the private readiness
            # pipe to the atomically published instance instead.
            if published is None or (published.instance_id, published.pid) != ready_identity:
                raise BrowserError("The new daemon did not publish matching runtime metadata.")
            _compatible(published, headless if headless is not None else False, resolved, explicit_executable=True)
            running = _running_status(published)
        except BaseException:
            # A redirected worker can outlive the Popen launcher. Stop only the
            # exact authenticated worker that reached readiness, if available.
            if ready_identity is not None:
                try:
                    current = load_state(paths)
                    if current is not None and (current.instance_id, current.pid) == ready_identity:
                        _rpc(current, "stop", timeout=10)
                except BrowserError:
                    pass
            _terminate_child(child)
            raise
        finally:
            if child.stdout is not None:
                child.stdout.close()
        return {**running, "event": "started"}


def stop(paths: BrowserPaths) -> dict:
    with _lifecycle_lock(paths):
        try:
            state = load_state(paths)
        except RuntimeStateError:
            _clear_stale(paths)
            return {"event": "already_stopped", "running": False, "browser": paths.browser}
        if state is None:
            _clear_stale(paths)
            return {"event": "already_stopped", "running": False, "browser": paths.browser}
        try:
            result = _rpc(state, "stop")
        except BrowserError:
            _clear_stale(paths)
            return {"event": "already_stopped", "running": False, "browser": paths.browser}
        if (result.get("event") != "stopped" or result.get("running") is not False
                or result.get("browser") != paths.browser):
            raise BrowserError("The daemon did not confirm shutdown; check status before retrying.")
        # A successful reply is insufficient if a buggy server has not released
        # ownership. Never erase a replacement instance's metadata here.
        remaining = load_state(paths)
        if remaining is not None:
            raise BrowserError("Daemon shutdown has not finished; retry status or stop.")
        with paths.lease():
            pass
        return {"event": "stopped", "running": False, "browser": paths.browser}
