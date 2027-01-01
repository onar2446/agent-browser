"""Origin-bound credentials encrypted with a key kept only in the OS keyring."""

from contextlib import contextmanager
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from typing import Callable, Iterator
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from filelock import FileLock, Timeout
import idna

from .config import BrowserError, BrowserPaths
from .runtime import _check_path, _windows_security, prepare_runtime

_MAX_URL = 8192
_MAX_EMAIL = 512
_MAX_PASSWORD = 8192
_MAX_RECORDS = 256
_MAX_DATA_BYTES = 4 * 1024 * 1024
_MAX_CIPHER_BYTES = 6 * 1024 * 1024
_REFERENCE = re.compile(r"secret_[0-9a-f]{48}\Z")
_KEYRING_HELP = (
    "The vault requires an unlocked secure OS keyring: Windows Credential Manager, "
    "macOS Keychain, or Linux Secret Service. Configure the corresponding built-in "
    "keyring backend and unlock its service, then retry. Plaintext, chained, and "
    "unknown backends are not supported; there is no plaintext or environment-key fallback."
)


def normalize_origin(url: str) -> str:
    """Extract an exact canonical HTTPS origin, allowing HTTP only on loopback."""
    invalid = BrowserError("Use an HTTPS site URL, or an HTTP loopback URL for local use.")
    if (
        not isinstance(url, str) or not url or len(url) > _MAX_URL
        or any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url)
        or "\\" in url
    ):
        raise invalid
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise invalid
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise invalid
        host = parsed.hostname
        if not host or "%" in host or parsed.netloc.endswith(":"):
            raise invalid
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise invalid
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if parsed.netloc.startswith("["):
                raise invalid
            host = idna.encode(host, uts46=True, transitional=False, std3_rules=True).decode("ascii").lower()
            labels = host.removesuffix(".").split(".")
            if len(host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            ):
                raise invalid
            loopback = host == "localhost"
        else:
            host = address.compressed.lower()
            # Keep HTTP limited to native loopback, independent of Python's
            # classification of IPv4-mapped IPv6 addresses.
            loopback = address.is_loopback and (address.version == 4 or host == "::1")
            if address.version == 6:
                host = f"[{host}]"
        if parsed.scheme == "http" and not loopback:
            raise invalid
        default_port = 443 if parsed.scheme == "https" else 80
        authority = host if port is None or port == default_port else f"{host}:{port}"
        return f"{parsed.scheme}://{authority}"
    except (ValueError, UnicodeError, idna.IDNAError):
        raise invalid from None


def _origin_only(origin: str) -> str:
    canonical = normalize_origin(origin)
    parsed = urlsplit(origin)
    if parsed.path not in ("", "/") or "?" in origin or "#" in origin:
        raise BrowserError("Credentials require an exact site origin, without a path, query, or fragment.")
    return canonical


def _credentials(email: object, password: object) -> None:
    if (
        not isinstance(email, str) or not 0 < len(email) <= _MAX_EMAIL
        or not isinstance(password, str) or not 0 < len(password) <= _MAX_PASSWORD
        or "\0" in email or "\0" in password
    ):
        raise BrowserError("Enter a nonempty email and password within the Secret Box size limits.")
    try:
        email.encode("utf-8")
        password.encode("utf-8")
    except UnicodeError:
        raise BrowserError("The credentials contain invalid text.") from None


def _reference(ref: str) -> None:
    if not isinstance(ref, str) or _REFERENCE.fullmatch(ref) is None:
        raise BrowserError("The secret reference is invalid.")


def _secure_backend(backend: object) -> bool:
    """Only reviewed native backends, never an automatic fallback/chainer."""
    backend_type = type(backend)
    expected = {
        "win32": ("keyring.backends.Windows", "WinVaultKeyring"),
        "darwin": ("keyring.backends.macOS", "Keyring"),
        "linux": ("keyring.backends.SecretService", "Keyring"),
    }.get(sys.platform)
    return expected is not None and (backend_type.__module__, backend_type.__name__) == expected


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate vault field")
        result[key] = value
    return result


