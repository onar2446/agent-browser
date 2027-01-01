"""Vault persistence/security tests use real Fernet and injected keys, not native services."""

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import stat
import sys
from types import SimpleNamespace

from cryptography.fernet import Fernet
import pytest

from agent_browser.config import BrowserError, BrowserPaths
from agent_browser import vault as vault_module
from agent_browser.vault import Vault, normalize_origin


@pytest.fixture
def paths(tmp_path):
    return BrowserPaths(home=tmp_path / "agent-data", browser="chrome")


@pytest.fixture
def key():
    return base64.urlsafe_b64encode(bytes(range(32)))


@pytest.fixture
def vault(paths, key):
    return Vault(paths, key_provider=lambda: key)


def test_unused_vault_does_not_need_keyring_or_create_storage(paths):
    def unavailable():
        raise AssertionError("An unused vault must not request its encryption key")

    vault = Vault(paths, key_provider=unavailable)
    assert vault.list() == []
    assert vault.secrets() == []
    assert not paths.home.exists()


@pytest.mark.parametrize(("url", "origin"), [
    ("https://EXAMPLE.test:443/login?email=private#state", "https://example.test"),
    ("HTTPS://BÜCHER.example/login", "https://xn--bcher-kva.example"),
    ("https://faß.example", "https://xn--fa-hia.example"),
    ("https://fass.example", "https://fass.example"),
    ("https://example.test.", "https://example.test."),
    ("https://example.test:8443/", "https://example.test:8443"),
    ("https://[2001:0db8::1]:443/login", "https://[2001:db8::1]"),
    ("https://[::ffff:127.0.0.1]/login", "https://[::ffff:127.0.0.1]"),
    ("http://[::1]:8080/login", "http://[::1]:8080"),
    ("http://[0:0:0:0:0:0:0:1]/", "http://[::1]"),
    ("http://127.0.0.2:80/", "http://127.0.0.2"),
    ("http://LOCALHOST:8000/", "http://localhost:8000"),
])
def test_normalize_origin_uses_exact_host_scheme_and_effective_port(url, origin):
    assert normalize_origin(url) == origin


@pytest.mark.parametrize("url", [
    "", None, 4, "https://", "example.test", "file:///private/file", "javascript:alert(1)",
    "http://example.test", "http://localhost.evil.test", "http://127.0.0.1.evil.test",
    "http://[::ffff:127.0.0.1]", "http://[::ffff:7f00:1]:8080/login",
    "http://[0:0:0:0:0:ffff:7fff:fffe]", "https://user:private@example.test/login",
    "https://user@example.test", "https://example.test\\@evil.test", "https://example.test:0",
    "https://example.test:65536", "https://example.test:", "https://example.test:invalid",
    "https://exa mple.test", " https://example.test", "https://example.test\n",
    "https://example.test/\0", "https://example.test/%s" % ("x" * 8192),
    "https://bad_label.example", "https://[fe80::1%25eth0]", "https://%65xample.test",
    "https://[v1.test]", "https://example..test", "https://\ud800.example",
])
def test_unsafe_origin_is_rejected_without_echoing_it(url):
    with pytest.raises(BrowserError) as error:
        normalize_origin(url)
    assert "private" not in str(error.value)
    assert "evil.test" not in str(error.value)


def test_whole_vault_is_authenticated_encrypted_and_survives_restart(paths, key, vault):
    email = "synthetic.person@example.test"
    password = "synthetic-not-a-real-password-<>&\""
    origin = "https://example.test"
    ref = vault.save(origin, email, password)
    assert ref.startswith("secret_")
    encrypted = vault._file.read_bytes()
    for private in (origin, email, password, ref, key.decode()):
        assert private.encode() not in encrypted
        assert private not in repr(vault)
    document = json.loads(Fernet(key).decrypt(encrypted))
    assert document["entries"][ref] == {"origin": origin, "email": email, "password": password}
    restarted = Vault(paths, key_provider=lambda: key)
    assert restarted.resolve(ref, "https://EXAMPLE.test:443/") == {"email": email, "password": password}
    assert restarted.list() == [{"ref": ref, "origin": origin}]
    assert restarted.secrets() == [email, password]


def test_each_capture_retains_older_reference_until_explicit_deletion(vault):
    old = vault.save("https://example.test", "first@example.test", "first-password")
    new = vault.save("https://example.test/", "next@example.test", "second-password")
    assert new != old
    assert vault.resolve(old, "https://example.test")["password"] == "first-password"
    assert vault.resolve(new, "https://example.test")["password"] == "second-password"
    vault.delete(old)
    with pytest.raises(BrowserError):
        vault.resolve(old, "https://example.test")
    assert vault.list() == [{"ref": new, "origin": "https://example.test"}]
    assert "first-password" not in vault.secrets()
    vault.delete(new)
    assert vault.list() == []
    assert vault.secrets() == []


