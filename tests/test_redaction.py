"""Redaction tests cover real encodings, untrusted JSON, and bounded output."""

import html
import json
import re
from urllib.parse import quote, quote_plus

import pytest

from agent_browser.config import BrowserError
from agent_browser import redaction as redaction_module
from agent_browser.redaction import Redactor


MASK = "[REDACTED]"
REF = "secret_" + "deadbeef" * 6


def test_nested_json_preserves_public_schema_and_does_not_mutate_input():
    redactor = Redactor()
    redactor.add("synthetic-private-value")
    original = {
        "instance_id": "1234567890abcdef" * 2,
        "tab_id": "tab_1234", "event": "snapshot", "browser": "brave",
        "items": ["synthetic-private-value", {"text": "before synthetic-private-value after"}],
        "count": 2, "ready": True, "nothing": None,
    }
    clean = redactor.redact(original)
    assert clean == {
        "instance_id": "1234567890abcdef" * 2,
        "tab_id": "tab_1234", "event": "snapshot", "browser": "brave",
        "items": [MASK, {"text": f"before {MASK} after"}],
        "count": 2, "ready": True, "nothing": None,
    }
    assert original["items"][0] == "synthetic-private-value"
    assert "synthetic-private-value" not in json.dumps(clean)


SECRET = "Sëc<>&\"'/\\ 42+%"
ENCODINGS = [
    SECRET,
    quote(SECRET, safe=""),
    quote_plus(SECRET, safe=""),
    quote(quote(SECRET, safe=""), safe=""),
    quote(quote_plus(SECRET, safe=""), safe=""),
    html.escape(SECRET),
    html.escape(SECRET, quote=False),
    html.escape(SECRET).replace("&#x27;", "&#39;"),
    html.escape(SECRET).replace("&#x27;", "&apos;"),
    json.dumps(SECRET, ensure_ascii=True)[1:-1],
    json.dumps(SECRET, ensure_ascii=False)[1:-1],
    json.dumps(SECRET, ensure_ascii=True)[1:-1].replace("/", "\\/"),
    json.dumps(json.dumps(SECRET, ensure_ascii=True)[1:-1])[1:-1],
    re.sub(r"%[0-9A-Fa-f]{2}", lambda match: match[0].lower(), quote(SECRET, safe="")),
]


@pytest.mark.parametrize("encoded", ENCODINGS)
def test_known_secret_encodings_are_scrubbed_inside_larger_strings(encoded):
    redactor = Redactor()
    redactor.add(SECRET)
    assert redactor.redact(f"before {encoded} after") == f"before {MASK} after"


def test_overlapping_secrets_are_matched_longest_first_and_new_values_take_effect():
    redactor = Redactor()
    redactor.add("private", "private-longer")
    assert redactor.redact("private-longer / private") == f"{MASK} / {MASK}"
    redactor.add("newly-registered")
    assert redactor.redact("private-longer newly-registered") == f"{MASK} {MASK}"
    redactor.add("private", "")
    assert redactor.redact("private") == MASK


@pytest.mark.parametrize(("secret", "expected_value"), [
    ("synthetic-private-value", "safe"),
    ("synthetic-private-key", MASK),
    ("password", MASK),
])
def test_known_secret_in_dynamic_dictionary_key_is_not_leaked(secret, expected_value):
    redactor = Redactor()
    redactor.add(secret)
    assert redactor.redact({f"prefix-{secret}": "safe"}) == {f"prefix-{MASK}": expected_value}


@pytest.mark.parametrize("email", [
    "person@example.test", "person+label@sub.example.test", "o'reilly@example.test",
    "أحمد@example.test", "person%40example.test", "local@localhost",
])
def test_unregistered_email_patterns_are_scrubbed(email):
    clean = Redactor().redact({"text": f"Account: {email}"})
    assert clean == {"text": f"Account: {MASK}"}


@pytest.mark.parametrize("value", [
    "Bearer syntheticCredential123+/=", "bearer syntheticCredential123",
    "Basic dXNlcjpwYXNzd29yZA==",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.synthetic_signature",
])
def test_unregistered_bearer_basic_and_jwt_like_credentials_are_scrubbed(value):
    assert Redactor().redact(f"before {value} after") == f"before {MASK} after"


