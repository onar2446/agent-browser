"""Deterministic runtime, ownership, lifecycle, and local transport edge cases."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import threading

import pytest

from agent_browser import client, runtime
from agent_browser.config import BrowserError, BrowserPaths
from agent_browser.runtime import RuntimeState, RuntimeStateError


@pytest.fixture
def paths(tmp_path):
    return BrowserPaths(home=tmp_path / "agent-data", browser="chrome")


@pytest.fixture
def state():
    return RuntimeState(
        instance_id="1" * 32, pid=12345, port=42345, token="private_token_" + "x" * 40,
        browser="chrome", headless=False, executable=None, started_at=1800000000.0,
    )


def raw_state(paths, data):
    runtime.prepare_runtime(paths)
    target = runtime.state_path(paths)
    target.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
    if os.name != "nt":
        target.chmod(0o600)


def running(state):
    return {
        "state": "running", "running": True, "browser": state.browser,
        "pid": state.pid, "instance_id": state.instance_id,
        "headless": state.headless, "profile": "agent-profile", "tabs": 1,
    }


def test_read_and_remove_absent_metadata_do_not_create_directories(paths):
    assert runtime.load_state(paths) is None
    runtime.remove_state(paths, "1" * 32)
    assert client.status(paths) == {"state": "stopped", "running": False, "browser": "chrome"}
    assert not paths.home.exists()


def test_private_roundtrip_hides_bearer_token(paths, state):
    runtime.write_state(paths, state)
    assert runtime.load_state(paths) == state
    assert state.token not in repr(state)
    assert runtime.state_path(paths) == paths.home / "runtime" / "chrome" / "daemon.json"
    if os.name != "nt":
        assert stat.S_IMODE(runtime.runtime_dir(paths).stat().st_mode) == 0o700
        assert stat.S_IMODE(runtime.state_path(paths).stat().st_mode) == 0o600


@pytest.mark.parametrize(("field", "value"), [
    ("port", 0), ("port", 65536), ("port", True), ("port", "1234"),
    ("pid", False), ("pid", -1), ("pid", 2**32), ("browser", "brave"),
    ("browser", "http://example.test"), ("headless", 1),
    ("instance_id", "not-an-instance"), ("token", "short"),
    ("token", "\u00e9" * 40), ("token", "a" * 31 + "\n"),
    ("executable", []), ("executable", "bad\0path"),
    ("started_at", True), ("started_at", float("inf")),
    ("started_at", float("nan")), ("started_at", -1),
    ("started_at", 10**500),
])
def test_invalid_state_is_rejected_without_echoing_secrets(paths, state, field, value):
    raw_state(paths, {**asdict(state), field: value})
    with pytest.raises(RuntimeStateError) as error:
        runtime.load_state(paths)
    assert state.token not in str(error.value)
    assert client.status(paths)["state"] == "invalid"
    assert runtime.state_path(paths).exists()


@pytest.mark.parametrize("data", [b"{", b"[]", b"{}", b"x" * 8193])
def test_corrupt_or_oversized_state_stays_visible_as_invalid(paths, data):
    raw_state(paths, data)
    assert client.status(paths) == {"state": "invalid", "running": None, "browser": "chrome"}
    assert runtime.state_path(paths).read_bytes() == data


def test_unknown_and_duplicate_metadata_fields_are_rejected(paths, state):
    raw_state(paths, {**asdict(state), "host": "remote.example"})
    with pytest.raises(RuntimeStateError):
        runtime.load_state(paths)
    encoded = json.dumps(asdict(state))
    raw_state(paths, (encoded[:-1] + ', "port": 1234}').encode())
    with pytest.raises(RuntimeStateError):
        runtime.load_state(paths)


def test_old_owner_cannot_remove_or_overwrite_a_new_instance(paths, state):
    runtime.write_state(paths, state)
    replacement = replace(state, instance_id="2" * 32, token="z" * 40)
    runtime.remove_state(paths, replacement.instance_id)
    assert runtime.load_state(paths) == state
    with pytest.raises(RuntimeStateError):
        runtime.write_state(paths, replacement)
    assert runtime.load_state(paths) == state
    runtime.remove_state(paths, state.instance_id)
    runtime.write_state(paths, replacement)
    runtime.remove_state(paths, state.instance_id)
    assert runtime.load_state(paths) == replacement


def test_failed_atomic_replace_preserves_complete_previous_state(paths, state, monkeypatch):
    runtime.write_state(paths, state)

    def fail_replace(*args):
        raise OSError("sensitive internal error")

    monkeypatch.setattr(runtime.os, "replace", fail_replace)
    with pytest.raises(RuntimeStateError, match="Cannot publish"):
        runtime.write_state(paths, replace(state, port=12346))
    assert runtime.load_state(paths) == state
    assert not list(runtime.runtime_dir(paths).glob(".daemon-*"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission semantics")
def test_read_rejects_world_readable_state_without_changing_it(paths, state):
    runtime.write_state(paths, state)
    runtime.state_path(paths).chmod(0o644)
    with pytest.raises(RuntimeStateError, match="not private"):
        runtime.load_state(paths)
    assert stat.S_IMODE(runtime.state_path(paths).stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="Unprivileged Windows symlinks are not guaranteed")
def test_runtime_symlinks_are_never_followed(paths, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    paths.home.mkdir()
    (paths.home / "runtime").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeStateError, match="links"):
        runtime.prepare_runtime(paths)
    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL failure must fail closed")
def test_windows_acl_failure_does_not_publish_token(paths, state, monkeypatch):
    def fail_security(*args, **kwargs):
        raise RuntimeStateError("Cannot establish private daemon runtime permissions.")

    monkeypatch.setattr(runtime, "_windows_security", fail_security)
    with pytest.raises(RuntimeStateError):
        runtime.write_state(paths, state)
    assert not runtime.state_path(paths).exists()


def test_status_does_not_remove_unreachable_state(paths, state, monkeypatch):
    runtime.write_state(paths, state)

    def unavailable(*args, **kwargs):
        raise BrowserError("unreachable")

    monkeypatch.setattr(client, "_rpc", unavailable)
    assert client.status(paths) == {"state": "unresponsive", "running": None, "browser": "chrome"}
    assert runtime.load_state(paths) == state


def test_missing_executable_does_not_create_app_data(paths):
    with pytest.raises(BrowserError, match="does not exist"):
        client.start(paths, executable=paths.home / "missing-browser")
    assert not paths.home.exists()


@pytest.mark.parametrize("corrupt", [False, True])
def test_unreachable_or_corrupt_state_cannot_displace_profile_owner(paths, state, monkeypatch, corrupt):
    runtime.write_state(paths, state)
    if corrupt:
        runtime.state_path(paths).write_bytes(b"{")

    def unavailable(*args, **kwargs):
        raise BrowserError("unreachable")

    def forbidden_spawn(*args, **kwargs):
        pytest.fail("must not launch a second profile owner")

    def forbidden_signal(*args, **kwargs):
        pytest.fail("must not signal a PID from runtime metadata")

    monkeypatch.setattr(client, "_rpc", unavailable)
    monkeypatch.setattr(client, "_spawn", forbidden_spawn)
    monkeypatch.setattr(os, "kill", forbidden_signal)
    with paths.lease():
        with pytest.raises(BrowserError, match="already in use"):
            client.start(paths)
        with pytest.raises(BrowserError, match="already in use"):
            client.stop(paths)
        assert runtime.state_path(paths).exists()


def test_unpublished_profile_owner_is_not_treated_as_stopped_or_restarted(paths, monkeypatch):
    def forbidden_spawn(*args, **kwargs):
        pytest.fail("an unpublished profile owner must not be displaced")

    monkeypatch.setattr(client, "_spawn", forbidden_spawn)
    with paths.lease():
        with pytest.raises(BrowserError, match="already in use"):
            client.start(paths)
        with pytest.raises(BrowserError, match="already in use"):
            client.stop(paths)
    assert runtime.load_state(paths) is None


@pytest.mark.parametrize("corrupt", [False, True])
def test_stop_cleans_only_free_stale_profile_without_signaling_pid(paths, state, monkeypatch, corrupt):
    runtime.write_state(paths, state)
    if corrupt:
        runtime.state_path(paths).write_bytes(b"{")

    def unavailable(*args, **kwargs):
        raise BrowserError("unreachable")

    def forbidden_signal(*args, **kwargs):
        pytest.fail("stale metadata is never authority to signal a process")

    monkeypatch.setattr(client, "_rpc", unavailable)
    monkeypatch.setattr(os, "kill", forbidden_signal)
    assert client.stop(paths) == {"event": "already_stopped", "running": False, "browser": "chrome"}
    assert runtime.load_state(paths) is None
    with paths.lease():
        pass


def ready_line(state):
    return (json.dumps({
        "ready": True, "instance_id": state.instance_id, "pid": state.pid,
    }) + "\n").encode()


class ReadyChild:
    def __init__(self, pid, line=b""):
        self.pid = pid
        self.stdout = io.BytesIO(line)
        self.terminated = False
        self.waited = False

    def poll(self):
        return 1 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        self.waited = True
        return 1


def test_concurrent_starts_launch_once_and_accept_existing_mode(paths, state, monkeypatch):
    launches = []
    desired = replace(state, headless=True)

    def spawn(*args):
        # Windows venv launchers may have a different PID from their worker.
        child = ReadyChild(desired.pid + 1, ready_line(desired))
        launches.append(child)
        runtime.write_state(paths, desired)
        return child

    monkeypatch.setattr(client, "_spawn", spawn)
    monkeypatch.setattr(client, "_rpc", lambda current, *args, **kwargs: running(current))
    # The fake child represents only readiness/RPC, not a fake browser session.
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(client.start, paths, headless=True) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert sorted(result["event"] for result in results) == ["already_running", "started"]
    assert len(launches) == 1
    assert launches[0].stdout.closed
    assert not launches[0].terminated
    assert client.start(paths)["headless"] is True
    with pytest.raises(BrowserError, match="different display mode"):
        client.start(paths, headless=False)


def test_explicit_executable_conflict_requires_stop(paths, state, tmp_path, monkeypatch):
    executable = tmp_path / "browser"
    executable.touch()
    runtime.write_state(paths, state)
    monkeypatch.setattr(client, "_rpc", lambda current, *args, **kwargs: running(current))
    with pytest.raises(BrowserError, match="different executable"):
        client.start(paths, executable=executable)
    assert runtime.load_state(paths) == state


def test_free_stale_state_is_replaced_only_after_profile_probe(paths, state, monkeypatch):
    runtime.write_state(paths, state)
    fresh = replace(state, instance_id="2" * 32, pid=23456)

    def rpc(current, *args, **kwargs):
        if current.instance_id == state.instance_id:
            raise BrowserError("unreachable")
        return running(current)

    def spawn(*args):
        assert runtime.load_state(paths) is None
        with paths.lease():
            runtime.write_state(paths, fresh)
        return ReadyChild(fresh.pid + 1, ready_line(fresh))

    monkeypatch.setattr(client, "_rpc", rpc)
    monkeypatch.setattr(client, "_spawn", spawn)
    result = client.start(paths)
    assert result["event"] == "started"
    assert result["instance_id"] == fresh.instance_id


@pytest.mark.parametrize("line", [b"", b"not json\n", b'{"ready":false,"error":"SECRET"}\n', b"x" * 1025])
def test_failed_readiness_terminates_and_reaps_only_own_child(paths, line, monkeypatch):
    child = ReadyChild(999, line)
    monkeypatch.setattr(client, "_spawn", lambda *args: child)
    with pytest.raises(BrowserError) as error:
        client.start(paths)
    assert "SECRET" not in str(error.value)
    assert child.terminated and child.waited and child.stdout.closed


def test_readiness_wait_is_bounded_and_reaps_child(paths, monkeypatch):
    release = threading.Event()

    class BlockedChild(ReadyChild):
        def __init__(self):
            super().__init__(999)
            self.stdout = self
            self.closed = False

        def readline(self, maximum):
            release.wait(timeout=5)
            return b""

        def terminate(self):
            super().terminate()
            release.set()

        def close(self):
            self.closed = True

    child = BlockedChild()
    monkeypatch.setattr(client, "_spawn", lambda *args: child)
    monkeypatch.setattr(client, "_READY_TIMEOUT", 0.01)
    with pytest.raises(BrowserError, match="in time"):
        client.start(paths)
    assert child.terminated and child.waited and child.closed


def test_spawn_is_detached_and_does_not_put_token_on_argv(paths, state, monkeypatch):
    captured = {}
    marker = object()

    def popen(command, **kwargs):
        captured.update(command=command, **kwargs)
        return marker

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert client._spawn(paths, False, None) is marker
    assert state.token not in repr(captured)
    assert captured["stdin"] == subprocess.DEVNULL
    assert captured["stderr"] == subprocess.DEVNULL
    assert captured["stdout"] == subprocess.PIPE
    assert captured["close_fds"] is True
    if os.name == "nt":
        flags = captured["creationflags"]
        assert flags & subprocess.CREATE_NO_WINDOW
        assert flags & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert captured["start_new_session"] is True


def test_stop_never_claims_success_before_profile_is_released(paths, state, monkeypatch):
    runtime.write_state(paths, state)

    def rpc(*args, **kwargs):
        runtime.remove_state(paths, state.instance_id)
        return {"event": "stopped", "running": False, "browser": "chrome"}

    monkeypatch.setattr(client, "_rpc", rpc)
    with paths.lease():
        with pytest.raises(BrowserError, match="already in use"):
            client.stop(paths)


def test_stop_returns_after_metadata_cleanup_and_profile_release(paths, state, monkeypatch):
    runtime.write_state(paths, state)

    def rpc(*args, **kwargs):
        with paths.lease():
            runtime.remove_state(paths, state.instance_id)
        return {"event": "stopped", "running": False, "browser": "chrome"}

    monkeypatch.setattr(client, "_rpc", rpc)
    assert client.stop(paths) == {"event": "stopped", "running": False, "browser": "chrome"}
    assert runtime.load_state(paths) is None
    with paths.lease():
        pass
    assert client.stop(paths)["event"] == "already_stopped"


def test_stop_never_deletes_replacement_metadata(paths, state, monkeypatch):
    runtime.write_state(paths, state)
    newer = replace(state, instance_id="2" * 32)

    def rpc(*args, **kwargs):
        runtime.remove_state(paths, state.instance_id)
        runtime.write_state(paths, newer)
        return {"event": "stopped", "running": False, "browser": "chrome"}

    monkeypatch.setattr(client, "_rpc", rpc)
    with pytest.raises(BrowserError, match="not finished"):
        client.stop(paths)
    assert runtime.load_state(paths) == newer


@contextmanager
def rpc_server(body, *, response_status=200):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(response_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()
    try:
        yield server.server_port, received
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_real_http_transport_uses_only_loopback_auth_and_no_proxy(paths, state, monkeypatch):
    body = json.dumps({"ok": True, "result": {"tabs": []}}).encode()
    monkeypatch.setenv("HTTP_PROXY", "http://invalid.invalid:1")
    monkeypatch.setenv("ALL_PROXY", "http://invalid.invalid:1")
    with rpc_server(body) as (port, received):
        local = replace(state, port=port)
        runtime.write_state(paths, local)
        assert client.request(paths, "tabs") == {"tabs": []}
    target, headers, payload = received[0]
    assert target == "/rpc"
    assert headers["Host"] == f"127.0.0.1:{port}"
    assert headers["Authorization"] == f"Bearer {state.token}"
    assert "Origin" not in headers
    assert payload == {"version": 1, "instance_id": state.instance_id, "operation": "tabs", "params": {}}
    assert state.token not in json.dumps(payload)


@pytest.mark.parametrize("body", [b"x" * 65537, b"not json", b"[]", b'{"ok":true,"result":[]}'])
def test_invalid_http_responses_are_bounded_and_safe(paths, state, body):
    with rpc_server(body) as (port, _):
        runtime.write_state(paths, replace(state, port=port))
        with pytest.raises(BrowserError) as error:
            client.request(paths, "tabs")
    assert state.token not in str(error.value)
    assert "not json" not in str(error.value)


def test_remote_error_messages_are_never_reflected(paths, state):
    secret = "SECRET https://user:password@example.test/?token=private"
    body = json.dumps({"ok": False, "error": {"code": "unexpected", "message": secret}}).encode()
    with rpc_server(body, response_status=503) as (port, _):
        runtime.write_state(paths, replace(state, port=port))
        with pytest.raises(BrowserError) as error:
            client.request(paths, "tabs")
    assert secret not in str(error.value)
    assert "password" not in str(error.value)


def test_request_requires_existing_daemon_and_does_not_create_state(paths):
    with pytest.raises(BrowserError, match="use start first"):
        client.request(paths, "tabs")
    assert not paths.home.exists()
