"""Real local Secret Box, encrypted vault, daemon actions and credential reuse."""

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import parse_qs
from uuid import uuid4

from cryptography.fernet import Fernet
import pytest

from agent_browser.browser import browser_session
from agent_browser.config import BrowserError, BrowserPaths, browser_executable
from agent_browser.daemon import DaemonService
from agent_browser.runtime import RuntimeState
from agent_browser.vault import Vault

EMAIL = "local-test-person@example.invalid"
PASSWORD = "Only-A-Synthetic-Test-Password-49"


@contextmanager
def sign_in_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            signed_in = "agent_login=ok" in self.headers.get("Cookie", "")
            body = (
                "<!doctype html><html><meta charset='utf-8'><title>Local login test</title><body>"
                + ("<h1 id='account'>Account</h1>" if signed_in else "")
                + "<form id='login'><label>Email<input id='mail' type='email'></label>"
                "<label>Password<input id='password' type='password'></label>"
                "<button id='submit'>Sign in</button></form>"
                "<script>document.querySelector('form').onsubmit=async e=>{e.preventDefault();"
                "const response=await fetch('/submit',{method:'POST',body:new URLSearchParams({"
                "email:document.querySelector('#mail').value,password:document.querySelector('#password').value})});"
                "if(response.ok)location.href='/account';};</script></body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            data = parse_qs(self.rfile.read(length).decode())
            valid = data == {"email": [EMAIL], "password": [PASSWORD]}
            self.send_response(200 if valid else 401)
            if valid:
                self.send_header("Set-Cookie", "agent_login=ok; Max-Age=3600; Path=/; SameSite=Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()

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


@pytest.mark.browser
def test_real_secret_box_login_reuse_and_fail_closed_outputs(tmp_path, monkeypatch):
    try:
        executable = browser_executable("brave")
    except BrowserError:
        pytest.skip("Installed Brave is required for this end-to-end test.")
    paths = BrowserPaths(tmp_path / "agent-data", "brave")
    encryption_key = Fernet.generate_key()

    async def exercise(origin):
        session = browser_session(paths, executable=executable, headless=False)
        context = await session.__aenter__()
        service = None
        capture = None
        session_closed = False

        async def close_session():
            nonlocal session_closed
            if not session_closed:
                session_closed = True
                await session.__aexit__(None, None, None)

        try:
            state = RuntimeState(
                instance_id=uuid4().hex, pid=os.getpid(), port=1, token="a" * 43,
                browser="brave", headless=False, executable=str(executable), started_at=time.time(),
            )
            service = DaemonService(paths, state, context, close_session)
            service.vault = Vault(paths, key_provider=lambda: encryption_key)
            private_pages = asyncio.Queue()
            browser = context.browser
            assert browser is not None
            real_new_context = browser.new_context

            async def observe_context(**options):
                private = await real_new_context(**options)
                private.on("page", private_pages.put_nowait)
                return private

            monkeypatch.setattr(browser, "new_context", observe_context)
            opened = await service.dispatch("open", {"url": origin + "/login"})
            tab = opened["tab_id"]
            before = await service.dispatch("snapshot", {"tab": tab})
            assert opened["title"] == before["title"] == "Local login test"
            assert any(element["tag"] == "input" for element in before["elements"])
            with pytest.raises(BrowserError, match="Credential fields"):
                await service.dispatch("fill", {"tab": tab, "selector": "#mail", "text": EMAIL})
            capture = asyncio.create_task(service.dispatch("secret.capture", {"origin": origin}))
            private_page = await asyncio.wait_for(private_pages.get(), timeout=10)
            await private_page.wait_for_selector("#email:enabled")
            assert await private_page.locator("html").get_attribute("lang") == "en"
            assert await private_page.locator("html").get_attribute("dir") == "ltr"
            assert await private_page.locator("h1").inner_text() == "Secret Box"
            assert await private_page.locator(".destination bdi").inner_text() == origin
            assert private_page not in context.pages
            assert all(entry["url"] != private_page.url for entry in (await service.dispatch("tabs", {}))["tabs"])
            for width, height, suffix in ((1024, 768, "reference"), (480, 760, "desktop"), (375, 740, "mobile")):
                await private_page.set_viewport_size({"width": width, "height": height})
                assert await private_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert await private_page.evaluate("""async () => {
                    const image = new Image(); image.src = '/background.webp';
                    await image.decode();
                    return image.naturalWidth === 1024 && image.naturalHeight === 768;
                }""")
                screenshot = os.environ.get("AGENT_BROWSER_UI_SCREENSHOT")
                if screenshot:
                    target = Path(screenshot).with_name(Path(screenshot).stem + "-" + suffix + ".png")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    await private_page.screenshot(path=str(target), full_page=True)
            await private_page.locator("#email").fill(EMAIL)
            await private_page.locator("#password").fill(PASSWORD)
            await private_page.locator("#reveal").click()
            assert await private_page.locator("#password").get_attribute("type") == "text"
            await private_page.locator("#reveal").click()
            assert await private_page.locator("#password").get_attribute("type") == "password"
            await private_page.locator("#password").press("Tab")
            assert await private_page.locator("#reveal").evaluate("element => element === document.activeElement")
            await private_page.locator("button[type=submit]").click()
            saved = await asyncio.wait_for(capture, timeout=10)
            assert saved["state"] == "saved" and saved["ref"].startswith("secret_")
            assert private_page.is_closed()
            assert all(entry["title"] == "[redacted]" for entry in (await service.dispatch("tabs", {}))["tabs"])
            encrypted = (paths.home / "vault" / "credentials.fernet").read_bytes()
            assert EMAIL.encode() not in encrypted and PASSWORD.encode() not in encrypted
            stored = Vault(paths, key_provider=lambda: encryption_key)
            assert stored.resolve(saved["ref"], origin) == {"email": EMAIL, "password": PASSWORD}
            listed = await service.dispatch("vault.list", {})
            assert listed["entries"] == [{"ref": saved["ref"], "origin": origin}]
            login = {
                "tab": tab, "ref": saved["ref"], "email_selector": "#mail",
                "password_selector": "#password", "submit_selector": "#submit",
                "success_selector": "#account",
            }
            signed_in = await service.dispatch("login", login)
            assert signed_in["event"] == "signed_in"
            reused = await service.dispatch("login", login)
            assert reused["event"] == "already_signed_in"
            # Expire the site session; reuse the vault reference without opening another box.
            await context.clear_cookies()
            reopened = await service.dispatch("open", {"url": origin + "/login", "tab": tab})
            assert reopened["title"] == "[redacted]"
            automatic = await service.dispatch("login", {key: value for key, value in login.items() if key != "ref"})
            assert automatic["event"] == "signed_in"
            assert private_pages.empty()
            for operation in ("snapshot", "screenshot"):
                with pytest.raises(BrowserError, match="disabled"):
                    await service.dispatch(operation, {"tab": tab})
            # Same HTTP server under another hostname is a different permitted origin.
            other_origin = origin.replace("127.0.0.1", "localhost")
            await service.dispatch("open", {"url": other_origin, "tab": tab})
            with pytest.raises(BrowserError, match="exact site origin") as mismatch:
                await service.dispatch("secret.fill", {
                    "tab": tab, "ref": saved["ref"],
                    "email_selector": "#mail", "password_selector": "#password",
                })
            page = next(page for page in context.pages if page.url.startswith(other_origin))
            assert await page.locator("#mail").input_value() == ""
            assert await page.locator("#password").input_value() == ""
            redacted = await service.dispatch("open", {
                "tab": tab, "url": f"{origin}/{EMAIL}/{PASSWORD}",
            })
            assert "[REDACTED]" in redacted["url"]
            outputs = json.dumps([opened, before, saved, listed, signed_in, reused, automatic,
                                  redacted, str(mismatch.value)])
            assert EMAIL not in outputs and PASSWORD not in outputs
            deleted = await service.dispatch("vault.delete", {"ref": saved["ref"]})
            assert deleted == {"event": "deleted", "ref": saved["ref"]}
            assert (await service.dispatch("vault.list", {}))["entries"] == []
            with pytest.raises(BrowserError, match="exact site origin"):
                stored.resolve(saved["ref"], origin)
            for operation in ("snapshot", "screenshot"):
                with pytest.raises(BrowserError, match="disabled"):
                    await service.dispatch(operation, {"tab": tab})
            assert (paths.home / "brave.sensitive").exists()
        finally:
            # Close the private UI/listener before shutting down its owning browser,
            # including when a UI assertion fails while capture is still waiting.
            if capture is not None:
                if not capture.done():
                    capture.cancel()
                await asyncio.gather(capture, return_exceptions=True)
            if service is not None:
                await asyncio.shield(service.request_shutdown())
            else:
                await close_session()
        # Credential deletion and browser shutdown must not remove this policy marker.
        assert (paths.home / "brave.sensitive").exists()
        with paths.lease():
            pass

    with sign_in_site() as origin:
        asyncio.run(exercise(origin))
