"""Local real-Brave coverage of actions and their output/security boundaries."""

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from agent_browser.actions import BrowserActions
from agent_browser.browser import browser_session
from agent_browser.config import BrowserError, BrowserPaths, browser_executable
from agent_browser.redaction import Redactor


_HTML = b"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Local action test</title>
<style>body {font:16px sans-serif} input,textarea,[contenteditable] {display:block;width:240px;height:36px}</style>
<h1>Local browser actions</h1>
<button id="click" onclick="document.querySelector('#status').textContent='Clicked'">Click me</button>
<p id="status">Ready</p><input id="ordinary" aria-label="Ordinary field">
<input id="password" type="password" value="INPUT_PASSWORD_MARKER" placeholder="password@example.test">
<input id="email" type="email" value="INPUT_EMAIL_MARKER" aria-label="email@example.test">
<input id="username" autocomplete="username"><input id="current" autocomplete="current-password">
<input id="new" autocomplete="new-password"><input id="auto-email" autocomplete="email">
<textarea id="notes">TEXTAREA_MARKER</textarea><div id="editor" contenteditable="true">EDITABLE_MARKER</div>
<p id="ancestor">Public ancestor <span contenteditable="true">NESTED_EDITABLE_MARKER</span></p>
<div hidden><button id="hidden">HIDDEN_MARKER</button></div>
<p>Visible sentence <span hidden>HIDDEN_DESCENDANT_MARKER</span></p>
<p style="opacity:0">TRANSPARENT_MARKER</p>
<label><input id="checked" type="checkbox">Agree</label>
<select id="choice" multiple><option value="one">One</option><option value="two">Two</option></select>
<input id="upload" type="file" multiple><a id="download" href="/download">Download local bytes</a>
<a id="next" href="/second">Second page</a><button class="duplicate">First</button><button class="duplicate">Second</button>
<p id="redact-me">SYNTHETIC_OUTPUT_SECRET</p>
</html>"""
_DOWNLOAD = b"Agent Browser synthetic download\x00\xff\n"


@contextmanager
def action_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/download":
                body = _DOWNLOAD
                content_type = "application/octet-stream"
                disposition = 'attachment; filename="untrusted-site-name.exe"'
            elif self.path == "/second":
                body = b"<!doctype html><h1>Second page</h1>"
                content_type = "text/html; charset=utf-8"
                disposition = None
            else:
                body = _HTML
                content_type = "text/html; charset=utf-8"
                disposition = None
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.fixture
def brave_executable():
    try:
        return browser_executable("brave")
    except BrowserError:
        pytest.skip("Real browser action tests require an installed Brave browser.")


def make_actions(tmp_path, *, sensitive=False):
    return BrowserActions(
        BrowserPaths(tmp_path / "agent-data", "brave"), None,
        redact=lambda value: value, sensitive=lambda: sensitive,
    )


@pytest.mark.parametrize(("operation", "params"), [
    ("evaluate", {"expression": "document.cookie"}),
    ("click", {"selector": ""}),
    ("click", {"selector": "x" * 2001}),
    ("click", {"selector": "#x", "button": "auxiliary"}),
    ("click", {"selector": "#x", "timeout": 0}),
    ("fill", {"selector": "#x", "text": "secret_0123456789"}),
    ("fill", {"selector": "#x", "text": "prefix secret_0123456789 suffix"}),
    ("fill", {"selector": "#x", "text": "x" * 65537}),
    ("fill", {"selector": "#x", "text": "bad\x00text"}),
    ("press", {"selector": "#x", "key": "arbitrary-password-text"}),
    ("press", {"selector": "#x", "key": "ControlOrMeta+V"}),
    ("press", {"selector": "#x", "key": ["Enter"]}),
    ("select", {"selector": "#x", "values": "not-a-list"}),
    ("select", {"selector": "#x", "values": ["x"] * 101}),
    ("select", {"selector": "#x", "values": [False]}),
    ("check", {"selector": "#x", "checked": 1}),
    ("wait", {"selector": "#x", "state": "enabled"}),
    ("wait", {"selector": "#x", "state": "visible", "timeout": 0}),
    ("wait", {"selector": "#x", "state": "visible", "timeout": 30001}),
    ("wait", {"selector": "#x", "state": "visible", "timeout": True}),
    ("screenshot", {"full_page": "yes"}),
    ("snapshot", {"script": "document.body.innerText"}),
    ("file.upload", {"selector": "#x", "paths": []}),
    ("file.upload", {"selector": "#x", "paths": ["x"] * 11}),
    ("file.upload", {"selector": "#x", "paths": [None]}),
    ("file.download", {"selector": "#x", "path": "arbitrary.exe"}),
])
def test_rejects_unsafe_or_unbounded_parameters_before_browser_access(tmp_path, operation, params):
    with pytest.raises(BrowserError):
        asyncio.run(make_actions(tmp_path).execute(operation, params, None))


@pytest.mark.parametrize("operation", ["snapshot", "screenshot"])
def test_sensitive_context_requires_human_browser_ui(tmp_path, operation):
    page = Mock(title=AsyncMock(), evaluate=AsyncMock())
    with pytest.raises(BrowserError, match="Use the browser UI"):
        asyncio.run(make_actions(tmp_path, sensitive=True).execute(operation, {}, page))
    page.title.assert_not_called()
    page.evaluate.assert_not_called()
    assert not (tmp_path / "agent-data" / "artifacts").exists()


@pytest.mark.parametrize(("title", "expected"), [
    ("Public document title", "Public document title"),
    ("عنوان الصفحة — 日本語 🦊", "عنوان الصفحة — 日本語 🦊"),
    ("", ""),
    ("x" * 512, "x" * 512),
    ("x" * 600, "x" * 512),
    ("x" * 511 + "🦊尾", "x" * 511 + "🦊"),
    ("Private SYNTHETIC_TITLE_SECRET", "Private [REDACTED]"),
    ("Contact person@example.invalid", "Contact [REDACTED]"),
    ("x" * 505 + "SYNTHETIC_TITLE_SECRET", ("x" * 505 + "[REDACTED]")[:512]),
])
def test_snapshot_returns_bounded_redacted_document_title(tmp_path, title, expected):
    redactor = Redactor()
    redactor.add("SYNTHETIC_TITLE_SECRET")
    actions = BrowserActions(
        BrowserPaths(tmp_path / "agent-data", "brave"), None,
        redact=redactor.redact, sensitive=lambda: False,
    )
    page = Mock(title=AsyncMock(return_value=title), evaluate=AsyncMock(return_value={"elements": []}))
    result = asyncio.run(actions.execute("snapshot", {}, page))
    assert result == {"elements": [], "title": expected}
    page.title.assert_awaited_once_with()


def test_snapshot_title_failure_uses_safe_action_error(tmp_path):
    page = Mock(
        title=AsyncMock(side_effect=RuntimeError("SYNTHETIC_PRIVATE_TITLE_DETAILS")),
        evaluate=AsyncMock(return_value={"elements": []}),
    )
    with pytest.raises(BrowserError, match="Browser action failed") as caught:
        asyncio.run(make_actions(tmp_path).execute("snapshot", {}, page))
    assert "SYNTHETIC_PRIVATE_TITLE_DETAILS" not in str(caught.value)


@pytest.mark.parametrize("operation", ["snapshot", "screenshot"])
def test_unexpected_action_exception_fails_closed_without_exposing_details(tmp_path, operation):
    def unavailable_policy():
        raise LookupError("SYNTHETIC_PRIVATE_BACKEND_DETAILS")

    actions = BrowserActions(
        BrowserPaths(tmp_path / "agent-data", "brave"), None,
        redact=lambda value: value, sensitive=unavailable_policy,
    )
    with pytest.raises(BrowserError, match="Browser action failed") as caught:
        asyncio.run(actions.execute(operation, {}, None))
    assert "SYNTHETIC_PRIVATE_BACKEND_DETAILS" not in str(caught.value)
    assert not (tmp_path / "agent-data" / "artifacts").exists()


@pytest.mark.parametrize("kind", ["private", "missing", "directory"])
def test_upload_rejects_private_or_nonregular_files_without_echo(tmp_path, kind):
    actions = make_actions(tmp_path)
    if kind == "private":
        path = actions.paths.home / "vault" / "private-marker.txt"
        path.parent.mkdir(parents=True)
        path.write_text("never upload this", encoding="utf-8")
    elif kind == "directory":
        path = tmp_path / "directory-marker"
        path.mkdir()
    else:
        path = tmp_path / "missing-marker.txt"
    with pytest.raises(BrowserError) as caught:
        asyncio.run(actions.execute("file.upload", {"selector": "#upload", "paths": [str(path)]}, None))
    assert str(path) not in str(caught.value)
    assert path.name not in str(caught.value)


@pytest.mark.parametrize("direction", ["into-private", "out-of-private"])
def test_upload_rejects_private_paths_even_through_symlinks(tmp_path, direction):
    actions = make_actions(tmp_path)
    private = actions.paths.home / "profiles" / "private-data"
    private.parent.mkdir(parents=True)
    public = tmp_path / "public-looking.txt"
    target, link = (private, public) if direction == "into-private" else (public, private)
    target.write_text("synthetic bytes", encoding="utf-8")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Creating a symlink is not permitted for this test user.")
    with pytest.raises(BrowserError, match="outside Agent Browser"):
        asyncio.run(actions.execute("file.upload", {"selector": "#upload", "paths": [str(link)]}, None))


def test_screenshot_rejects_artifact_directory_link_without_writing_outside_home(tmp_path):
    actions = make_actions(tmp_path)
    actions.paths.home.mkdir()
    outside = tmp_path / "outside-artifacts"
    outside.mkdir()
    try:
        (actions.paths.home / "artifacts").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating a directory symlink is not permitted for this test user.")
    with pytest.raises(BrowserError):
        asyncio.run(actions.execute("screenshot", {}, None))
    assert list(outside.iterdir()) == []


@pytest.mark.browser
def test_real_browser_interactions_upload_download_navigation_and_close(tmp_path, brave_executable):
    paths = BrowserPaths(tmp_path / "agent-data", "brave")
    upload = tmp_path / "synthetic upload.txt"
    upload.write_text("local synthetic upload", encoding="utf-8")

    async def exercise(origin):
        async with browser_session(paths, executable=brave_executable, headless=True) as context:
            page = context.pages[0]
            await page.goto(origin)
            actions = BrowserActions(paths, context, redact=lambda value: value, sensitive=lambda: False)
            assert await actions.execute("click", {"selector": "#click"}, page) == {}
            assert await page.locator("#status").inner_text() == "Clicked"
            assert await actions.execute("fill", {"selector": "#ordinary", "text": "ordinary text"}, page) == {}
            assert await page.locator("#ordinary").input_value() == "ordinary text"
            await actions.execute("press", {"selector": "#ordinary", "key": "ControlOrMeta+A"}, page)
            await actions.execute("press", {"selector": "#ordinary", "key": "Backspace"}, page)
            assert await page.locator("#ordinary").input_value() == ""
            await actions.execute("select", {"selector": "#choice", "values": ["one", "two"]}, page)
            assert await page.locator("#choice").evaluate("e => Array.from(e.selectedOptions, o => o.value)") == ["one", "two"]
            await actions.execute("select", {"selector": "#choice", "values": []}, page)
            assert await page.locator("#choice").evaluate("e => e.selectedOptions.length") == 0
            for checked in (True, False):
                await actions.execute("check", {"selector": "#checked", "checked": checked}, page)
                assert await page.locator("#checked").is_checked() is checked
            for selector, state in [("#click", "visible"), ("#click", "attached"), ("#hidden", "hidden"), ("#absent", "detached")]:
                assert await actions.execute("wait", {"selector": selector, "state": state, "timeout": 1000}, page) == {}
            result = await actions.execute("file.upload", {"selector": "#upload", "paths": [str(upload)]}, page)
            assert result == {"count": 1}
            assert await page.locator("#upload").evaluate("e => e.files[0].text()") == "local synthetic upload"
            result = await actions.execute("file.download", {"selector": "#download"}, page)
            downloaded = Path(result["path"])
            assert downloaded.parent == paths.home / "downloads"
            assert downloaded.suffix == ".bin"
            assert len(downloaded.stem) == 32
            assert downloaded.read_bytes() == _DOWNLOAD
            assert "untrusted-site-name" not in json.dumps(result)
            await actions.execute("click", {"selector": "#next"}, page)
            await page.wait_for_url(origin + "/second")
            await actions.execute("back", {}, page)
            assert await page.locator("h1").inner_text() == "Local browser actions"
            await actions.execute("forward", {}, page)
            assert await page.locator("h1").inner_text() == "Second page"
            await page.locator("h1").evaluate("e => e.textContent = 'Changed locally'")
            await actions.execute("reload", {}, page)
            assert await page.locator("h1").inner_text() == "Second page"
            other = await context.new_page()
            assert await actions.execute("close", {}, other) == {}
            assert other.is_closed()

    with action_site() as origin:
        asyncio.run(exercise(origin))


@pytest.mark.browser
def test_real_browser_refuses_credentials_strict_matches_and_safe_errors(tmp_path, brave_executable):
    paths = BrowserPaths(tmp_path / "agent-data", "brave")

    async def exercise(origin):
        async with browser_session(paths, executable=brave_executable, headless=True) as context:
            page = context.pages[0]
            await page.goto(origin)
            actions = BrowserActions(paths, context, redact=lambda value: value, sensitive=lambda: False)
            for selector in ("#password", "#email", "#username", "#current", "#new", "#auto-email"):
                before = await page.locator(selector).input_value()
                with pytest.raises(BrowserError, match="secret fill") as caught:
                    await actions.execute("fill", {"selector": selector, "text": "SYNTHETIC_CREDENTIAL"}, page)
                assert await page.locator(selector).input_value() == before
                assert "SYNTHETIC_CREDENTIAL" not in str(caught.value)
                assert selector not in str(caught.value)
            with pytest.raises(BrowserError) as caught:
                await actions.execute("click", {"selector": ".duplicate"}, page)
            assert ".duplicate" not in str(caught.value)
            assert "First" not in str(caught.value)
            with pytest.raises(BrowserError) as caught:
                await actions.execute("wait", {"selector": "#MISSING_PRIVATE_SELECTOR", "state": "visible", "timeout": 1}, page)
            assert "MISSING_PRIVATE_SELECTOR" not in str(caught.value)
            assert origin not in str(caught.value)
            with pytest.raises(BrowserError):
                await actions.execute("click", {"selector": "[invalid-private-marker"}, page)
            assert await page.locator("#status").inner_text() == "Ready"

    with action_site() as origin:
        asyncio.run(exercise(origin))


@pytest.mark.browser
def test_real_snapshot_omits_values_hidden_content_and_applies_redactor(tmp_path, brave_executable):
    paths = BrowserPaths(tmp_path / "agent-data", "brave")

    def redact(value):
        if isinstance(value, str):
            return value.replace("SYNTHETIC_OUTPUT_SECRET", "[redacted]")
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        return value

    async def exercise(origin):
        async with browser_session(paths, executable=brave_executable, headless=True) as context:
            page = context.pages[0]
            await page.goto(origin)
            await page.locator("#ordinary").fill("ORDINARY_INPUT_MARKER")
            actions = BrowserActions(paths, context, redact=redact, sensitive=lambda: False)
            snapshot = await actions.execute("snapshot", {}, page)
            assert snapshot["title"] == "Local action test"
            for title, expected in (
                ("عنوان الصفحة — 日本語 🦊", "عنوان الصفحة — 日本語 🦊"),
                ("", ""),
                ("x" * 600, "x" * 512),
                ("x" * 511 + "🦊尾", "x" * 511 + "🦊"),
                ("Title SYNTHETIC_OUTPUT_SECRET", "Title [redacted]"),
            ):
                await page.evaluate("title => { document.title = title; }", title)
                assert (await actions.execute("snapshot", {}, page))["title"] == expected
            serialized = json.dumps(snapshot)
            for forbidden in (
                "INPUT_PASSWORD_MARKER", "INPUT_EMAIL_MARKER", "TEXTAREA_MARKER", "EDITABLE_MARKER",
                "NESTED_EDITABLE_MARKER", "ORDINARY_INPUT_MARKER", "HIDDEN_MARKER",
                "HIDDEN_DESCENDANT_MARKER", "TRANSPARENT_MARKER", "password@example.test", "email@example.test",
                "SYNTHETIC_OUTPUT_SECRET",
            ):
                assert forbidden not in serialized
            assert "Local browser actions" in serialized
            assert "Public ancestor" in serialized
            assert "[redacted]" in serialized
            assert "[sensitive field]" in serialized
            for element in snapshot["elements"]:
                assert len(element["text"]) <= 200
                assert len(element["name"]) <= 200
                if element["selector"]:
                    assert await page.locator(element["selector"]).count() == 1
            await page.evaluate("""() => {
                document.body.replaceChildren();
                for (let index=0; index<150; index++) {
                    const button=document.createElement('button');
                    button.textContent='Button '+index+' '+ 'x'.repeat(500);
                    document.body.appendChild(button);
                }
            }""")
            bounded = await actions.execute("snapshot", {}, page)
            assert len(bounded["elements"]) == 100
            assert all(len(item["text"]) <= 200 for item in bounded["elements"])

    with action_site() as origin:
        asyncio.run(exercise(origin))


@pytest.mark.browser
def test_real_screenshots_mask_editing_nodes_and_sensitive_state_is_fail_closed(tmp_path, brave_executable):
    paths = BrowserPaths(tmp_path / "agent-data", "brave")

    async def exercise(origin):
        async with browser_session(paths, executable=brave_executable, headless=True) as context:
            page = context.pages[0]
            await page.set_viewport_size({"width": 1000, "height": 1100})
            await page.goto(origin)
            await page.evaluate("""() => {
                const frame = document.createElement('iframe');
                frame.srcdoc = '<input value="FRAMED_INPUT_MARKER"><textarea>FRAMED_TEXT_MARKER</textarea>';
                document.body.appendChild(frame);
            }""")
            await page.frame_locator('iframe').locator('input').wait_for(state="visible")
            state = {"sensitive": False}
            actions = BrowserActions(paths, context, redact=lambda value: value, sensitive=lambda: state["sensitive"])
            first = await actions.execute("screenshot", {"full_page": True}, page)
            path = Path(first["path"])
            assert set(first) == {"path"}
            assert path.parent == paths.home / "artifacts"
            assert len(path.stem) == 32 and path.suffix == ".png"
            assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            for frame in page.frames:
                await frame.evaluate("""() => {
                    for (const element of document.querySelectorAll('input:not([type=checkbox]):not([type=file]),textarea'))
                        element.value='DIFFERENT_SYNTHETIC_VALUE';
                    for (const element of document.querySelectorAll('[contenteditable]'))
                        element.textContent='DIFFERENT_SYNTHETIC_VALUE';
                }""")
            second = await actions.execute("screenshot", {"full_page": True}, page)
            assert Path(second["path"]).read_bytes() == path.read_bytes()
            artifacts = set(path.parent.iterdir())
            state["sensitive"] = True
            for operation in ("snapshot", "screenshot"):
                with pytest.raises(BrowserError, match="Use the browser UI"):
                    await actions.execute(operation, {}, page)
            assert set(path.parent.iterdir()) == artifacts
            await page.goto(origin + "/second")
            with pytest.raises(BrowserError, match="Use the browser UI"):
                await actions.execute("screenshot", {}, page)

    with action_site() as origin:
        asyncio.run(exercise(origin))
