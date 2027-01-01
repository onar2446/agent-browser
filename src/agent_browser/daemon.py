"""Authenticated loopback RPC and the persistent, single-loop browser owner."""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import socket
import sys
import time
from urllib.parse import urlsplit, urlunsplit
import uuid

from aiohttp import web
from patchright.async_api import BrowserContext, Error, Page

from .actions import BrowserActions
from .browser import browser_errors, browser_session
from .protocol import BROWSER_ACTIONS, validate_operation
from .redaction import Redactor
from .secret_box import capture_secret
from .vault import Vault, normalize_origin
from .config import BrowserError, BrowserPaths, browser_executable
from .runtime import (
    PROTOCOL_VERSION,
    RuntimeState,
    prepare_runtime,
    remove_state,
    write_state,
)

MAX_BODY_BYTES = 16_384
QUEUE_TIMEOUT = 5
NAVIGATION_TIMEOUT = 30
Dispatch = Callable[[str, dict], Awaitable[dict]]


class RpcError(Exception):
    """A fixed, public error; never construct this from browser exception text."""

    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response(
        {"ok": False, "error": {"code": code, "message": message}},
        status=status,
    )


def _invalid() -> RpcError:
    return RpcError(400, "invalid_request", "The RPC request is invalid.")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def _validate_operation(operation: object, params: object) -> tuple[str, dict]:
    try:
        return validate_operation(operation, params)
    except BrowserError as error:
        message = str(error)
        code = "unknown_operation" if "not supported" in message else (
            "invalid_url" if "HTTP" in message or "http://" in message else "invalid_request"
        )
        raise RpcError(400, code, message) from None


def create_app(state: RuntimeState, dispatch: Dispatch) -> web.Application:
    """Build the same strict protocol boundary for production and local tests."""

    async def handle(request: web.Request) -> web.Response:
        try:
            if "Origin" in request.headers:
                raise RpcError(403, "forbidden_origin", "Browser-origin requests are not allowed.")
            if request.headers.getall("Host", []) != [f"127.0.0.1:{state.port}"]:
                raise RpcError(403, "invalid_host", "The request host is not allowed.")
            authorization = request.headers.getall("Authorization", [])
            expected = f"Bearer {state.token}".encode("ascii")
            if len(authorization) != 1 or not secrets.compare_digest(
                authorization[0].encode("utf-8"), expected
            ):
                raise RpcError(401, "unauthorized", "Daemon authentication is required.")
            if request.method != "POST" or request.path != "/rpc" or request.query_string:
                raise _invalid()
            if request.content_type != "application/json":
                raise _invalid()
            try:
                body = await request.read()
                if len(body) > MAX_BODY_BYTES:
                    raise RpcError(413, "request_too_large", "The RPC request is too large.")
                envelope = json.loads(
                    body.decode("utf-8"),
                    object_pairs_hook=_unique_object,
                    parse_constant=_reject_constant,
                )
            except web.HTTPRequestEntityTooLarge:
                raise RpcError(413, "request_too_large", "The RPC request is too large.") from None
            except (ValueError, UnicodeError, RecursionError):
                raise _invalid() from None
            if not isinstance(envelope, dict) or set(envelope) != {
                "version", "instance_id", "operation", "params"
            }:
                raise _invalid()
            if type(envelope["version"]) is not int or envelope["version"] != PROTOCOL_VERSION:
                raise RpcError(400, "protocol_version", "The RPC protocol version is not supported.")
            if not isinstance(envelope["instance_id"], str):
                raise _invalid()
            if envelope["instance_id"] != state.instance_id:
                raise RpcError(409, "wrong_instance", "The daemon instance has changed.")
            operation, params = _validate_operation(envelope["operation"], envelope["params"])
            result = await dispatch(operation, params)
            return web.json_response({"ok": True, "result": result})
        except RpcError as exc:
            return _error(exc.status, exc.code, exc.message)
        except BrowserError as exc:
            return _error(400, "action_failed", str(exc))
        except Exception:
            # Patchright exceptions can contain URLs, page text and credentials.
            return _error(503, "unavailable", "The daemon could not complete the request.")

    # Leave one-byte headroom for aiohttp's boundary behavior across releases;
    # the explicit check above defines the protocol's inclusive size limit.
    app = web.Application(client_max_size=MAX_BODY_BYTES + 1)
    app.router.add_route("*", "/{path:.*}", handle)
    return app