@pytest.mark.parametrize("other", [
    "https://sub.example.test", "https://example.test.evil.test", "https://example.test:8443",
    "https://example.test.", "https://other.test", "http://example.test",
])
def test_reference_never_grants_another_origin(vault, other):
    ref = vault.save("https://example.test", "private@example.test", "private-password")
    with pytest.raises(BrowserError) as error:
        vault.resolve(ref, other)
    assert "private" not in str(error.value)
    assert "evil.test" not in str(error.value)


def test_nontransitional_idna_does_not_grant_ascii_lookalike_origin(vault):
    ref = vault.save("https://faß.example", "person@example.test", "test-password")
    with pytest.raises(BrowserError):
        vault.resolve(ref, "https://fass.example")
    assert vault.resolve(ref, "https://xn--fa-hia.example")["password"] == "test-password"


@pytest.mark.parametrize("origin", [
    "https://example.test/login", "https://example.test?", "https://example.test#",
    "https://example.test/?query=private", "https://example.test/#private",
])
def test_save_and_resolve_require_origin_only(vault, paths, origin):
    with pytest.raises(BrowserError):
        vault.save(origin, "person@example.test", "private-password")
    assert not paths.home.exists()
    ref = vault.save("https://example.test", "person@example.test", "private-password")
    with pytest.raises(BrowserError):
        vault.resolve(ref, origin)


@pytest.mark.parametrize(("email", "password"), [
    ("", "private-password"), ("person@example.test", ""), (None, "private-password"),
    ("person@example.test", None), (True, "private-password"), ("person@example.test", b"private"),
    ("x" * 513, "private-password"), ("person@example.test", "x" * 8193),
    ("person\0@example.test", "private-password"), ("person@example.test", "private\0password"),
    ("\ud800", "private-password"), ("person@example.test", "\ud800"),
])
def test_invalid_credentials_are_rejected_before_storage(vault, paths, email, password):
    with pytest.raises(BrowserError) as error:
        vault.save("https://example.test", email, password)
    assert "private-password" not in str(error.value)
    assert not paths.home.exists()


def test_capture_limits_and_password_whitespace_are_preserved(vault):
    email = "x" * 512
    password = " " + "é" * 8190 + " "
    ref = vault.save("http://127.0.0.1:8000", email, password)
    assert vault.resolve(ref, "http://127.0.0.1:8000") == {"email": email, "password": password}


@pytest.mark.parametrize("ref", [None, "", "secret_../../private", "secret_deadbeef", "secret_" + "g" * 48, 4])
def test_invalid_references_are_safe_and_do_not_initialize(vault, paths, ref):
    for operation in (lambda: vault.resolve(ref, "https://example.test"), lambda: vault.delete(ref)):
        with pytest.raises(BrowserError) as error:
            operation()
        assert "../../private" not in str(error.value)
    assert not paths.home.exists()


def test_unknown_reference_does_not_initialize_or_hide_existing_entries(vault, paths):
    unknown = "secret_" + "0" * 48
    with pytest.raises(BrowserError):
        vault.delete(unknown)
    with pytest.raises(BrowserError):
        vault.resolve(unknown, "https://example.test")
    assert not paths.home.exists()
    ref = vault.save("https://example.test", "person@example.test", "private-password")
    with pytest.raises(BrowserError):
        vault.delete(unknown)
    assert vault.resolve(ref, "https://example.test")["password"] == "private-password"


