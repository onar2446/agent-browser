"""Real Brave integration: persistent sessions on two origins, no personal data."""

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading
from urllib.parse import urlsplit

import pytest

from agent_browser.browser import browser_session
from agent_browser.config import BrowserError, BrowserPaths, browser_executable


@contextmanager
def login_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            logged_in = "agent_browser_test=active" in self.headers.get("Cookie", "")
            if self.path == "/login":
                logged_in = True
            heading = "Signed in" if logged_in else "Sign in"
            body = (
                "<!doctype html><html lang='en'><meta charset='utf-8'>"
                "<title>Agent Browser local session test</title>"
                "<body style='font:20px system-ui;margin:64px;max-width:640px'>"
                f"<h1>{heading}</h1><p>Local test page. No real account or credentials.</p>"
                "<p>Dedicated Brave profile · Patchright</p></body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if self.path == "/login":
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
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def installed_brave():
    try:
        return browser_executable("brave")
    except BrowserError:
        pytest.skip("Real Brave integration requires an installed Brave browser.")


@pytest.mark.browser
def test_sessions_on_two_sites_survive_close_and_reopen(tmp_path):
    executable = installed_brave()
    paths = BrowserPaths(tmp_path / "agent-data", "brave")

    async def exercise(port):
        origins = [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
        async with browser_session(paths, executable=executable) as context:
            page = context.pages[0]
            for origin in origins:
                await page.goto(origin + "/login")
                await page.evaluate("localStorage.setItem('agent-browser-test', location.origin)")
                assert await page.locator("h1").inner_text() == "Signed in"
        async with browser_session(paths, executable=executable) as context:
            page = context.pages[0]
            for origin in origins:
                await page.goto(origin + "/account")
                assert await page.locator("h1").inner_text() == "Signed in"
                assert await page.evaluate("localStorage.getItem('agent-browser-test')") == origin
            cookies = await context.cookies()
            domains = {cookie["domain"] for cookie in cookies if cookie["name"] == "agent_browser_test"}
            assert domains == {urlsplit(origin).hostname for origin in origins}
            screenshot = os.environ.get("AGENT_BROWSER_SMOKE_SCREENSHOT")
            if screenshot:
                await page.screenshot(path=screenshot)
        assert paths.profile == tmp_path / "agent-data" / "profiles" / "brave"

    with login_site() as port:
        asyncio.run(exercise(port))


