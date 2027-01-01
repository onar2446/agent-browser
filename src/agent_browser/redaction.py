"""Bounded, fail-closed redaction for JSON output, not browser/OS isolation."""

import html
import json
import math
import re
from threading import RLock
from urllib.parse import quote, quote_plus, urlsplit, urlunsplit

from .config import BrowserError

_REDACTED = "[REDACTED]"
_MAX_DEPTH = 24
_MAX_NODES = 20000
_MAX_CONTAINER = 10000
_MAX_TEXT = 262144
_MAX_TOTAL_TEXT = 2 * 1024 * 1024
_MAX_SECRET = 8192
_MAX_VALUES = 4096
_MAX_PATTERN = 32 * 1024 * 1024
_REFERENCE = re.compile(r"secret_[0-9a-fA-F]{32,128}\Z")
_PROTECTED = re.compile(r"(secret_[0-9a-fA-F]{32,128}(?![0-9a-fA-F])|\[REDACTED\])")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^\s<>\"'\\]+")
_RELATIVE_URL = re.compile(r"(?<![\w])/{1,2}[^\s<>\"'?#]*[?#][^\s<>\"']*")
_EMAIL = re.compile(
    r"(?<![\w@])[\w.!#$%&'*+/=?^`{|}~-]{1,256}(?:@|%40)"
    r"(?:[\w-]{1,63}\.){0,15}[\w-]{1,63}(?![\w@])", re.IGNORECASE
)
_BEARER = re.compile(r"\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/-]+={0,2}", re.IGNORECASE)
_JWT = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{8,}(?![\w-])")
_AUTH_HEADER = re.compile(r"\b(?:set-cookie|cookie|authorization|proxy-authorization)\s*:[^\r\n]*", re.IGNORECASE)
_AUTH_VALUE = re.compile(
    r"\b(password|passwd|passphrase|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret)"
    r"\b[\"']?\s*[:=]\s*(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)", re.IGNORECASE
)
_SENSITIVE_FIELDS = (
    "password", "passwd", "passphrase", "token", "authorization", "cookie",
    "secret", "apikey", "accesskey", "privatekey", "credential",
)


def _variants(value: str) -> set[str]:
    variants = {value, html.escape(value), html.escape(value, quote=False)}
    escaped = html.escape(value)
    variants.update((escaped.replace("&#x27;", "&#39;"), escaped.replace("&#x27;", "&apos;")))
    variants.update((json.dumps(value, ensure_ascii=True)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]))
    variants.update(variant.replace("/", "\\/") for variant in tuple(variants))
    # Include one/two encoding layers commonly produced by page URLs and JSON.
    for encoded in (quote(value, safe=""), quote_plus(value, safe="")):
        variants.add(encoded)
        variants.add(quote(encoded, safe=""))
    variants.update(
        re.sub(r"%[0-9A-Fa-f]{2}", lambda match: match[0].lower(), variant)
        for variant in tuple(variants)
    )
    variants.update(json.dumps(variant, ensure_ascii=True)[1:-1] for variant in tuple(variants))
    variants.discard("")
    return variants


def _sensitive_field(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(part in normalized for part in _SENSITIVE_FIELDS)


def _url_without_credentials(match: re.Match) -> str:
    try:
        parsed = urlsplit(match[0])
        authority = parsed.netloc.rsplit("@", 1)[-1]
        if not authority or not parsed.hostname:
            return _REDACTED
        return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))
    except ValueError:
        return _REDACTED


def _auth_value(match: re.Match) -> str:
    value = match[2].strip("\"'")
    return match[0] if _REFERENCE.fullmatch(value) else f"{match[1]}={_REDACTED}"


