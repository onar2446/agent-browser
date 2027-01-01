"""Real detached CLI processes sharing one Brave profile and authenticated daemon."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

from patchright.async_api import Error
import pytest

from agent_browser.browser import browser_session
from agent_browser.config import BrowserError, BrowserPaths, browser_executable
from agent_browser.daemon import DaemonService, RpcError
from agent_browser.runtime import RuntimeState, load_state, state_path, write_state


def cli(home, *arguments):
    return subprocess.run(
        [sys.executable, "-m", "agent_browser", *arguments, "--browser", "brave"],
        env=dict(os.environ, AGENT_BROWSER_HOME=str(home)),
        capture_output=True, text=True, timeout=55,
    )


def result_of(process):
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


@contextmanager
def local_site(block=None):
    observations = Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path)
            if path.path == "/wait" and block is not None:
                entered, release = block
                entered.set()
                release.wait(timeout=20)
            if path.path == "/observe":
                observations.put((
                    parse_qs(path.query).get("check", [""])[0],
                    self.headers["Host"].split(":")[0],
                    "agent_browser_test=active" in self.headers.get("Cookie", ""),
                    parse_qs(path.query).get("storage", [""])[0],
                ))
                body = b"ok"
            else:
                script = ""
                if path.path == "/login":
                    script = "localStorage.setItem('agent-browser-test', location.hostname);"
                elif path.path == "/account":
                    script = (
                        "fetch('/observe?check=' + encodeURIComponent("
                        "new URLSearchParams(location.search).get('check') || '')"
                        " + '&storage=' + encodeURIComponent("
                        "localStorage.getItem('agent-browser-test') || 'missing'));"
                    )
                body = (
                    "<!doctype html><html><meta charset='utf-8'>"
                    "<title>Local daemon session test</title><body>"
                    "<h1>Agent Browser local test</h1>"
                    f"<script>{script}</script></body></html>"
                ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if path.path == "/login":
                self.send_header(
                    "Set-Cookie", "agent_browser_test=active; Max-Age=3600; Path=/; SameSite=Lax"
                )
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_port, observations
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def check_account(home, origin, observations):
    check = uuid4().hex
    result_of(cli(home, "open", origin + "/account?check=" + check))
    deadline = time.monotonic() + 5
    while True:
        tag, host, cookie_present, storage = observations.get(
            timeout=max(0.01, deadline - time.monotonic())
        )
        if tag == check:
            assert host == urlsplit(origin).hostname
            assert cookie_present and storage == host
            return
        if time.monotonic() >= deadline:
            pytest.fail("No matching account observation arrived after reopening the profile.")


@pytest.fixture(scope="module")
def shared_daemon(tmp_path_factory):
    try:
        browser_executable("brave")
    except BrowserError:
        pytest.skip("Installed Brave is required for daemon integration.")
    home = tmp_path_factory.mktemp("daemon-shared")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            starts = list(pool.map(lambda _: cli(home, "start", "--headless"), range(2)))
        yield home, [result_of(process) for process in starts]
    finally:
        stopped = cli(home, "stop")
        assert stopped.returncode == 0, stopped.stderr


@pytest.fixture
def title_service(tmp_path):
    page = Mock(
        url="https://example.invalid/document?private=value#fragment",
        is_closed=Mock(return_value=False), goto=AsyncMock(), title=AsyncMock(), close=AsyncMock(),
    )
    context = Mock(pages=[page])
    paths = BrowserPaths(tmp_path / "agent-data", "brave")
    state = RuntimeState(
        instance_id=uuid4().hex, pid=os.getpid(), port=1, token="a" * 43,
        browser="brave", headless=True, executable="unused-browser", started_at=time.time(),
    )
    service = DaemonService(paths, state, context, AsyncMock())
    service._secrets_loaded = True
    return service, page


@pytest.mark.parametrize("operation", ["open", "tabs"])
@pytest.mark.parametrize(("title", "expected"), [
    ("Public browser title", "Public browser title"),
    ("عنوان الصفحة — 日本語 🦊", "عنوان الصفحة — 日本語 🦊"),
    ("", ""),
    ("x" * 512, "x" * 512),
    ("x" * 600, "x" * 512),
    ("x" * 511 + "🦊尾", "x" * 511 + "🦊"),
    ("Private SYNTHETIC_TITLE_SECRET", "Private [REDACTED]"),
    ("Contact person@example.invalid", "Contact [REDACTED]"),
    ("x" * 505 + "SYNTHETIC_TITLE_SECRET", ("x" * 505 + "[REDACTED]")[:512]),
])
def test_open_and_tabs_return_bounded_redacted_document_titles(title_service, operation, title, expected):
    service, page = title_service
    page.title.return_value = title
    service.redactor.add("SYNTHETIC_TITLE_SECRET")
    tab_id = next(iter(service._pages))
    params = {"url": page.url, "tab": tab_id} if operation == "open" else {}
    result = asyncio.run(service.dispatch(operation, params))
    entry = result if operation == "open" else result["tabs"][0]
    assert entry["title"] == expected
    assert entry["url"] == "https://example.invalid/document"
    page.title.assert_awaited_once_with()


@pytest.mark.parametrize("operation", ["open", "tabs"])
def test_sensitive_open_and_tabs_do_not_read_document_titles(title_service, operation):
    service, page = title_service
    service._sensitive = True
    page.title.side_effect = AssertionError("Sensitive document title must not be read")
    params = {"url": page.url, "tab": next(iter(service._pages))} if operation == "open" else {}
    result = asyncio.run(service.dispatch(operation, params))
    entry = result if operation == "open" else result["tabs"][0]
    assert entry["title"] == "[redacted]"
    page.title.assert_not_called()


@pytest.mark.parametrize("operation", ["open", "tabs"])
def test_titles_are_hidden_if_context_becomes_sensitive_during_read(title_service, operation):
    service, page = title_service

    async def sensitive_title():
        service._sensitive = True
        return "SYNTHETIC_PRIVATE_TITLE"

    page.title.side_effect = sensitive_title
    params = {"url": page.url, "tab": next(iter(service._pages))} if operation == "open" else {}
    result = asyncio.run(service.dispatch(operation, params))
    entry = result if operation == "open" else result["tabs"][0]
    assert entry["title"] == "[redacted]"


def test_tabs_hide_earlier_titles_if_context_becomes_sensitive_during_later_read(title_service):
    service, first = title_service
    first.title.return_value = "Earlier private title"
    second = Mock(url="about:blank", is_closed=Mock(return_value=False), title=AsyncMock())
    service._register_page(second)

    async def sensitive_title():
        service._sensitive = True
        return "Later private title"

    second.title.side_effect = sensitive_title
    result = asyncio.run(service.dispatch("tabs", {}))
    assert [tab["title"] for tab in result["tabs"]] == ["[redacted]", "[redacted]"]


@pytest.mark.parametrize("operation", ["open", "tabs"])
@pytest.mark.parametrize("exception", [Error("SYNTHETIC_PRIVATE_TITLE_FAILURE"), TimeoutError()])
def test_title_read_failure_uses_existing_safe_errors(title_service, operation, exception):
    service, page = title_service
    page.title.side_effect = exception
    params = {"url": page.url, "tab": next(iter(service._pages))} if operation == "open" else {}
    error_type = RpcError if operation == "open" else BrowserError
    with pytest.raises(error_type) as caught:
        asyncio.run(service.dispatch(operation, params))
    assert "SYNTHETIC_PRIVATE_TITLE_FAILURE" not in str(caught.value)
    if operation == "open":
        assert caught.value.code == "navigation_failed"
    else:
        assert "Refresh tabs and retry" in str(caught.value)


def test_new_tab_is_closed_when_document_title_read_fails(title_service):
    service, page = title_service
    service._pages.clear()
    service._page_ids.clear()
    service.context.new_page = AsyncMock(return_value=page)
    page.title.side_effect = Error("SYNTHETIC_PRIVATE_TITLE_FAILURE")
    with pytest.raises(RpcError) as caught:
        asyncio.run(service.dispatch("open", {"url": page.url}))
    assert caught.value.code == "navigation_failed"
    page.close.assert_awaited_once_with()


def test_tabs_title_reads_tolerate_registry_changes_during_await(title_service):
    service, first = title_service
    second = Mock(url="about:blank", is_closed=Mock(return_value=False), title=AsyncMock(return_value="Second"))
    third = Mock(url="about:blank", is_closed=Mock(return_value=False), title=AsyncMock(return_value="Third"))
    second_id = service._register_page(second)
    first_id = next(iter(service._pages))

    async def change_registry():
        service._pages.pop(first_id)
        service._register_page(third)
        return "First"

    first.title.side_effect = change_registry
    result = asyncio.run(service.dispatch("tabs", {}))
    assert [(tab["id"], tab["title"]) for tab in result["tabs"]] == [
        (first_id, "First"), (second_id, "Second"),
    ]
    third.title.assert_not_called()


@pytest.mark.browser
def test_detached_clients_share_one_instance_and_navigate_stable_tabs(shared_daemon):
    home, starts = shared_daemon
    assert {item["event"] for item in starts} == {"started", "already_running"}
    assert len({item["pid"] for item in starts}) == 1
    instance = starts[0]["instance_id"]
    pid = starts[0]["pid"]
    with local_site() as (port, _):
        urls = [f"http://127.0.0.1:{port}/one", f"http://127.0.0.1:{port}/two"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            opened = list(pool.map(lambda url: result_of(cli(home, "open", url)), urls))
        assert {item["instance_id"] for item in opened} == {instance}
        assert {item["title"] for item in opened} == {"Local daemon session test"}
        assert len({item["tab_id"] for item in opened}) == 2
        tabs = result_of(cli(home, "tabs"))
        by_id = {tab["id"]: tab["url"] for tab in tabs["tabs"]}
        for item, url in zip(opened, urls):
            assert by_id[item["tab_id"]] == url
            assert next(tab for tab in tabs["tabs"] if tab["id"] == item["tab_id"])["title"] == item["title"]
        navigated = result_of(cli(
            home, "open", f"http://127.0.0.1:{port}/changed?token=not-for-output#private",
            "--tab", opened[0]["tab_id"],
        ))
        assert navigated["tab_id"] == opened[0]["tab_id"]
        assert navigated["url"] == f"http://127.0.0.1:{port}/changed"
    current = result_of(cli(home, "status"))
    assert current["state"] == "running"
    assert current["pid"] == pid
    assert current["instance_id"] == instance
    state = load_state(BrowserPaths(home, "brave"))
    assert state is not None
    for payload in (*starts, *opened, tabs, navigated, current):
        assert state.token not in json.dumps(payload)
    with pytest.raises(BrowserError, match="already in use"):
        with BrowserPaths(home, "brave").lease():
            pytest.fail("The daemon did not hold the profile lock.")


@pytest.mark.browser
def test_conflicting_mode_and_failed_navigation_do_not_replace_or_poison_daemon(shared_daemon):
    home, starts = shared_daemon
    conflict = cli(home, "start", "--headed")
    assert conflict.returncode == 1
    assert "error" in json.loads(conflict.stderr)
    before = result_of(cli(home, "tabs"))
    with local_site() as (closed_port, _):
        pass
    failed = cli(home, "open", f"http://127.0.0.1:{closed_port}/")
    assert failed.returncode == 1
    assert failed.stdout == ""
    assert "navigation" in json.loads(failed.stderr)["error"].lower()
    after = result_of(cli(home, "tabs"))
    assert {tab["id"] for tab in after["tabs"]} == {tab["id"] for tab in before["tabs"]}
    unknown = cli(home, "open", "about:blank", "--tab", "does-not-exist")
    assert unknown.returncode == 1
    assert "error" in json.loads(unknown.stderr)
    assert result_of(cli(home, "status"))["instance_id"] == starts[0]["instance_id"]


@pytest.mark.browser
def test_status_remains_responsive_during_navigation_and_ignores_proxy_env(shared_daemon, monkeypatch):
    home, starts = shared_daemon
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with local_site((entered, release)) as (port, _), ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(cli, home, "open", f"http://127.0.0.1:{port}/wait")
        try:
            assert entered.wait(timeout=5), "Navigation never reached the local test server."
            current = result_of(cli(home, "status"))
            assert current["instance_id"] == starts[0]["instance_id"]
            assert current["running"] is True
            assert not pending.done(), "Navigation finished before the server released the response."
            busy = cli(home, "open", "about:blank")
            assert busy.returncode == 1
            assert busy.stdout == ""
            assert "busy" in json.loads(busy.stderr)["error"].lower()
            assert not pending.done(), "The first navigation did not remain active during queue rejection."
        finally:
            release.set()
        assert result_of(pending.result())["event"] == "opened"


@pytest.mark.browser
def test_browser_closure_cleans_state_and_releases_the_profile(tmp_path):
    try:
        executable = browser_executable("brave")
    except BrowserError:
        pytest.skip("Installed Brave is required for daemon integration.")
    paths = BrowserPaths(tmp_path / "agent-data", "brave")

    async def exercise():
        session = browser_session(paths, executable=executable, headless=True)
        context = await session.__aenter__()
        state = RuntimeState(
            instance_id=uuid4().hex, pid=os.getpid(), port=1, token="a" * 43,
            browser="brave", headless=True, executable=str(executable), started_at=time.time(),
        )

        async def close_session():
            await session.__aexit__(None, None, None)

        service = DaemonService(paths, state, context, close_session)
        try:
            write_state(paths, state)
            assert context.browser is not None
            await context.browser.close()
            await asyncio.wait_for(service.closed.wait(), timeout=5)
            assert not state_path(paths).exists()
            assert await service.dispatch("stop", {}) == {
                "event": "stopped", "running": False, "browser": "brave",
            }
        finally:
            await service.request_shutdown()

    asyncio.run(exercise())
    assert result_of(cli(paths.home, "status"))["state"] == "stopped"
    with paths.lease():
        blocked = cli(paths.home, "start", "--headless")
        assert blocked.returncode == 1


@pytest.mark.browser
def test_graceful_stop_and_restart_preserve_two_origins_and_release_profile(tmp_path):
    try:
        browser_executable("brave")
    except BrowserError:
        pytest.skip("Installed Brave is required for daemon integration.")
    home = tmp_path / "agent-data"
    paths = BrowserPaths(home, "brave")
    try:
        first = result_of(cli(home, "start", "--headless"))
        with local_site() as (port, observations):
            origins = [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
            for origin in origins:
                result_of(cli(home, "open", origin + "/login"))
                check_account(home, origin, observations)
            with ThreadPoolExecutor(max_workers=2) as pool:
                stopped = list(pool.map(lambda _: result_of(cli(home, "stop")), range(2)))
            assert {item["event"] for item in stopped} == {"stopped", "already_stopped"}
            assert not state_path(paths).exists()
            assert result_of(cli(home, "status"))["state"] == "stopped"
            # Acquiring the real profile lease proves stop waits for browser shutdown.
            with paths.lease():
                blocked = cli(home, "start", "--headless")
                assert blocked.returncode == 1
                assert "error" in json.loads(blocked.stderr)
            second = result_of(cli(home, "start", "--headless"))
            assert second["instance_id"] != first["instance_id"]
            assert second["pid"] != first["pid"]
            for origin in origins:
                check_account(home, origin, observations)
    finally:
        stopped = cli(home, "stop")
        assert stopped.returncode == 0, stopped.stderr
    assert result_of(cli(home, "stop"))["event"] == "already_stopped"
    assert not state_path(paths).exists()