@pytest.mark.parametrize("field", [
    "password", "PASSWORD", "current-password", "passphrase", "passwd", "access_token",
    "refreshToken", "Authorization", "Proxy-Authorization", "Cookie", "Set-Cookie",
    "apiKey", "client_secret", "credentials", "private_key",
])
@pytest.mark.parametrize("value", ["unregistered-private-value", 12345, {"nested": "unregistered-private-value"}, ["unregistered-private-value"]])
def test_unknown_sensitive_field_values_are_fully_replaced(field, value):
    assert Redactor().redact({field: value, "instance_id": "safe-instance"}) == {
        field: MASK, "instance_id": "safe-instance"
    }


@pytest.mark.parametrize("text", [
    "password=unregistered-private-value", "token: unregistered-private-value",
    'api_key="unregistered-private-value"', "client text password:'unregistered-private-value'",
    '{"password":"unregistered-private-value"}',
    "Authorization: Custom unregistered-private-value", "Cookie: sid=unregistered-private-value; other=value",
    "Set-Cookie: sid=unregistered-private-value; HttpOnly; Secure",
])
def test_unstructured_auth_assignments_and_headers_are_scrubbed(text):
    clean = Redactor().redact(text)
    assert "unregistered-private-value" not in clean
    assert MASK in clean


@pytest.mark.parametrize(("url", "expected"), [
    ("https://example.test/login?email=private%40example.test&code=private#state-private", "https://example.test/login"),
    ("https://example.test/#private-fragment", "https://example.test/"),
    ("https://example.test/path?", "https://example.test/path"),
    ("https://private-user:private-password@example.test:8443/path?token=private", "https://example.test:8443/path"),
    ("https://[::1]:8443/path?code=private#private", "https://[::1]:8443/path"),
    ("wss://example.test/stream?token=private", "wss://example.test/stream"),
    ("/login?token=private#state", "/login"),
    ("//example.test/login?token=private#state", "//example.test/login"),
])
def test_url_queries_fragments_and_embedded_credentials_are_removed(url, expected):
    assert Redactor().redact({"url": url}) == {"url": expected}


def test_malformed_url_fails_closed_instead_of_echoing_auth_material():
    assert Redactor().redact("https://private:private@[broken?token=private") == MASK


def test_urls_are_sanitized_before_a_known_value_can_break_their_scheme():
    redactor = Redactor()
    redactor.add("https")
    clean = redactor.redact("https://example.test/path?unregistered=private-value#private-fragment")
    assert "private-value" not in clean
    assert "private-fragment" not in clean
    assert clean == MASK


@pytest.mark.parametrize("secret", [
    "https://private.example/path?private=value",
    'https://private.example/path?private="quoted-value"',
    "/private/path?private=value",
    "password",
])
def test_known_secret_and_structural_scrubbing_cannot_hide_one_another(secret):
    redactor = Redactor()
    redactor.add(secret)
    text = secret if "?" in secret else "password=unregistered-private-value"
    assert redactor.redact(text) == MASK


def test_opaque_references_survive_even_when_their_hex_contains_known_values():
    redactor = Redactor()
    redactor.add("dead", "beef")
    original = {"ref": REF, "secret_ref": REF, "token": REF, "text": f"Use {REF}", "password": REF}
    assert redactor.redact(original) == original
    assert redactor.redact(f"token={REF}") == f"token={REF}"
    assert redactor.redact(f"dead {REF} beef") == f"{MASK} {REF} {MASK}"


def test_a_registered_private_value_that_looks_like_a_ref_is_not_a_public_surrogate():
    redactor = Redactor()
    redactor.add(REF)
    assert redactor.redact({"password": REF, "text": REF}) == {"password": MASK, "text": MASK}


def test_generic_auth_syntax_does_not_mistake_arbitrary_secret_prefix_for_public_reference():
    assert Redactor().redact({"token": "secret_real_password_not_a_reference"}) == {"token": MASK}


def test_redaction_is_idempotent_for_normal_output_and_public_refs():
    redactor = Redactor()
    redactor.add("synthetic-private-value", "dead")
    original = {
        "ref": REF, "text": "synthetic-private-value person@example.test",
        "url": "https://example.test/?token=private#private", "password": "unregistered-value",
    }
    clean = redactor.redact(original)
    assert redactor.redact(clean) == clean