def test_corrupt_ciphertext_is_never_overwritten_by_any_operation(vault):
    ref = vault.save("https://example.test", "private@example.test", "private-password")
    encrypted = bytearray(vault._file.read_bytes())
    encrypted[len(encrypted) // 2] ^= 1
    corrupted = bytes(encrypted)
    vault._file.write_bytes(corrupted)
    for operation in (
        vault.list, vault.secrets, lambda: vault.resolve(ref, "https://example.test"),
        lambda: vault.save("https://other.test", "new@example.test", "new-password"), lambda: vault.delete(ref),
    ):
        with pytest.raises(BrowserError) as error:
            operation()
        assert "private" not in str(error.value)
        assert vault._file.read_bytes() == corrupted


def test_wrong_key_fails_authentication_without_rekeying(paths, vault):
    vault.save("https://example.test", "person@example.test", "private-password")
    before = vault._file.read_bytes()
    wrong = Vault(paths, key_provider=lambda: base64.urlsafe_b64encode(b"z" * 32))
    with pytest.raises(BrowserError):
        wrong.save("https://other.test", "other@example.test", "other-password")
    assert vault._file.read_bytes() == before


@pytest.mark.parametrize("plaintext", [
    b"not json", b"\xff", b"[]", b"{}", b'{"version":1,"version":1,"entries":{}}',
    b'{"version":true,"entries":{}}', b'{"version":2,"entries":{}}',
    b'{"version":1,"entries":{},"unknown":0}', b'{"version":1,"entries":[]}',
    b'{"version":1,"entries":{"private":{}}}',
    json.dumps({"version": 1, "entries": {"secret_" + "0" * 48: {
        "origin": "https://EXAMPLE.test", "email": "private@example.test", "password": "private-password"
    }}}).encode(),
    json.dumps({"version": 1, "entries": {"secret_" + "0" * 48: {
        "origin": "https://example.test", "email": "private@example.test", "password": ""
    }}}).encode(),
    b"[" * 1100 + b"]" * 1100,
])
def test_authenticated_but_malformed_payload_is_not_silently_reset(vault, key, plaintext):
    vault.save("https://example.test", "person@example.test", "old-password")
    encrypted = Fernet(key).encrypt(plaintext)
    vault._file.write_bytes(encrypted)
    with pytest.raises(BrowserError) as error:
        vault.save("https://new.test", "new@example.test", "new-password")
    assert "private" not in str(error.value)
    assert vault._file.read_bytes() == encrypted


def test_oversized_ciphertext_is_rejected_before_key_access(vault, paths):
    vault.save("https://example.test", "person@example.test", "private-password")
    oversized = b"x" * (vault_module._MAX_CIPHER_BYTES + 1)
    vault._file.write_bytes(oversized)

    def unavailable():
        raise AssertionError("Oversized ciphertext must not request a key")

    restarted = Vault(paths, key_provider=unavailable)
    with pytest.raises(BrowserError):
        restarted.list()
    assert vault._file.read_bytes() == oversized


def test_full_vault_rejects_new_capture_without_losing_old_entries(vault, key, monkeypatch):
    monkeypatch.setattr(vault_module, "_MAX_RECORDS", 1)
    ref = vault.save("https://example.test", "person@example.test", "old-password")
    before = vault._file.read_bytes()
    with pytest.raises(BrowserError):
        vault.save("https://other.test", "other@example.test", "new-password")
    assert vault._file.read_bytes() == before
    assert vault.resolve(ref, "https://example.test")["password"] == "old-password"


def test_failed_atomic_replace_preserves_previous_encrypted_data_and_cleans_temporary(vault, monkeypatch):
    ref = vault.save("https://example.test", "person@example.test", "old-password")
    before = vault._file.read_bytes()

    def fail_replace(*args):
        raise OSError("raw-private-provider-detail")

    monkeypatch.setattr(vault_module.os, "replace", fail_replace)
    with pytest.raises(BrowserError) as error:
        vault.save("https://other.test", "other@example.test", "new-password")
    assert "raw-private" not in str(error.value)
    assert vault._file.read_bytes() == before
    assert not list(vault._directory.glob("*.tmp"))
    assert vault.resolve(ref, "https://example.test")["password"] == "old-password"


def test_concurrent_instances_do_not_lose_updates(paths, key):
    def capture(index):
        return Vault(paths, key_provider=lambda: key).save(
            "https://example.test", f"person{index}@example.test", f"password-{index}"
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        refs = list(pool.map(capture, range(12)))
    restarted = Vault(paths, key_provider=lambda: key)
    assert {entry["ref"] for entry in restarted.list()} == set(refs)
    for index, ref in enumerate(refs):
        assert restarted.resolve(ref, "https://example.test")["password"] == f"password-{index}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes; Windows uses the existing private-DACL implementation")
def test_private_permissions_and_nonprivate_ciphertext_rejection(vault):
    vault.save("https://example.test", "person@example.test", "private-password")
    assert stat.S_IMODE(vault._directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(vault._file.stat().st_mode) == 0o600
    assert stat.S_IMODE((vault._directory / "vault.lock").stat().st_mode) == 0o600
    vault._file.chmod(0o644)
    with pytest.raises(BrowserError):
        vault.list()


@pytest.mark.parametrize("component", ["directory", "ciphertext", "lock"])
def test_symlink_storage_components_are_rejected_without_following_them(vault, tmp_path, component):
    vault.save("https://example.test", "person@example.test", "private-password")
    if component == "directory":
        source = vault._directory
        external = tmp_path / "outside-vault"
    elif component == "ciphertext":
        source = vault._file
        external = tmp_path / "outside-ciphertext"
    else:
        source = vault._directory / "vault.lock"
        external = tmp_path / "outside-lock"
        # Windows filelock removes the lock file on release; create the dormant
        # component before replacing it with the hostile link under test.
        source.touch(exist_ok=True)
    source.rename(external)
    try:
        source.symlink_to(external, target_is_directory=component == "directory")
    except OSError:
        external.rename(source)
        pytest.skip("Creating symlinks is unavailable for this user/platform")
    target = external / vault._file.name if component == "directory" else external
    before = target.read_bytes()
    with pytest.raises(BrowserError):
        vault.save("https://other.test", "other@example.test", "other-password")
    assert target.read_bytes() == before


@pytest.mark.parametrize("failure", [RuntimeError("private-provider-detail"), BrowserError("private-provider-detail")])
def test_injected_provider_errors_never_escape_with_private_details(paths, failure):
    def provider():
        raise failure

    vault = Vault(paths, key_provider=provider)
    with pytest.raises(BrowserError) as error:
        vault.save("https://example.test", "person@example.test", "private-password")
    assert "private-provider" not in str(error.value)
    assert not vault._file.exists()


def protocol_backend(module, name, store, calls):
    """OS keyring protocol double only; this does not exercise a native keyring."""
    def get_password(self, service, account):
        calls.append(("get", service, account))
        return store.get((service, account))

    def set_password(self, service, account, value):
        calls.append(("set", service, account))
        store[(service, account)] = value

    return type(name, (), {"__module__": module, "get_password": get_password, "set_password": set_password})()


@pytest.mark.parametrize(("platform", "module", "name"), [
    ("win32", "keyring.backends.Windows", "WinVaultKeyring"),
    ("darwin", "keyring.backends.macOS", "Keyring"),
    ("linux", "keyring.backends.SecretService", "Keyring"),
])
def test_native_backend_protocol_namespaces_roots_and_reuses_existing_key(paths, tmp_path, monkeypatch, platform, module, name):
    store, calls = {}, []
    backend = protocol_backend(module, name, store, calls)
    monkeypatch.setattr(vault_module.sys, "platform", platform)
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_keyring=lambda: backend))
    first = Vault(paths)
    ref = first.save("https://example.test", "person@example.test", "private-password")
    assert Vault(paths).resolve(ref, "https://example.test")["password"] == "private-password"
    second = Vault(BrowserPaths(home=tmp_path / "different-root", browser="chrome"))
    second.save("https://other.test", "other@example.test", "other-password")
    writes = [call for call in calls if call[0] == "set"]
    assert len(writes) == 2
    assert writes[0][1] != writes[1][1]
    assert all(str(paths.home) not in call[1] for call in calls)
    shared = Vault(BrowserPaths(home=paths.home, browser="brave"))
    assert shared.resolve(ref, "https://example.test")["password"] == "private-password"
    assert len([call for call in calls if call[0] == "set"]) == 2
    stored_key = store[(writes[0][1], "fernet-v1")].encode()
    assert json.loads(Fernet(stored_key).decrypt(first._file.read_bytes()))["entries"][ref]["password"] == "private-password"