class Vault:
    """Lazy encrypted vault; only resolve/secrets return private values internally."""

    def __init__(self, paths: BrowserPaths, *, key_provider: Callable[[], bytes | str] | None = None):
        self._paths = paths
        self._directory = paths.home / "vault"
        self._file = self._directory / "credentials.fernet"
        self._key_provider = key_provider
        self._fernet: Fernet | None = None

    def _exists(self) -> bool:
        try:
            self._file.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            raise BrowserError("Cannot inspect private vault storage.") from None
        return True

    def _keyring_key(self, *, create: bool) -> bytes:
        try:
            import keyring

            backend = keyring.get_keyring()
            if not _secure_backend(backend):
                raise BrowserError(_KEYRING_HELP)
            root = os.path.normcase(str(self._paths.home.resolve()))
            namespace = "AgentBrowser.vault." + hashlib.sha256(root.encode("utf-8")).hexdigest()
            key = backend.get_password(namespace, "fernet-v1")
            if key is None:
                if not create:
                    raise BrowserError(
                        "The vault key is missing from the OS keyring. Restore the original keyring "
                        "entry before using this vault; its encrypted data has not been changed."
                    )
                key = Fernet.generate_key().decode("ascii")
                backend.set_password(namespace, "fernet-v1", key)
                if backend.get_password(namespace, "fernet-v1") != key:
                    raise BrowserError(_KEYRING_HELP)
            if not isinstance(key, str):
                raise BrowserError(_KEYRING_HELP)
            return key.encode("ascii")
        except BrowserError:
            raise
        except Exception:
            # Backend exceptions may contain secrets, service URLs, or key material.
            raise BrowserError(_KEYRING_HELP) from None

    def _cipher(self, *, create: bool) -> Fernet:
        if self._fernet is None:
            if self._key_provider is None:
                key = self._keyring_key(create=create)
            else:
                try:
                    key = self._key_provider()
                except Exception:
                    raise BrowserError("The vault encryption key is unavailable or invalid; no data was changed.") from None
            try:
                if isinstance(key, str):
                    key = key.encode("ascii")
                if not isinstance(key, bytes):
                    raise ValueError("Invalid key type")
                self._fernet = Fernet(key)
            except Exception:
                raise BrowserError("The vault encryption key is unavailable or invalid; no data was changed.") from None
        return self._fernet

    @contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            prepare_runtime(self._paths)
            self._directory.mkdir(mode=0o700, exist_ok=True)
            _check_path(self._directory, directory=True)
            lock_path = self._directory / "vault.lock"
            if lock_path.exists() or lock_path.is_symlink():
                _check_path(lock_path, directory=False)
            with FileLock(lock_path, timeout=10, mode=0o600):
                _check_path(lock_path, directory=False)
                yield
        except Timeout:
            raise BrowserError("The vault is busy. Retry after the current operation finishes.") from None
        except OSError:
            raise BrowserError("Cannot safely access private vault storage; check its permissions.") from None

    def _read(self) -> dict[str, dict[str, str]]:
        if not self._exists():
            return {}
        _check_path(self._file, directory=False)
        with self._file.open("rb") as stream:
            encrypted = stream.read(_MAX_CIPHER_BYTES + 1)
        if not encrypted or len(encrypted) > _MAX_CIPHER_BYTES:
            raise BrowserError("The encrypted vault is invalid or too large; no data was changed.")
        cipher = self._cipher(create=False)
        try:
            plaintext = cipher.decrypt(encrypted)
            if len(plaintext) > _MAX_DATA_BYTES:
                raise ValueError("Vault too large")
            document = json.loads(plaintext, object_pairs_hook=_unique_object)
            if (
                not isinstance(document, dict) or document.keys() != {"version", "entries"}
                or type(document["version"]) is not int or document["version"] != 1
                or not isinstance(document["entries"], dict)
                or len(document["entries"]) > _MAX_RECORDS
            ):
                raise ValueError("Invalid vault schema")
            for ref, entry in document["entries"].items():
                _reference(ref)
                if not isinstance(entry, dict) or entry.keys() != {"origin", "email", "password"}:
                    raise ValueError("Invalid vault entry")
                if entry["origin"] != _origin_only(entry["origin"]):
                    raise ValueError("Noncanonical vault origin")
                _credentials(entry["email"], entry["password"])
            return document["entries"]
        except BrowserError:
            raise BrowserError("The vault cannot be unlocked or validated; no data was changed.") from None
        except (InvalidToken, ValueError, TypeError, UnicodeError, RecursionError):
            raise BrowserError("The vault cannot be unlocked or validated; no data was changed.") from None

    def _write(self, entries: dict[str, dict[str, str]]) -> None:
        if len(entries) > _MAX_RECORDS:
            raise BrowserError("The vault is full. Delete an unused secret before saving another.")
        plaintext = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(plaintext) > _MAX_DATA_BYTES:
            raise BrowserError("The vault is full. Delete an unused secret before saving another.")
        encrypted = self._cipher(create=not self._exists()).encrypt(plaintext)
        temporary: str | None = None
        try:
            descriptor, temporary = tempfile.mkstemp(prefix=".vault-", suffix=".tmp", dir=self._directory)
            with os.fdopen(descriptor, "wb") as stream:
                if os.name == "nt":
                    _windows_security(Path(temporary), establish=True)
                _check_path(Path(temporary), directory=False)
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._file)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass

    def save(self, origin: str, email: str, password: str) -> str:
        canonical = _origin_only(origin)
        _credentials(email, password)
        with self._locked():
            entries = self._read()
            ref = "secret_" + secrets.token_hex(24)
            while ref in entries:
                ref = "secret_" + secrets.token_hex(24)
            entries[ref] = {"origin": canonical, "email": email, "password": password}
            self._write(entries)
        return ref

    def resolve(self, ref: str, origin: str) -> dict[str, str]:
        _reference(ref)
        canonical = _origin_only(origin)
        if not self._exists():
            raise BrowserError("The secret is unavailable for this exact site origin.")
        with self._locked():
            entry = self._read().get(ref)
            if entry is None or entry["origin"] != canonical:
                raise BrowserError("The secret is unavailable for this exact site origin.")
            return {"email": entry["email"], "password": entry["password"]}

    def list(self) -> list[dict[str, str]]:
        if not self._exists():
            return []
        with self._locked():
            return [{"ref": ref, "origin": entry["origin"]} for ref, entry in self._read().items()]

    def delete(self, ref: str) -> None:
        _reference(ref)
        if not self._exists():
            raise BrowserError("The secret reference was not found.")
        with self._locked():
            entries = self._read()
            if ref not in entries:
                raise BrowserError("The secret reference was not found.")
            del entries[ref]
            self._write(entries)

    def secrets(self) -> list[str]:
        if not self._exists():
            return []
        with self._locked():
            return list(dict.fromkeys(
                value for entry in self._read().values() for value in (entry["email"], entry["password"])
            ))
