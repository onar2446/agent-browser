"""Real HTTP protocol tests; browser doubles test lifetime only, not rendered UI.

SpyVault records explicit synthetic values. It does not simulate or test encryption.
"""

import asyncio
from contextlib import asynccontextmanager
import json
import socket
from threading import Event
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientConnectionError
from aiohttp.test_utils import TestClient, TestServer
import pytest

from agent_browser.config import BrowserError
from agent_browser.secret_box import (
    MAX_BODY_BYTES,
    MAX_EMAIL_CHARS,
    MAX_PASSWORD_CHARS,
    _SecretSession,
    capture_secret,
    create_app,
)


ORIGIN = "https://example.invalid"
EMAIL = "synthetic@example.invalid"
PASSWORD = "synthetic-password-not-a-real-secret"
REF = "secret_" + "a" * 48
PRIVATE_FAILURE = "backend-private-value-must-not-appear"


class SpyVault:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def save(self, origin, email, password):
        self.calls.append((origin, email, password))
        if self.fail:
            raise RuntimeError(PRIVATE_FAILURE)
        return REF


@asynccontextmanager
async def protocol_server(*, vault=None, callback=None):
    vault = vault if vault is not None else SpyVault()
    saved = []
    session = _SecretSession(vault, ORIGIN, callback or (lambda *values: saved.append(values)))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = TestServer(create_app(session, port=port), host="127.0.0.1", port=port,
                        socket_factory=lambda *args, **kwargs: sock, auto_decompress=False)
    try:
        async with TestClient(server) as client:
            yield client, session, vault, saved, port
    finally:
        if session.outcome.done() and not session.outcome.cancelled():
            session.outcome.exception()
        sock.close()


def request_headers(session, port):
    return {
        "Host": f"127.0.0.1:{port}",
        "Origin": f"http://127.0.0.1:{port}",
        "Content-Type": "application/json",
        "X-Secret-Box-Token": session.token,
    }


async def assert_private_response(response, session, *, status):
    assert response.status == status
    text = await response.text()
    for private in (session.token, EMAIL, PASSWORD, PRIVATE_FAILURE, REF):
        assert private not in text
    assert not any(key.lower().startswith("access-control-") for key in response.headers)
    assert response.headers["Cache-Control"] == "no-store, max-age=0"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    return json.loads(text)


def test_form_has_strict_security_headers_and_no_embedded_capability():
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.get("/")
            assert response.status == 200
            html = await response.text()
            assert session.token not in html
            assert "lang=\"en\" dir=\"ltr\"" in html
            assert ORIGIN in html
            policy = response.headers["Content-Security-Policy"]
            assert f"script-src 'nonce-{session.nonce}'" in policy
            assert f"style-src 'nonce-{session.nonce}'" in policy
            assert "frame-ancestors 'none'" in policy
            assert "form-action 'none'" in policy
            assert "default-src 'none'" in policy
            assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
            assert "img-src 'self'" in policy
            artwork = await client.get("/background.webp")
            assert artwork.status == 200
            assert artwork.content_type == "image/webp"
            assert artwork.headers["Cache-Control"] == "no-store, max-age=0"
            assert artwork.headers["Cross-Origin-Resource-Policy"] == "same-origin"
            assert (await artwork.read())[:4] == b"RIFF"
            blocked = await client.get("/background.webp", headers={"Origin": "https://other.invalid"})
            await assert_private_response(blocked, session, status=403)
            post = await client.post("/background.webp")
            await assert_private_response(post, session, status=405)
            session.finish("cancelled")
            closed = await client.get("/background.webp")
            await assert_private_response(closed, session, status=410)
            assert vault.calls == []
    asyncio.run(exercise())