@pytest.mark.parametrize(("module", "name"), [
    ("keyrings.alt.file", "PlaintextKeyring"), ("keyrings.alt.file", "EncryptedKeyring"),
    ("keyring.backends.fail", "Keyring"), ("keyring.backends.null", "Keyring"),
    ("keyring.backends.chainer", "ChainerBackend"), ("custom_backend", "Keyring"),
])
def test_insecure_unknown_or_chained_keyring_fails_closed_without_env_fallback(paths, monkeypatch, module, name):
    backend = protocol_backend(module, name, {}, [])
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_keyring=lambda: backend))
    monkeypatch.setenv("AGENT_BROWSER_MASTER_KEY", Fernet.generate_key().decode())
    vault = Vault(paths)
    assert vault.list() == []
    with pytest.raises(BrowserError) as error:
        vault.save("https://example.test", "person@example.test", "private-password")
    assert "keyring" in str(error.value).lower()
    assert "private-password" not in str(error.value)
    assert not vault._file.exists()


def test_existing_vault_with_missing_key_does_not_generate_replacement(paths, vault, monkeypatch):
    vault.save("https://example.test", "person@example.test", "private-password")
    before = vault._file.read_bytes()
    calls = []
    backend = protocol_backend("keyring.backends.SecretService", "Keyring", {}, calls)
    monkeypatch.setattr(vault_module.sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_keyring=lambda: backend))
    with pytest.raises(BrowserError, match="missing"):
        Vault(paths).list()
    assert not any(call[0] == "set" for call in calls)
    assert vault._file.read_bytes() == before


def test_keyring_service_failure_has_actionable_sanitized_error(paths, monkeypatch):
    def unavailable():
        raise RuntimeError("private-service-url-or-token")

    monkeypatch.setitem(sys.modules, "keyring", SimpleNamespace(get_keyring=unavailable))
    vault = Vault(paths)
    with pytest.raises(BrowserError) as error:
        vault.save("https://example.test", "person@example.test", "private-password")
    assert "private-service" not in str(error.value)
    assert "unlock" in str(error.value).lower()
    assert "Secret Service" in str(error.value)
    assert not vault._file.exists()