def test_vault_secrets_can_initialize_redactor_after_restart(tmp_path):
    from cryptography.fernet import Fernet
    from agent_browser.config import BrowserPaths
    from agent_browser.vault import Vault

    paths = BrowserPaths(home=tmp_path / "agent-data", browser="chrome")
    key = Fernet.generate_key()
    ref = Vault(paths, key_provider=lambda: key).save(
        "https://example.test", "private@example.test", "persistent-private-password"
    )
    restarted = Vault(paths, key_provider=lambda: key)
    redactor = Redactor()
    redactor.add(*restarted.secrets())
    clean = redactor.redact({"text": "persistent-private-password private@example.test", "ref": ref})
    assert clean == {"text": MASK, "ref": ref}


@pytest.mark.parametrize("invalid", [None, 4, b"private", "x" * 8193])
def test_invalid_secret_registration_has_safe_error_and_is_atomic(invalid):
    redactor = Redactor()
    redactor.add("already-registered")
    with pytest.raises(BrowserError) as error:
        redactor.add("not-registered", invalid)
    assert "already-registered" not in str(error.value)
    assert "not-registered" not in str(error.value)
    assert redactor.redact("already-registered not-registered") == f"{MASK} not-registered"


def test_registration_count_bound_does_not_partially_register_batch(monkeypatch):
    monkeypatch.setattr(redaction_module, "_MAX_VALUES", 2)
    redactor = Redactor()
    redactor.add("first-private")
    with pytest.raises(BrowserError):
        redactor.add("second-private", "third-private")
    assert redactor.redact("first-private second-private third-private") == f"{MASK} second-private third-private"


def test_encoded_pattern_bound_fails_closed_without_partially_registering(monkeypatch):
    monkeypatch.setattr(redaction_module, "_MAX_PATTERN", 16)
    redactor = Redactor()
    with pytest.raises(BrowserError):
        redactor.add("longer-than-the-pattern-budget")
    assert redactor.redact("longer-than-the-pattern-budget") == "longer-than-the-pattern-budget"


def test_oversized_strings_and_containers_are_replaced_not_truncated():
    redactor = Redactor()
    assert redactor.redact("prefix" + "x" * redaction_module._MAX_TEXT + "unregistered-private-tail") == MASK
    assert redactor.redact(["unregistered-private-tail"] * (redaction_module._MAX_CONTAINER + 1)) == MASK


def test_recursion_cycles_and_unusual_objects_never_call_repr_or_leak_raw_errors():
    class Unsafe:
        def __repr__(self):
            raise AssertionError("private-repr-must-never-be-called")

    cycle = []
    cycle.append(cycle)
    redactor = Redactor()
    assert redactor.redact(cycle) == [MASK]
    assert redactor.redact(Unsafe()) == MASK
    assert redactor.redact(RuntimeError("private-error-detail")) == MASK


def test_depth_limit_hides_unvisited_tail_and_returns_serializable_json():
    value = "unregistered-private-tail"
    for _ in range(redaction_module._MAX_DEPTH + 4):
        value = [value]
    clean = Redactor().redact(value)
    assert "unregistered-private-tail" not in json.dumps(clean)
    assert MASK in json.dumps(clean)


def test_total_text_and_node_limits_hide_unvisited_values(monkeypatch):
    monkeypatch.setattr(redaction_module, "_MAX_TOTAL_TEXT", 32)
    redactor = Redactor()
    assert redactor.redact(["a" * 20, "private-tail" * 2]) == ["a" * 20, MASK]
    monkeypatch.setattr(redaction_module, "_MAX_NODES", 2)
    assert redactor.redact(["safe", "private-tail"]) == ["safe", MASK]


def test_non_json_primitives_are_replaced_without_nonfinite_or_oversized_numbers():
    redactor = Redactor()
    clean = redactor.redact([float("nan"), float("inf"), -float("inf"), 1 << 5000, {"private"}, (1, False, None), 3.5])
    assert clean == [MASK, MASK, MASK, MASK, MASK, [1, False, None], 3.5]
    json.dumps(clean, allow_nan=False)
    assert redactor.redact({object(): "private-value", "safe": 1}) == {"safe": 1}


def test_shared_noncyclic_objects_are_redacted_each_time_without_mutation():
    redactor = Redactor()
    redactor.add("private-value")
    shared = {"text": "private-value"}
    assert redactor.redact([shared, shared]) == [{"text": MASK}, {"text": MASK}]
    assert shared == {"text": "private-value"}