class Redactor:
    """Register private values before any page output, including across restarts.

    Redaction intentionally does not expose an exception's repr, arbitrary objects,
    oversized output, or recursive structures. Image/snapshot denial after credential
    use is a separate fail-closed responsibility of the browser context owner.
    """

    def __init__(self):
        self._values: set[str] = set()
        self._variants: set[str] = set()
        self._pattern: re.Pattern | None = None
        self._pattern_size = 0
        self._lock = RLock()

    def add(self, *values: str) -> None:
        with self._lock:
            # Stage atomically so a rejected registration never appears to succeed.
            new_values: set[str] = set()
            new_variants: set[str] = set()
            size = 0
            for value in values:
                if not isinstance(value, str) or len(value) > _MAX_SECRET:
                    raise BrowserError("A secret cannot be registered safely within the redaction limits.")
                if not value or value in self._values or value in new_values:
                    continue
                if len(self._values) + len(new_values) >= _MAX_VALUES:
                    raise BrowserError("The redaction secret limit was reached; output must remain blocked.")
                new_values.add(value)
                variants = _variants(value).difference(self._variants, new_variants)
                size += sum(len(re.escape(variant)) + 1 for variant in variants)
                if self._pattern_size + size > _MAX_PATTERN:
                    raise BrowserError("The redaction secret limit was reached; output must remain blocked.")
                new_variants.update(variants)
            if new_values:
                self._values.update(new_values)
                self._variants.update(new_variants)
                self._pattern_size += size
                self._pattern = None

    def _known(self, text: str) -> str:
        if self._pattern is None:
            return text
        # References are intentionally public, opaque handles, not credentials.
        pieces = _PROTECTED.split(text)
        return "".join(
            piece if index % 2 and piece not in self._values else self._pattern.sub(lambda _match: _REDACTED, piece)
            for index, piece in enumerate(pieces)
        )

    def _text(self, text: str) -> str:
        known = self._known(text)
        generic = _URL.sub(_url_without_credentials, text)
        generic = _RELATIVE_URL.sub(lambda match: re.split(r"[?#]", match[0], maxsplit=1)[0], generic)
        generic = _AUTH_HEADER.sub(lambda match: match[0].split(":", 1)[0] + ": " + _REDACTED, generic)
        generic = _AUTH_VALUE.sub(_auth_value, generic)
        generic = _EMAIL.sub(_REDACTED, generic)
        generic = _BEARER.sub(_REDACTED, generic)
        generic = _JWT.sub(_REDACTED, generic)
        if known != text:
            # Either order alone can leak: removing a URL query can break a known
            # secret match; masking a scheme/auth label can break generic detection.
            # Overlapping transformation families therefore hide the whole string.
            return _REDACTED if generic != text else known
        return generic

    def redact(self, value: object) -> object:
        with self._lock:
            if self._variants and self._pattern is None:
                self._pattern = re.compile("|".join(re.escape(variant) for variant in sorted(self._variants, key=len, reverse=True)))
            nodes = 0
            total_text = 0
            ancestors: set[int] = set()

            def walk(item: object, depth: int = 0) -> object:
                nonlocal nodes, total_text
                nodes += 1
                if nodes > _MAX_NODES or depth > _MAX_DEPTH:
                    return _REDACTED
                if item is None or type(item) is bool:
                    return item
                if type(item) is int:
                    return item if item.bit_length() <= 4096 else _REDACTED
                if type(item) is float:
                    return item if math.isfinite(item) else _REDACTED
                if isinstance(item, str):
                    total_text += len(item)
                    if len(item) > _MAX_TEXT or total_text > _MAX_TOTAL_TEXT:
                        return _REDACTED
                    return self._text(item)
                if not isinstance(item, (dict, list, tuple)) or len(item) > _MAX_CONTAINER:
                    return _REDACTED
                identity = id(item)
                if identity in ancestors:
                    return _REDACTED
                ancestors.add(identity)
                try:
                    if isinstance(item, dict):
                        result = {}
                        for key, child in item.items():
                            if not isinstance(key, str):
                                continue
                            clean_key = walk(key, depth + 1)
                            if _sensitive_field(key):
                                clean_child = child if isinstance(child, str) and _REFERENCE.fullmatch(child) and child not in self._values else _REDACTED
                            else:
                                clean_child = walk(child, depth + 1)
                            result[clean_key] = clean_child
                        return result
                    return [walk(child, depth + 1) for child in item]
                finally:
                    ancestors.remove(identity)

            return walk(value)
