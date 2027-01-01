"""Single-use, loopback-only credential entry outside the agent's tab registry."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from html import escape
from importlib.resources import files
import inspect
import json
import logging
import math
import secrets
import socket
from urllib.parse import urlsplit

from aiohttp import web

from .config import BrowserError
from .vault import normalize_origin


MAX_BODY_BYTES = 49152
MAX_EMAIL_CHARS = 512
MAX_PASSWORD_CHARS = 8192
_BODY_TIMEOUT = 5
_FAILURE = "Secret Box could not save the credentials. Reopen it and try again."
_QUIET_LOGGER = logging.Logger("agent_browser.secret_box.private", level=logging.CRITICAL + 1)


class _SecretSession:
    """One capability and one terminal operation; never place credentials in results."""

    def __init__(self, vault, origin: str, on_saved: Callable):
        self.vault = vault
        self.origin = origin
        self.on_saved = on_saved
        self.token = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(24)
        self.outcome = asyncio.get_running_loop().create_future()
        self.lock = asyncio.Lock()
        self.claimed = False
        self.stopped = False
        self.saving = None

    def finish(self, state: str) -> None:
        self.stopped = True
        # Once a save has begun it must be observed, not abandoned in a thread.
        if self.saving is None and not self.outcome.done():
            self.outcome.set_result({"state": state, "origin": self.origin})

    async def save(self, email: str, password: str) -> dict:
        try:
            ref = await asyncio.to_thread(self.vault.save, self.origin, email, password)
            notified = self.on_saved(email, password)
            if inspect.isawaitable(notified):
                await notified
            result = {"state": "saved", "ref": ref, "origin": self.origin}
            if not self.outcome.done():
                self.outcome.set_result(result)
            return result
        except Exception:
            # Neither backend errors nor input are safe to expose or log.
            if not self.outcome.done():
                self.outcome.set_exception(BrowserError(_FAILURE))
            raise BrowserError(_FAILURE) from None
        finally:
            self.stopped = True


def _reply(status: int, code: str) -> web.Response:
    return web.json_response({"ok": False, "error": code}, status=status)


def _one_header(request: web.Request, name: str) -> str | None:
    values = request.headers.getall(name, [])
    return values[0] if len(values) == 1 else None


def create_app(session: _SecretSession, *, port: int) -> web.Application:
    """Build the private HTTP protocol (also usable by loopback protocol tests)."""
    local_origin = f"http://127.0.0.1:{port}"
    expected_host = f"127.0.0.1:{port}"
    html = (
        files(__package__).joinpath("secret_box.html").read_text(encoding="utf-8")
        .replace("__SECRET_BOX_NONCE__", session.nonce)
        .replace("__SECRET_BOX_ORIGIN__", escape(session.origin, quote=True))
    )
    security_headers = {
        "Cache-Control": "no-store, max-age=0",
        "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Content-Security-Policy": (
            "default-src 'none'; img-src 'self'; "
            f"script-src 'nonce-{session.nonce}'; style-src 'nonce-{session.nonce}'; "
            f"connect-src {local_origin}; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
        ),
    }

    @web.middleware
    async def boundary(request, handler):
        if request.remote != "127.0.0.1" or _one_header(request, "Host") != expected_host:
            response = _reply(403, "invalid_host")
        elif request.query_string or request.raw_path != request.path:
            response = _reply(400, "invalid_path")
        elif any(name.lower() == "forwarded" or name.lower().startswith("x-forwarded-")
                 for name in request.headers):
            response = _reply(403, "invalid_proxy")
        else:
            try:
                response = await handler(request)
            except web.HTTPException:
                response = _reply(400, "invalid_request")
            except Exception:
                response = _reply(500, "request_failed")
        response.headers.update(security_headers)
        return response

    async def route(request: web.Request) -> web.Response:
        if request.path not in {"/", "/background.webp", "/save", "/cancel"}:
            return _reply(404, "not_found")
        if request.path in {"/", "/background.webp"}:
            if request.method != "GET":
                return _reply(405, "method_not_allowed")
            origins = request.headers.getall("Origin", [])
            if (origins and origins != [local_origin]) or request.headers.get("Sec-Fetch-Site") == "cross-site":
                return _reply(403, "invalid_origin")
            if session.stopped or session.claimed:
                return _reply(410, "closed")
            if request.path == "/background.webp":
                artwork = files(__package__).joinpath("secret_box_background.webp").read_bytes()
                return web.Response(body=artwork, content_type="image/webp")
            return web.Response(text=html, content_type="text/html", charset="utf-8")
        if request.method != "POST":
            return _reply(405, "method_not_allowed")
        if _one_header(request, "Origin") != local_origin:
            return _reply(403, "invalid_origin")
        token = _one_header(request, "X-Secret-Box-Token")
        if token is None or len(token) > 256 or not secrets.compare_digest(token.encode("utf-8", "surrogatepass"), session.token.encode("ascii")):
            return _reply(401, "unauthorized")
        if session.claimed or session.stopped:
            return _reply(409, "already_used")
        if _one_header(request, "Content-Type") != "application/json":
            return _reply(415, "invalid_content_type")
        if request.headers.getall("Content-Encoding", []):
            return _reply(415, "invalid_encoding")
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            return _reply(413, "body_too_large")
        try:
            async with asyncio.timeout(_BODY_TIMEOUT):
                data = bytearray()
                async for chunk in request.content.iter_chunked(4096):
                    if len(data) + len(chunk) > MAX_BODY_BYTES:
                        return _reply(413, "body_too_large")
                    data.extend(chunk)
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError
                    result[key] = value
                return result
            payload = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
        except (UnicodeError, ValueError, RecursionError):
            return _reply(400, "invalid_json")
        except TimeoutError:
            return _reply(408, "body_timeout")
        if not isinstance(payload, dict):
            return _reply(400, "invalid_fields")
        if request.path == "/cancel":
            if payload:
                return _reply(400, "invalid_fields")
        elif (set(payload) != {"email", "password"}
              or not isinstance(payload["email"], str)
              or not isinstance(payload["password"], str)
              or not 1 <= len(payload["email"]) <= MAX_EMAIL_CHARS
              or not payload["email"].strip()
              or not 1 <= len(payload["password"]) <= MAX_PASSWORD_CHARS):
            return _reply(400, "invalid_fields")
        if request.path == "/save":
            try:
                if "\x00" in payload["email"] or "\x00" in payload["password"]:
                    return _reply(400, "invalid_fields")
                payload["email"].encode("utf-8")
                payload["password"].encode("utf-8")
            except UnicodeError:
                return _reply(400, "invalid_fields")
        async with session.lock:
            if session.claimed or session.stopped:
                return _reply(409, "already_used")
            session.claimed = True
            if request.path == "/cancel":
                session.finish("cancelled")
                return web.json_response({"ok": True, "state": "cancelled"})
            session.saving = asyncio.create_task(session.save(payload["email"], payload["password"]))
        try:
            await asyncio.shield(session.saving)
        except BrowserError:
            return _reply(500, "save_failed")
        return web.json_response({"ok": True, "state": "saved"})

    app = web.Application(client_max_size=MAX_BODY_BYTES, middlewares=[boundary])
    app.router.add_route("*", "/{tail:.*}", route)
    return app


async def capture_secret(context, vault, origin: str, *, on_saved: Callable,
                         timeout: float = 180) -> dict:
    """Open a private credential window and return only a state and opaque ref."""
    origin = normalize_origin(origin)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise BrowserError("Secret Box timeout must be a finite positive number.")
    if context.browser is None:
        raise BrowserError("Secret Box requires a running headed browser.")
    session = _SecretSession(vault, origin, on_saved)
    runner = None
    private = None
    listener = None
    try:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        listener.setblocking(False)
        port = listener.getsockname()[1]
        runner = web.AppRunner(create_app(session, port=port), access_log=None,
                               logger=_QUIET_LOGGER, auto_decompress=False,
                               shutdown_timeout=2)
        await runner.setup()
        site = web.SockSite(runner, listener)
        await site.start()
        async with asyncio.timeout(timeout):
            private = await context.browser.new_context(
                viewport={"width": 480, "height": 660},
                accept_downloads=False,
                service_workers="block",
            )
            private.on("close", lambda *_: session.finish("cancelled"))
            local_origin = f"http://127.0.0.1:{port}"

            async def local_only(route):
                target = urlsplit(route.request.url)
                if (f"{target.scheme}://{target.netloc}" == local_origin
                        and target.path in {"/", "/background.webp", "/save", "/cancel"} and not target.query):
                    await route.continue_()
                else:
                    await route.abort()

            await private.route("**/*", local_only)
            page = await private.new_page()
            page.on("close", lambda *_: session.finish("cancelled"))
            await page.goto(f"{local_origin}/#{session.token}", wait_until="domcontentloaded",
                            timeout=min(timeout * 1000, 30000))
            return await asyncio.shield(session.outcome)
    except TimeoutError:
        session.finish("expired")
        if session.saving is not None:
            await asyncio.shield(session.saving)
        return await asyncio.shield(session.outcome)
    except asyncio.CancelledError:
        session.finish("cancelled")
        if session.saving is not None:
            with suppress(BrowserError):
                await asyncio.shield(session.saving)
        raise
    except BrowserError:
        raise
    except Exception:
        if session.outcome.done() and not session.outcome.cancelled():
            return await asyncio.shield(session.outcome)
        if session.saving is not None:
            await asyncio.shield(session.saving)
            return await asyncio.shield(session.outcome)
        raise BrowserError("Secret Box could not open. Use a headed browser and try again.") from None
    finally:
        session.stopped = True
        if session.saving is not None:
            with suppress(BrowserError):
                await asyncio.shield(session.saving)
        if private is not None:
            with suppress(Exception):
                await private.close()
        if runner is not None:
            with suppress(Exception):
                await runner.cleanup()
        if listener is not None:
            listener.close()
        # Retrieve failures even if a window closed while a save was finishing.
        if session.outcome.done() and not session.outcome.cancelled():
            session.outcome.exception()