def test_save_runs_callback_before_outcome_and_response_without_values():
    async def exercise():
        vault = SpyVault()
        notifications = []

        async def callback(email, password):
            assert vault.calls == [(ORIGIN, EMAIL, PASSWORD)]
            notifications.append((email, password))

        async with protocol_server(vault=vault, callback=callback) as (client, session, _, _, port):
            response = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            assert await assert_private_response(response, session, status=200) == {"ok": True, "state": "saved"}
            assert notifications == [(EMAIL, PASSWORD)]
            assert await session.outcome == {"state": "saved", "origin": ORIGIN, "ref": REF}
            repeated = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            await assert_private_response(repeated, session, status=409)
            cancelled = await client.post("/cancel", headers=request_headers(session, port), json={})
            await assert_private_response(cancelled, session, status=409)
            assert len(vault.calls) == 1
    asyncio.run(exercise())


def test_cancel_consumes_capability_without_saving():
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.post("/cancel", headers=request_headers(session, port), json={})
            await assert_private_response(response, session, status=200)
            assert await session.outcome == {"state": "cancelled", "origin": ORIGIN}
            response = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            await assert_private_response(response, session, status=409)
            assert vault.calls == saved == []
    asyncio.run(exercise())


@pytest.mark.parametrize("field,value,status", [
    ("X-Secret-Box-Token", None, 401),
    ("X-Secret-Box-Token", "wrong", 401),
    ("X-Secret-Box-Token", "é", 401),
    ("Origin", None, 403),
    ("Origin", "null", 403),
    ("Origin", "https://example.invalid", 403),
    ("Origin", "http://localhost:1", 403),
    ("Host", "localhost:1", 403),
    ("Host", "127.0.0.1", 403),
    ("Host", "example.invalid", 403),
    ("Content-Type", "text/plain", 415),
    ("Content-Type", "application/json; charset=utf-8", 415),
    ("Content-Encoding", "gzip", 415),
    ("X-Forwarded-Host", "127.0.0.1", 403),
])
def test_boundary_rejects_before_any_save(field, value, status):
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            headers = request_headers(session, port)
            if value is None:
                headers.pop(field, None)
            else:
                headers[field] = value
            # Encoding headers are rejected before any body decoding is needed.
            response = await client.post("/save", headers=headers, data=b"{}")
            await assert_private_response(response, session, status=status)
            assert vault.calls == saved == []
            assert not session.outcome.done()
    asyncio.run(exercise())


@pytest.mark.parametrize("header", ["Origin", "Host", "X-Secret-Box-Token", "Content-Type"])
def test_duplicate_security_headers_are_rejected(header):
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            headers = list(request_headers(session, port).items())
            headers.append((header, dict(headers)[header]))
            response = await client.post("/save", headers=headers, data=b"{}")
            assert response.status in {400, 401, 403, 415}
            assert vault.calls == saved == []
    asyncio.run(exercise())


@pytest.mark.parametrize("method,path,status", [
    ("GET", "/save", 405), ("GET", "/cancel", 405),
    ("OPTIONS", "/save", 405), ("POST", "/", 405),
    ("POST", "/missing", 404), ("POST", "/save?token=wrong", 400),
])
def test_methods_and_paths_are_closed(method, path, status):
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.request(method, path, headers=request_headers(session, port),
                                            json={"email": EMAIL, "password": PASSWORD})
            await assert_private_response(response, session, status=status)
            assert vault.calls == saved == []
    asyncio.run(exercise())


@pytest.mark.parametrize("body", [
    b"not json", b"[]", b"null", b"{}", b"{\"email\":\"x\",\"email\":\"y\",\"password\":\"z\"}",
    b"\xff", b"{\"email\":\"x\",\"password\":\"\\ud800\"}",
    json.dumps({"email": EMAIL, "password": ""}).encode(),
    json.dumps({"email": "", "password": PASSWORD}).encode(),
    json.dumps({"email": EMAIL, "password": None}).encode(),
    json.dumps({"email": [EMAIL], "password": PASSWORD}).encode(),
    json.dumps({"email": EMAIL, "password": PASSWORD, "origin": ORIGIN}).encode(),
    json.dumps({"email": "x" * (MAX_EMAIL_CHARS + 1), "password": PASSWORD}).encode(),
    json.dumps({"email": EMAIL, "password": "x" * (MAX_PASSWORD_CHARS + 1)}).encode(),
    json.dumps({"email": EMAIL, "password": "x\x00y"}).encode(),
])
def test_invalid_payload_does_not_consume_capability(body):
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.post("/save", headers=request_headers(session, port), data=body)
            await assert_private_response(response, session, status=400)
            assert vault.calls == saved == []
            response = await client.post("/cancel", headers=request_headers(session, port), json={})
            assert response.status == 200
    asyncio.run(exercise())


