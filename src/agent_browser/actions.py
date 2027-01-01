"""Bounded browser actions with non-echoing errors and explicit output boundaries."""

import asyncio
import os
from pathlib import Path
import stat
from typing import Callable
from uuid import uuid4

from .config import BrowserError, BrowserPaths
from .runtime import prepare_runtime


_DEFAULT_TIMEOUT = 10_000
_MAX_TIMEOUT = 30_000
_MAX_SELECTOR = 2_000
_MAX_TEXT = 65_536
_KEYS = frozenset({
    "Enter", "Tab", "Shift+Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft",
    "ArrowRight", "Backspace", "Delete", "Space", "Home", "End", "PageUp",
    "PageDown", "ControlOrMeta+A",
})
_FIELDS = {
    "click": ({"selector"}, {"button"}),
    "fill": ({"selector", "text"}, set()),
    "press": ({"selector", "key"}, set()),
    "select": ({"selector", "values"}, set()),
    "check": ({"selector", "checked"}, set()),
    "wait": ({"selector", "state"}, {"timeout"}),
    "back": (set(), set()), "forward": (set(), set()),
    "reload": (set(), set()), "close": (set(), set()),
    "snapshot": (set(), set()), "screenshot": (set(), {"full_page"}),
    "file.upload": ({"selector", "paths"}, set()),
    "file.download": ({"selector"}, set()),
}

# These scripts are fixed implementation code, never supplied by the caller.
_SENSITIVE_FIELD = """element => {
    const type = (element.getAttribute('type') || '').toLowerCase();
    const autocomplete = (element.getAttribute('autocomplete') || '').toLowerCase().split(/\\s+/);
    const identifier = [element.getAttribute('name'), element.id].filter(Boolean).join(' ');
    return type === 'password' || type === 'email' ||
        autocomplete.some(value => ['username', 'email', 'current-password', 'new-password'].includes(value)) ||
        /(?:password|passwd|e-?mail|username)/i.test(identifier);
}"""
_SNAPSHOT = """() => {
    const editing = 'input,textarea,select,[contenteditable]';
    function visible(element) {
        let depth = 0;
        for (let node = element; node; node = node.parentElement) {
            if (++depth > 64) return false;
            const style = getComputedStyle(node);
            if (node.hidden || node.getAttribute('aria-hidden') === 'true' ||
                style.display === 'none' || style.visibility === 'hidden' ||
                style.visibility === 'collapse' || Number(style.opacity) === 0) return false;
        }
        return Array.from(element.getClientRects()).some(rect => rect.width > 0 && rect.height > 0);
    }
    function text(element) {
        if (element.closest(editing)) return '';
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
        let value = '', node, visited = 0;
        while ((node = walker.nextNode()) && value.length < 200 && visited++ < 4000) {
            const parent = node.parentElement;
            if (parent && !parent.closest(editing + ',script,style,template,noscript') && visible(parent))
                value += ' ' + node.textContent.slice(0, 200);
        }
        return value.replace(/\\s+/g, ' ').trim().slice(0, 200);
    }
    function selector(element) {
        const parts = [];
        for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
            if (parts.length >= 64) return '';
            let index = 1;
            for (let sibling = node.previousElementSibling; sibling; sibling = sibling.previousElementSibling)
                if (sibling.localName === node.localName) index++;
            parts.unshift(CSS.escape(node.localName) + ':nth-of-type(' + index + ')');
        }
        const value = parts.join(' > ');
        return value.length <= 2000 ? value : '';
    }
    const result = [];
    const candidates = document.querySelectorAll(
        'a[href],button,input,textarea,select,[contenteditable],[role],[tabindex],h1,h2,h3,h4,h5,h6,p,label,li,summary'
    );
    let visited = 0;
    for (const element of candidates) {
        if (result.length >= 100 || visited++ >= 5000) break;
        if (!visible(element) || element.parentElement?.closest('[contenteditable]')) continue;
        const type = (element.getAttribute('type') || '').toLowerCase();
        const autocomplete = (element.getAttribute('autocomplete') || '').toLowerCase();
        const sensitive = type === 'password' || type === 'email' ||
            /(?:username|email|current-password|new-password)/.test(autocomplete) ||
            /(?:password|passwd|e-?mail|username)/i.test(
                [element.getAttribute('name'), element.id].filter(Boolean).join(' '));
        const editable = element.matches(editing);
        const content = editable ? '' : text(element);
        const label = sensitive ? '[sensitive field]' :
            element.hasAttribute('contenteditable') ? '' :
            (element.getAttribute('aria-label') || content).slice(0, 200);
        result.push({selector: selector(element), tag: element.localName,
            role: sensitive ? '' : (element.getAttribute('role') || '').slice(0, 80), name: label, text: content});
    }
    return {elements: result};
}"""


