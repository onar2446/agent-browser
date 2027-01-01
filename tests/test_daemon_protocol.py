"""Real loopback HTTP boundary tests; no browser actions are mocked as successes."""

import asyncio
from contextlib import asynccontextmanager
import json
import socket

from aiohttp.test_utils import TestClient, TestServer
import pytest

from agent_browser.daemon import MAX_BODY_BYTES, create_app, public_url
from agent_browser.runtime import PROTOCOL_VERSION, RuntimeState


SECRET_MARKER = "private-value-must-not-appear"


@asynccontextmanager
async def protocol_server():
    calls = []

    async def reject_dispatch(operation, params):
        calls.append((operation, params))
        raise RuntimeError(SECRET_MARKER)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    state = RuntimeState(
        instance_id="a" * 32,
        pid=123,
        port=sock.getsockname()[1],
        token="test-authentication-token-" + "b" * 32,
        browser="chrome",
        headless=True,
        executable=None,
        started_at=1.0,
    )
    app = create_app(state, reject_dispatch)
    server = TestServer(
        app,
        host="127.0.0.1",
        port=state.port,
        socket_factory=lambda *args, **kwargs: sock,
    )
    async with TestClient(server) as client:
        yield client, state, calls


def envelope(state, **changes):
    value = {
        "version": PROTOCOL_VERSION,
        "instance_id": state.instance_id,
        "operation": "status",
        "params": {},
    }
    value.update(changes)
    return value


def headers(state, **changes):
    value = {
        "Authorization": f"Bearer {state.token}",
        "Host": f"127.0.0.1:{state.port}",
        "Content-Type": "application/json",
    }
    value.update(changes)
    return value