def public_url(value: str) -> str:
    """Expose only a URL's public address, never credentials/query/fragment."""
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https"):
            return "about:blank" if value == "about:blank" else ""
        host = parsed.hostname
        if not host:
            return ""
        if ":" in host:
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return ""


class DaemonService:
    """All browser work runs on the HTTP server's one asyncio event loop."""

    def __init__(
        self,
        paths: BrowserPaths,
        state: RuntimeState,
        context: BrowserContext,
        close_session: Callable[[], Awaitable[None]],
    ):
        self.paths = paths
        self.state = state
        self.context = context
        self._close_session = close_session
        self._action_lock = asyncio.Lock()
        self._pages: dict[str, Page] = {}
        self._page_ids: dict[Page, str] = {}
        self._shutdown_task: asyncio.Task | None = None
        self._shutdown_ok = False
        self.closed = asyncio.Event()
        self.stopping = False
        self.vault = Vault(paths)
        self.redactor = Redactor()
        self._secrets_loaded = False
        self._redaction_lock = asyncio.Lock()
        self._capture_lock = asyncio.Lock()
        self._sensitive_marker = paths.home / f"{paths.browser}.sensitive"
        self._sensitive = self._sensitive_marker.exists()
        self.actions = BrowserActions(
            paths, context, redact=self.redactor.redact, sensitive=lambda: self._sensitive,
        )
        context.on("page", self._register_page)
        context.on("close", self.request_shutdown)
        for page in context.pages:
            self._register_page(page)

    def _register_page(self, page: Page) -> str:
        existing = self._page_ids.get(page)
        if existing is not None:
            return existing
        tab_id = uuid.uuid4().hex
        if page.is_closed():
            return tab_id
        self._pages[tab_id] = page
        self._page_ids[page] = tab_id

        def discard(*_) -> None:
            self._pages.pop(tab_id, None)
            self._page_ids.pop(page, None)

        page.on("close", discard)
        return tab_id

    def request_shutdown(self, *_) -> asyncio.Task:
        if self._shutdown_task is None:
            self.stopping = True
            self._shutdown_task = asyncio.create_task(self._shutdown())
        return self._shutdown_task

    async def _shutdown(self) -> None:
        try:
            # The current bounded navigation may finish; queued opens recheck stopping.
            async with self._action_lock:
                try:
                    await self._close_session()
                finally:
                    # browser_session releases the lease even if driver close fails.
                    remove_state(self.paths, self.state.instance_id)
            self._shutdown_ok = True
        except Exception:
            # A failed cleanup must never be reported as a successful stop.
            self._shutdown_ok = False
        finally:
            self.closed.set()

    def _require_running(self) -> None:
        if self.stopping:
            raise RpcError(503, "stopping", "The daemon is stopping. Start it again after shutdown.")

    async def dispatch(self, operation: str, params: dict) -> dict:
        if operation == "stop":
            await asyncio.shield(self.request_shutdown())
            if not self._shutdown_ok:
                raise RpcError(503, "shutdown_failed", "The daemon could not finish shutdown cleanly.")
            return {"event": "stopped", "running": False, "browser": self.paths.browser}
        self._require_running()
        if operation == "status":
            return {
                "state": "running",
                "running": True,
                "browser": self.paths.browser,
                "pid": self.state.pid,
                "instance_id": self.state.instance_id,
                "headless": self.state.headless,
                "profile": str(self.paths.profile),
                "tabs": len(self._pages),
            }
        await self._load_redaction()
        if operation == "tabs":
            result = await self._tabs()
        elif operation == "open":
            result = await self._open(params)
        elif operation == "secret.capture":
            result = await self._capture(params["origin"])
        elif operation == "login":
            result = await self._login(params)
        elif operation == "vault.list":
            result = {"entries": await asyncio.to_thread(self.vault.list)}
        elif operation == "vault.delete":
            await asyncio.to_thread(self.vault.delete, params["ref"])
            result = {"event": "deleted", "ref": params["ref"]}
        elif operation in BROWSER_ACTIONS or operation == "secret.fill":
            result = await self._action(operation, params)
        else:
            raise RpcError(400, "unknown_operation", "The RPC operation is not supported.")
        return self.redactor.redact(result)

    async def _tabs(self) -> dict:
        # Browser events can mutate the registry while a title read awaits the driver.
        pages = tuple(self._pages.items())
        try:
            async with asyncio.timeout(QUEUE_TIMEOUT):
                tabs = [
                    {"id": tab_id, "url": public_url(page.url),
                     "title": await self.actions.title(page)}
                    for tab_id, page in pages
                ]
        except (*browser_errors(), TimeoutError):
            raise BrowserError("The browser action failed or timed out. Refresh tabs and retry.") from None
        if self._sensitive:
            for tab in tabs:
                tab["title"] = "[redacted]"
        return {
            "browser": self.paths.browser,
            "instance_id": self.state.instance_id,
            "tabs": tabs,
        }

    async def _load_redaction(self) -> None:
        if self._secrets_loaded:
            return
        async with self._redaction_lock:
            if not self._secrets_loaded:
                values = await asyncio.to_thread(self.vault.secrets)
                self.redactor.add(*values)
                self._sensitive = self._sensitive or bool(values)
                self._secrets_loaded = True

    def _saved(self, email: str, password: str) -> None:
        self.redactor.add(email, password)
        self._sensitive = True
        # Keep the policy after restart or credential deletion: session cookies
        # may still expose account information even when the vault is empty.
        descriptor = os.open(self._sensitive_marker, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(descriptor)

    async def _capture(self, origin: str) -> dict:
        if self.state.headless:
            raise BrowserError("Secret Box needs a visible browser. Stop and start with --headed.")
        if self._capture_lock.locked():
            raise BrowserError("A Secret Box is already open. Complete or cancel it first.")
        async with self._capture_lock:
            return await capture_secret(
                self.context, self.vault, normalize_origin(origin), on_saved=self._saved,
            )

    async def _login(self, params: dict) -> dict:
        page = self._pages.get(params["tab"])
        if page is None or page.is_closed():
            raise RpcError(400, "unknown_tab", "The requested tab is no longer available.")
        # Login status is caller-defined and must be a specific account-visible
        # selector, not an inference from navigation or button click success.
        if await page.locator(params["success_selector"]).is_visible():
            return {"event": "already_signed_in", "tab_id": params["tab"]}
        origin = normalize_origin(page.url)
        reference = params.get("ref")
        if reference is None:
            saved = [entry for entry in await asyncio.to_thread(self.vault.list)
                     if entry["origin"] == origin]
            if len(saved) > 1:
                raise BrowserError("Several credentials match this site. Choose a reference explicitly.")
            if saved:
                reference = saved[0]["ref"]
            else:
                captured = await self._capture(origin)
                if captured["state"] != "saved":
                    return {"event": "login_not_completed", "state": captured["state"],
                            "tab_id": params["tab"]}
                reference = captured["ref"]
        try:
            await asyncio.wait_for(self._action_lock.acquire(), timeout=QUEUE_TIMEOUT)
        except TimeoutError:
            raise RpcError(409, "busy", "The browser is busy. Try again shortly.") from None
        try:
            self._require_running()
            if page.is_closed() or normalize_origin(page.url) != origin:
                raise BrowserError("The login page changed while waiting for credentials. Retry on the intended site.")
            await self._fill_secret(page, {
                "ref": reference, "email_selector": params["email_selector"],
                "password_selector": params["password_selector"],
            })
            await self.actions.execute("click", {"selector": params["submit_selector"]}, page)
            try:
                await self.actions.execute("wait", {
                    "selector": params["success_selector"], "state": "visible", "timeout": 10000,
                }, page)
            except BrowserError:
                return {"event": "login_not_completed", "state": "needs_user",
                        "tab_id": params["tab"], "ref": reference,
                        "message": "Success was not confirmed. Check the browser for rejected credentials, MFA or CAPTCHA."}
        except (*browser_errors(), TimeoutError):
            raise BrowserError("The login page changed or timed out. Check the browser and retry.") from None
        finally:
            self._action_lock.release()
        return {"event": "signed_in", "tab_id": params["tab"], "ref": reference}

    async def _action(self, operation: str, params: dict) -> dict:
        try:
            await asyncio.wait_for(self._action_lock.acquire(), timeout=QUEUE_TIMEOUT)
        except TimeoutError:
            raise RpcError(409, "busy", "The browser is busy. Try again shortly.") from None
        try:
            self._require_running()
            page = self._pages.get(params["tab"])
            if page is None or page.is_closed():
                raise RpcError(400, "unknown_tab", "The requested tab is no longer available.")
            if operation == "secret.fill":
                result = await self._fill_secret(page, params)
            else:
                arguments = {key: value for key, value in params.items() if key != "tab"}
                result = await self.actions.execute(operation, arguments, page)
            return {**result, "browser": self.paths.browser, "tab_id": params["tab"]}
        except (*browser_errors(), TimeoutError):
            raise BrowserError("The browser action failed or timed out. Refresh tabs and retry.") from None
        finally:
            self._action_lock.release()

    async def _fill_secret(self, page: Page, params: dict) -> dict:
        origin = normalize_origin(page.url)
        credentials = await asyncio.to_thread(self.vault.resolve, params["ref"], origin)
        self._saved(credentials["email"], credentials["password"])
        # Element handles are tied to the current document: a redirect cannot
        # cause a locator to silently retarget a different origin during fill.
        async with asyncio.timeout(20):
            email = await page.locator(params["email_selector"]).element_handle(timeout=10000)
            password = await page.locator(params["password_selector"]).element_handle(timeout=10000)
            if email is None or password is None:
                raise BrowserError("The login fields are not available on this page.")
            for element in (email, password):
                valid = await element.evaluate("""(element, origin) => {
                    const action = element.form?.action;
                    return location.origin === origin && element.tagName === 'INPUT'
                        && (!action || new URL(action, location.href).origin === origin);
                }""", origin)
                if not valid or normalize_origin(page.url) != origin:
                    raise BrowserError("The login fields or their destination do not match the saved site.")
            await email.fill(credentials["email"], timeout=10000)
            if normalize_origin(page.url) != origin:
                raise BrowserError("The page moved to another site; credentials were not completed.")
            await password.fill(credentials["password"], timeout=10000)
        return {"event": "credentials_filled", "ref": params["ref"], "origin": origin}

    async def _open(self, params: dict) -> dict:
        try:
            await asyncio.wait_for(self._action_lock.acquire(), timeout=QUEUE_TIMEOUT)
        except TimeoutError:
            raise RpcError(409, "busy", "The browser is busy. Try again shortly.") from None
        page = None
        created = False
        opened = False
        try:
            self._require_running()
            tab_id = params.get("tab")
            if tab_id is not None:
                page = self._pages.get(tab_id)
                if page is None or page.is_closed():
                    raise RpcError(400, "unknown_tab", "The requested tab is no longer available.")
            try:
                async with asyncio.timeout(NAVIGATION_TIMEOUT):
                    if page is None:
                        page = await self.context.new_page()
                        created = True
                        tab_id = self._register_page(page)
                    await page.goto(
                        params["url"], wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT * 1000
                    )
                    title = await self.actions.title(page)
                self._require_running()
                result = {
                    "event": "opened",
                    "browser": self.paths.browser,
                    "profile": str(self.paths.profile),
                    "tab_id": tab_id,
                    "url": public_url(page.url),
                    "title": title,
                    "instance_id": self.state.instance_id,
                }
                opened = True
                return result
            except (*browser_errors(), TimeoutError):
                raise RpcError(
                    503, "navigation_failed",
                    "Navigation failed. Check the address and network; the agent profile is preserved.",
                ) from None
            finally:
                # Failed new navigations must not leave misleading extra tabs behind.
                if created and page is not None and not opened:
                    try:
                        await asyncio.wait_for(page.close(), timeout=QUEUE_TIMEOUT)
                    except (*browser_errors(), TimeoutError):
                        pass
        finally:
            self._action_lock.release()


def _readiness(state: RuntimeState | None = None) -> None:
    message = {
        "ready": True, "instance_id": state.instance_id, "pid": state.pid,
    } if state is not None else {
        "ready": False,
        "error": "Could not start the browser daemon. Check the browser installation and agent profile availability.",
    }
    print(json.dumps(message), flush=True)
    # The launching client closes its pipe after this single handshake. Redirect the
    # descriptor too, so subprocess/native writes cannot raise a broken pipe later.
    with open(os.devnull, "w", encoding="utf-8") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())