class BrowserActions:
    def __init__(
        self, paths: BrowserPaths, context, *, redact: Callable, sensitive: Callable[[], bool]
    ):
        self.paths = paths
        self.context = context
        self._redact = redact
        self._sensitive = sensitive

    @staticmethod
    def _validate(operation: str, params: dict) -> int:
        if not isinstance(operation, str) or operation not in _FIELDS or not isinstance(params, dict):
            raise BrowserError("Unsupported browser action or invalid parameters.")
        required, optional = _FIELDS[operation]
        if not required.issubset(params) or params.keys() - required - optional:
            raise BrowserError("Invalid parameters for this browser action.")
        if "selector" in params:
            selector = params["selector"]
            if not isinstance(selector, str) or not selector.strip() or len(selector) > _MAX_SELECTOR or "\x00" in selector:
                raise BrowserError("Use a nonempty selector of at most 2000 characters.")
        if operation == "click" and params.get("button", "left") not in ("left", "right", "middle"):
            raise BrowserError("Click button must be left, right, or middle.")
        if operation == "fill":
            text = params["text"]
            if not isinstance(text, str) or len(text) > _MAX_TEXT or "\x00" in text:
                raise BrowserError("Fill text must be a string of at most 65536 characters.")
            if "secret_" in text:
                raise BrowserError("Secret references cannot be typed as text; use secret fill.")
        if operation == "press" and (not isinstance(params["key"], str) or params["key"] not in _KEYS):
            raise BrowserError("Use a supported navigation key or ControlOrMeta+A, not text typing.")
        if operation == "select":
            values = params["values"]
            if not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(value, str) or len(value) > 2000 or "\x00" in value for value in values
            ):
                raise BrowserError("Select values must be a list of at most 100 short strings.")
        if operation == "check" and type(params["checked"]) is not bool:
            raise BrowserError("Checked must be true or false.")
        if operation == "screenshot" and type(params.get("full_page", False)) is not bool:
            raise BrowserError("Full page must be true or false.")
        if operation == "file.upload":
            paths = params["paths"]
            if not isinstance(paths, list) or not 1 <= len(paths) <= 10 or any(
                not isinstance(path, str) or not path.strip() or len(path) > 32768 or "\x00" in path for path in paths
            ):
                raise BrowserError("Upload requires between 1 and 10 explicit file paths.")
        timeout = params.get("timeout", _DEFAULT_TIMEOUT)
        if operation == "wait":
            if params["state"] not in ("visible", "hidden", "attached", "detached"):
                raise BrowserError("Wait state must be visible, hidden, attached, or detached.")
            if type(timeout) is not int or not 1 <= timeout <= _MAX_TIMEOUT:
                raise BrowserError("Wait timeout must be 1 through 30000 milliseconds.")
        return timeout

    def _artifact(self, directory: str, extension: str) -> Path:
        prepare_runtime(self.paths)
        root = self.paths.home.resolve(strict=True)
        folder = root / directory
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not stat.S_ISDIR(info.st_mode)
            or folder.resolve(strict=True).parent != root
        ):
            raise BrowserError("Browser artifact storage must be a private local directory.")
        if os.name != "nt":
            folder.chmod(0o700)
        return folder / (uuid4().hex + extension)

    def _upload_paths(self, values: list[str]) -> list[str]:
        root = self.paths.home.resolve()
        lexical_root = Path(os.path.abspath(self.paths.home))
        result = []
        for value in values:
            supplied = Path(os.path.abspath(Path(value).expanduser()))
            path = supplied.resolve(strict=True)
            if supplied.is_relative_to(lexical_root) or path.is_relative_to(root) or not path.is_file():
                raise BrowserError("Uploads require regular files outside Agent Browser private storage.")
            result.append(str(path))
        return result

    def _require_public_view(self) -> None:
        if self._sensitive():
            raise BrowserError(
                "Snapshots and screenshots are disabled after secret capture or fill. Use the browser UI."
            )

    async def title(self, page) -> str:
        """Redact the full document title before bounding it, without reading sensitive pages."""
        if self._sensitive():
            return "[redacted]"
        title = await page.title()
        if self._sensitive():
            return "[redacted]"
        return self._redact(title)[:512]

    async def execute(self, operation: str, params: dict, page) -> dict:
        """Execute against the parent's locked, already-authorized page; never echo inputs."""
        timeout = self._validate(operation, params)
        artifact = None
        download = None
        try:
            async with asyncio.timeout(timeout / 1000):
                if operation == "snapshot":
                    self._require_public_view()
                    result = await page.evaluate(_SNAPSHOT)
                    result["title"] = await self.title(page)
                elif operation == "screenshot":
                    self._require_public_view()
                    artifact = self._artifact("artifacts", ".png")
                    await page.screenshot(
                        path=str(artifact), full_page=params.get("full_page", False),
                        mask=[frame.locator("input,textarea,[contenteditable]") for frame in page.frames],
                        animations="disabled", timeout=timeout,
                    )
                    result = {"path": str(artifact)}
                elif operation == "file.upload":
                    files = self._upload_paths(params["paths"])
                    await page.locator(params["selector"]).set_input_files(files, timeout=timeout)
                    result = {"count": len(files)}
                elif operation == "file.download":
                    artifact = self._artifact("downloads", ".bin")
                    async with page.expect_download(timeout=timeout) as pending:
                        await page.locator(params["selector"]).click(timeout=timeout)
                    download = await pending.value
                    await download.save_as(str(artifact))
                    result = {"path": str(artifact)}
                elif operation == "close":
                    await page.close(run_before_unload=False)
                    result = {}
                elif operation in ("back", "forward", "reload"):
                    method = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[operation]
                    await method(timeout=timeout, wait_until="domcontentloaded")
                    result = {}
                else:
                    locator = page.locator(params["selector"])
                    if operation == "click":
                        await locator.click(button=params.get("button", "left"), timeout=timeout)
                    elif operation == "fill":
                        # Resolve strictly once, so a replaced locator cannot evade the credential check.
                        handle = await locator.element_handle(timeout=timeout)
                        try:
                            if await handle.evaluate(_SENSITIVE_FIELD):
                                raise BrowserError("Credential fields must be filled using secret fill, not fill.")
                            await handle.fill(params["text"], timeout=timeout)
                        finally:
                            await handle.dispose()
                    elif operation == "press":
                        await locator.press(params["key"], timeout=timeout)
                    elif operation == "select":
                        await locator.select_option(params["values"], timeout=timeout)
                    elif operation == "check":
                        await locator.set_checked(params["checked"], timeout=timeout)
                    elif operation == "wait":
                        await locator.wait_for(state=params["state"], timeout=timeout)
                    result = {}
                result = self._redact(result)
                artifact = None  # A completed, redacted result owns the artifact now.
                return result
        except BrowserError:
            raise
        except Exception:
            # Backend exceptions may contain selectors, URLs, or field values.
            # Keep this boundary provider-neutral without importing optional drivers.
            raise BrowserError(
                "Browser action failed or timed out. Check the browser UI and use a unique, current selector."
            ) from None
        finally:
            if artifact is not None:
                if download is not None:
                    try:
                        await asyncio.wait_for(download.cancel(), timeout=1)
                    except Exception:
                        pass
                try:
                    artifact.unlink(missing_ok=True)
                except OSError:
                    pass