async def assert_error(response, status, code, state):
    assert response.status == status
    text = await response.text()
    assert state.token not in text
    assert SECRET_MARKER not in text
    result = json.loads(text)
    assert set(result) == {"ok", "error"}
    assert result["ok"] is False
    assert set(result["error"]) == {"code", "message"}
    assert result["error"]["code"] == code
    assert not any(name.lower().startswith("access-control-") for name in response.headers)


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic wrong", "bearer wrong", ""])
def test_authentication_rejects_without_dispatch(authorization):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            request_headers = headers(state)
            if authorization is None:
                del request_headers["Authorization"]
            else:
                request_headers["Authorization"] = authorization
            response = await client.post("/rpc", headers=request_headers, json=envelope(state))
            await assert_error(response, 401, "unauthorized", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("origin", ["", "null", "http://127.0.0.1", "https://example.invalid"])
def test_every_origin_is_forbidden(origin):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            response = await client.post(
                "/rpc", headers=headers(state, Origin=origin), json=envelope(state)
            )
            await assert_error(response, 403, "forbidden_origin", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("host", ["localhost:1234", "127.0.0.1", "127.0.0.1:1", "[::1]:1234", "example.invalid"])
def test_host_must_match_bound_loopback_address(host):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            response = await client.post(
                "/rpc", headers=headers(state, Host=host), json=envelope(state)
            )
            await assert_error(response, 403, "invalid_host", state)
            assert calls == []

    asyncio.run(exercise())


def test_duplicate_authentication_is_rejected():
    async def exercise():
        async with protocol_server() as (client, state, calls):
            request_headers = list(headers(state).items())
            request_headers.append(("Authorization", f"Bearer {state.token}"))
            response = await client.post("/rpc", headers=request_headers, json=envelope(state))
            await assert_error(response, 401, "unauthorized", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(("changes", "status", "code"), [
    ({"version": 2}, 400, "protocol_version"),
    ({"version": True}, 400, "protocol_version"),
    ({"version": "1"}, 400, "protocol_version"),
    ({"instance_id": "c" * 32}, 409, "wrong_instance"),
    ({"instance_id": []}, 400, "invalid_request"),
    ({"operation": "cookies"}, 400, "unknown_operation"),
    ({"operation": SECRET_MARKER}, 400, "unknown_operation"),
    ({"operation": []}, 400, "invalid_request"),
    ({"params": []}, 400, "invalid_request"),
    ({"params": {"profile": SECRET_MARKER}}, 400, "invalid_request"),
    ({"operation": "tabs", "params": {"extra": True}}, 400, "invalid_request"),
    ({"operation": "stop", "params": {"force": True}}, 400, "invalid_request"),
    ({"operation": "open", "params": {}}, 400, "invalid_request"),
    ({"operation": "open", "params": {"url": 42}}, 400, "invalid_request"),
    ({"operation": "open", "params": {"url": "about:blank", "tab": False}}, 400, "invalid_request"),
    ({"operation": "open", "params": {"url": "about:blank", "context": "other"}}, 400, "invalid_request"),
    ({"operation": "open", "params": {"url": "javascript:" + SECRET_MARKER}}, 400, "invalid_url"),
    ({"operation": "open", "params": {"url": "https://user:" + SECRET_MARKER + "@example.invalid/"}}, 400, "invalid_url"),
    ({"operation": "open", "params": {"url": "https://example.invalid:99999/"}}, 400, "invalid_url"),
])
def test_envelope_and_operation_validation(changes, status, code):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            response = await client.post(
                "/rpc", headers=headers(state), json=envelope(state, **changes)
            )
            await assert_error(response, status, code, state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("body", [
    "not json " + SECRET_MARKER,
    "[]",
    "null",
    '{"version":NaN}',
    '{"version":Infinity}',
    "[" * 2000 + "]" * 2000,
    b"\xff",
])
def test_invalid_json_is_safe_and_never_dispatched(body):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            response = await client.post("/rpc", headers=headers(state), data=body)
            await assert_error(response, 400, "invalid_request", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("duplicate", ["envelope", "params"])
def test_duplicate_keys_cannot_override_validated_fields(duplicate):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            if duplicate == "envelope":
                body = json.dumps(envelope(state))
                body = body[:-1] + ',"version":1}'
            else:
                body = json.dumps(envelope(state, operation="open"))
                body = body.replace('"params": {}', '"params": {"url":"about:blank","url":"about:blank"}')
            response = await client.post("/rpc", headers=headers(state), data=body)
            await assert_error(response, 400, "invalid_request", state)
            assert calls == []

    asyncio.run(exercise())


def test_extra_envelope_fields_cannot_choose_another_profile():
    async def exercise():
        async with protocol_server() as (client, state, calls):
            body = envelope(state, profile=SECRET_MARKER)
            response = await client.post("/rpc", headers=headers(state), json=body)
            await assert_error(response, 400, "invalid_request", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("field", ["version", "instance_id", "operation", "params"])
def test_missing_fields_are_rejected(field):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            body = envelope(state)
            del body[field]
            response = await client.post("/rpc", headers=headers(state), json=body)
            await assert_error(response, 400, "invalid_request", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(("method", "path", "content_type"), [
    ("GET", "/rpc", "application/json"),
    ("OPTIONS", "/rpc", "application/json"),
    ("POST", "/elsewhere", "application/json"),
    ("POST", "/rpc?token=" + SECRET_MARKER, "application/json"),
    ("POST", "/rpc", "text/plain"),
])
def test_only_json_post_rpc_is_accepted(method, path, content_type):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            request_headers = headers(state)
            request_headers["Content-Type"] = content_type
            response = await client.request(
                method, path, headers=request_headers, data=json.dumps(envelope(state))
            )
            await assert_error(response, 400, "invalid_request", state)
            assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("chunked", [False, True])
def test_oversized_bodies_are_rejected_without_dispatch(chunked):
    async def exercise():
        async with protocol_server() as (client, state, calls):
            body = b" " * (MAX_BODY_BYTES + 1)

            async def chunks():
                yield body[:8192]
                yield body[8192:]

            response = await client.post(
                "/rpc", headers=headers(state), data=chunks() if chunked else body
            )
            await assert_error(response, 413, "request_too_large", state)
            assert calls == []

    asyncio.run(exercise())


def test_exact_maximum_body_is_not_rejected_as_oversized():
    async def exercise():
        async with protocol_server() as (client, state, calls):
            body = json.dumps(envelope(state)).encode("utf-8")
            body += b" " * (MAX_BODY_BYTES - len(body))
            response = await client.post("/rpc", headers=headers(state), data=body)
            # A rejecting dispatcher proves validation completed without inventing
            # any successful browser action.
            await assert_error(response, 503, "unavailable", state)
            assert calls == [("status", {})]

    asyncio.run(exercise())


def test_dispatch_exceptions_do_not_expose_raw_browser_errors():
    async def exercise():
        async with protocol_server() as (client, state, calls):
            for _ in range(2):
                response = await client.post("/rpc", headers=headers(state), json=envelope(state))
                await assert_error(response, 503, "unavailable", state)
            assert calls == [("status", {}), ("status", {})]

    asyncio.run(exercise())


@pytest.mark.parametrize(("value", "expected"), [
    ("https://user:private@example.invalid/a?secret=private#private", "https://example.invalid/a"),
    ("http://[::1]:8080/a?private#private", "http://[::1]:8080/a"),
    ("https://example.invalid/", "https://example.invalid/"),
    ("about:blank", "about:blank"),
    ("file:///private/profile", ""),
    ("https://example.invalid:99999/private", ""),
])
def test_public_urls_omit_private_components(value, expected):
    assert public_url(value) == expected