@pytest.mark.parametrize("chunked", [False, True])
def test_oversized_bodies_are_bounded(chunked):
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            async def chunks():
                for _ in range(MAX_BODY_BYTES // 4096 + 1):
                    yield b"x" * 4096
            data = chunks() if chunked else b"x" * (MAX_BODY_BYTES + 1)
            response = await client.post("/save", headers=request_headers(session, port), data=data)
            await assert_private_response(response, session, status=413)
            assert vault.calls == saved == []
    asyncio.run(exercise())


def test_save_failure_is_private_terminal_and_not_reported_saved():
    async def exercise():
        async with protocol_server(vault=SpyVault(fail=True)) as (client, session, vault, saved, port):
            response = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            await assert_private_response(response, session, status=500)
            with pytest.raises(BrowserError) as error:
                await session.outcome
            assert PRIVATE_FAILURE not in str(error.value)
            assert PASSWORD not in str(error.value)
            assert saved == []
            response = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            assert response.status == 409
            assert len(vault.calls) == 1
    asyncio.run(exercise())


def test_concurrent_submissions_only_save_once_and_do_not_block_loop():
    async def exercise():
        started = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()

        class BlockingVault(SpyVault):
            def save(self, *values):
                loop.call_soon_threadsafe(started.set)
                assert release.wait(2)
                return super().save(*values)

        async with protocol_server(vault=BlockingVault()) as (client, session, vault, saved, port):
            pending = asyncio.create_task(client.post("/save", headers=request_headers(session, port),
                                                      json={"email": EMAIL, "password": PASSWORD}))
            try:
                await asyncio.wait_for(started.wait(), 1)
                duplicate = await client.post("/save", headers=request_headers(session, port),
                                              json={"email": EMAIL, "password": PASSWORD})
                await assert_private_response(duplicate, session, status=409)
            finally:
                release.set()
            assert (await pending).status == 200
            assert vault.calls == [(ORIGIN, EMAIL, PASSWORD)]
            assert saved == [(EMAIL, PASSWORD)]
    asyncio.run(exercise())


class LifetimePage:
    """Observe page closure/navigation without pretending to render a browser."""

    def __init__(self, owner):
        self.owner = owner
        self.handlers = {}

    def on(self, event, callback):
        self.handlers[event] = callback

    async def goto(self, url, **kwargs):
        self.owner.url = url
        self.owner.opened.set()
        if self.owner.close_during_navigation:
            self.handlers["close"]()
            raise RuntimeError(PRIVATE_FAILURE)

    def manual_close(self):
        self.handlers["close"]()


class LifetimeContext:
    def __init__(self):
        self.browser = self
        self.opened = asyncio.Event()
        self.close_during_navigation = False
        self.url = None
        self.private = None
        self.closed = False
        self.handlers = {}
        self.page = LifetimePage(self)
        self.fail_open = False

    async def new_context(self, **kwargs):
        if self.fail_open:
            raise RuntimeError(PRIVATE_FAILURE)
        self.private = LifetimeContext()
        self.private.browser = self
        self.private.close_during_navigation = self.close_during_navigation
        self.private.opened = self.opened
        return self.private

    def on(self, event, callback):
        self.handlers[event] = callback

    async def route(self, *args):
        pass

    async def new_page(self):
        return self.page

    async def close(self):
        self.closed = True
        if "close" in self.handlers:
            self.handlers["close"]()


async def assert_server_closed(url):
    parsed = urlsplit(url)
    async with ClientSession() as client:
        # Windows may take several seconds to report a refused loopback TCP
        # connection. A one-second deadline expires before that OS result.
        # Still require a connection error: a timeout or an HTTP response must fail.
        with pytest.raises(ClientConnectionError):
            await client.get(f"{parsed.scheme}://{parsed.netloc}/", timeout=5)


def test_capture_uses_private_context_and_closes_server_after_save():
    async def exercise():
        context = LifetimeContext()
        vault = SpyVault()
        notices = []
        task = asyncio.create_task(capture_secret(context, vault, ORIGIN,
                                                  on_saved=lambda *v: notices.append(v), timeout=2))
        await asyncio.wait_for(context.opened.wait(), 1)
        private = context.private
        parsed = urlsplit(private.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with ClientSession() as client:
            # Completion may close the connection before the response is flushed.
            try:
                async with client.post(origin + "/save", headers={
                    "Origin": origin, "X-Secret-Box-Token": parsed.fragment,
                }, json={"email": EMAIL, "password": PASSWORD}) as response:
                    assert response.status == 200
            except ClientConnectionError:
                pass
        result = await task
        assert result == {"state": "saved", "origin": ORIGIN, "ref": REF}
        assert parsed.fragment not in json.dumps(result)
        assert notices == [(EMAIL, PASSWORD)]
        assert vault.calls == [(ORIGIN, EMAIL, PASSWORD)]
        assert private.closed and not context.closed
        await assert_server_closed(private.url)
    asyncio.run(exercise())


@pytest.mark.parametrize("completion", ["cancel", "manual", "expiry", "task_cancel", "navigation_close"])
def test_every_capture_exit_closes_only_private_context_and_listener(completion):
    async def exercise():
        context = LifetimeContext()
        context.close_during_navigation = completion == "navigation_close"
        vault = SpyVault()
        timeout = .15 if completion == "expiry" else 2
        task = asyncio.create_task(capture_secret(context, vault, ORIGIN, on_saved=lambda *_: None,
                                                  timeout=timeout))
        await asyncio.wait_for(context.opened.wait(), 1)
        private = context.private
        if completion == "cancel":
            parsed = urlsplit(private.url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            async with ClientSession() as client:
                try:
                    async with client.post(origin + "/cancel", headers={
                        "Origin": origin, "X-Secret-Box-Token": parsed.fragment,
                    }, json={}) as response:
                        assert response.status == 200
                except ClientConnectionError:
                    pass
        elif completion == "manual":
            private.page.manual_close()
        elif completion == "task_cancel":
            task.cancel()
        if completion == "task_cancel":
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result == {"state": "expired" if completion == "expiry" else "cancelled", "origin": ORIGIN}
        assert private.closed and not context.closed
        assert vault.calls == []
        await assert_server_closed(private.url)
    asyncio.run(exercise())


def test_capture_save_failure_closes_private_context_and_listener():
    async def exercise():
        context = LifetimeContext()
        task = asyncio.create_task(capture_secret(context, SpyVault(fail=True), ORIGIN,
                                                  on_saved=lambda *_: None, timeout=2))
        await asyncio.wait_for(context.opened.wait(), 1)
        parsed = urlsplit(context.private.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with ClientSession() as client:
            try:
                async with client.post(origin + "/save", headers={
                    "Origin": origin, "X-Secret-Box-Token": parsed.fragment,
                }, json={"email": EMAIL, "password": PASSWORD}) as response:
                    assert response.status == 500
            except ClientConnectionError:
                pass
        with pytest.raises(BrowserError) as error:
            await task
        assert PRIVATE_FAILURE not in str(error.value)
        assert context.private.closed and not context.closed
        await assert_server_closed(context.private.url)
    asyncio.run(exercise())


def test_cross_origin_page_load_does_not_expose_form():
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.get("/", headers={"Origin": "https://example.invalid"})
            await assert_private_response(response, session, status=403)
            response = await client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
            await assert_private_response(response, session, status=403)
            assert vault.calls == saved == []
    asyncio.run(exercise())


def test_cancel_rejects_payload_and_leaves_form_available():
    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            response = await client.post("/cancel", headers=request_headers(session, port),
                                         json={"email": EMAIL})
            await assert_private_response(response, session, status=400)
            assert not session.claimed
            assert (await client.get("/")).status == 200
            assert vault.calls == saved == []
    asyncio.run(exercise())


def test_stalled_body_times_out_without_saving(monkeypatch):
    monkeypatch.setattr("agent_browser.secret_box._BODY_TIMEOUT", .03)

    async def exercise():
        async with protocol_server() as (client, session, vault, saved, port):
            release = asyncio.Event()

            async def stalled():
                yield b"{"
                await release.wait()
                yield b"}"

            try:
                response = await client.post("/save", headers=request_headers(session, port), data=stalled())
                await assert_private_response(response, session, status=408)
            finally:
                release.set()
            assert vault.calls == saved == []
    asyncio.run(exercise())


def test_callback_failure_never_exposes_backend_details():
    async def exercise():
        def callback(*_):
            raise RuntimeError(PRIVATE_FAILURE)

        async with protocol_server(callback=callback) as (client, session, vault, saved, port):
            response = await client.post("/save", headers=request_headers(session, port),
                                         json={"email": EMAIL, "password": PASSWORD})
            await assert_private_response(response, session, status=500)
            with pytest.raises(BrowserError) as error:
                await session.outcome
            assert PRIVATE_FAILURE not in str(error.value)
            # The completed vault write is not rolled back on notification failure.
            assert vault.calls == [(ORIGIN, EMAIL, PASSWORD)]
    asyncio.run(exercise())


@pytest.mark.parametrize("completion", ["manual", "expiry"])
def test_capture_observes_inflight_save_before_closing(completion):
    async def exercise():
        started = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()

        class BlockingVault(SpyVault):
            def save(self, *values):
                loop.call_soon_threadsafe(started.set)
                assert release.wait(2)
                return super().save(*values)

        context = LifetimeContext()
        vault = BlockingVault()
        notices = []
        task = asyncio.create_task(capture_secret(context, vault, ORIGIN,
                                                  on_saved=lambda *v: notices.append(v),
                                                  timeout=.1 if completion == "expiry" else 2))
        await asyncio.wait_for(context.opened.wait(), 1)
        parsed = urlsplit(context.private.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with ClientSession() as client:
            request = asyncio.create_task(client.post(origin + "/save", headers={
                "Origin": origin, "X-Secret-Box-Token": parsed.fragment,
            }, json={"email": EMAIL, "password": PASSWORD}))
            try:
                await asyncio.wait_for(started.wait(), 1)
                if completion == "manual":
                    context.private.page.manual_close()
                else:
                    # A timer, not polling: let the capture deadline expire while
                    # the deliberately blocked vault worker still owns the save.
                    elapsed = asyncio.Event()
                    loop.call_later(.15, elapsed.set)
                    await elapsed.wait()
                assert not task.done()
            finally:
                release.set()
            try:
                response = await request
                assert response.status == 200
            except ClientConnectionError:
                pass
        assert await task == {"state": "saved", "origin": ORIGIN, "ref": REF}
        assert notices == [(EMAIL, PASSWORD)]
        assert vault.calls == [(ORIGIN, EMAIL, PASSWORD)]
        assert context.private.closed and not context.closed
        await assert_server_closed(context.private.url)
    asyncio.run(exercise())


def test_startup_failure_closes_started_listener_and_hides_raw_exception(monkeypatch):
    async def exercise():
        bound = []

        def observe_app(session, *, port):
            bound.append(f"http://127.0.0.1:{port}/")
            return create_app(session, port=port)

        monkeypatch.setattr("agent_browser.secret_box.create_app", observe_app)
        context = LifetimeContext()
        context.fail_open = True
        with pytest.raises(BrowserError) as error:
            await capture_secret(context, SpyVault(), ORIGIN, on_saved=lambda *_: None)
        assert PRIVATE_FAILURE not in str(error.value)
        assert context.private is None and not context.closed
        assert len(bound) == 1
        await assert_server_closed(bound[0])
    asyncio.run(exercise())


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True, "180"])
def test_invalid_timeout_never_opens_context(timeout):
    async def exercise():
        context = LifetimeContext()
        with pytest.raises(BrowserError):
            await capture_secret(context, SpyVault(), ORIGIN, on_saved=lambda *_: None, timeout=timeout)
        assert context.private is None
    asyncio.run(exercise())