async def run_daemon(paths: BrowserPaths, *, headless: bool, executable: Path | None) -> None:
    resolved = browser_executable(paths.browser, executable)
    prepare_runtime(paths)
    session = browser_session(paths, executable=resolved, headless=headless)
    context = await session.__aenter__()
    session_closed = False
    service = None
    runner = None
    registered_signals = []
    loop = asyncio.get_running_loop()

    async def close_session() -> None:
        nonlocal session_closed
        if not session_closed:
            session_closed = True
            await session.__aexit__(None, None, None)

    try:
        # Bind before choosing the runtime's port; the listening socket stays owned
        # throughout publication, with no close-and-rebind race.
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(socket.SOMAXCONN)
            sock.setblocking(False)
            state = RuntimeState(
                instance_id=uuid.uuid4().hex,
                pid=os.getpid(),
                port=sock.getsockname()[1],
                token=secrets.token_urlsafe(32),
                browser=paths.browser,
                headless=headless,
                executable=str(resolved) if resolved is not None else None,
                started_at=time.time(),
            )
            service = DaemonService(paths, state, context, close_session)
            logger = logging.getLogger("agent_browser.daemon.http")
            logger.handlers = [logging.NullHandler()]
            logger.propagate = False
            runner = web.AppRunner(
                create_app(state, service.dispatch), access_log=None, logger=logger,
                shutdown_timeout=5,
            )
            await runner.setup()
            await web.SockSite(runner, sock).start()
        except BaseException:
            sock.close()
            raise

        def on_signal(*_) -> None:
            loop.call_soon_threadsafe(service.request_shutdown)

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                try:
                    previous = signal.signal(signum, on_signal)
                except (OSError, ValueError):
                    continue
                registered_signals.append((signum, previous))
        service._require_running()
        write_state(paths, state)
        _readiness(state)
        await service.closed.wait()
    finally:
        for signum, previous in registered_signals:
            signal.signal(signum, previous)
        if service is not None:
            await asyncio.shield(service.request_shutdown())
        else:
            await close_session()
        if runner is not None:
            # aiohttp drains active handlers: stop returns only after browser close,
            # profile release and matching metadata removal, before HTTP teardown.
            await runner.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Internal Agent Browser background daemon")
    parser.add_argument("--browser", required=True, choices=("chrome", "brave", "chromium", "firefox"))
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--executable", type=Path)
    args = parser.parse_args()
    paths = BrowserPaths(args.home.expanduser().resolve(), args.browser)
    try:
        asyncio.run(run_daemon(paths, headless=args.headless, executable=args.executable))
    except (Exception, KeyboardInterrupt):
        _readiness()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
