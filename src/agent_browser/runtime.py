"""Private, ownership-checked metadata for the local browser daemon."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Iterator

from filelock import FileLock, Timeout

from .config import BrowserError, BrowserPaths

PROTOCOL_VERSION = 1
_MAX_STATE_BYTES = 8192
_STATE_KEYS = frozenset((
    "instance_id", "pid", "port", "token", "browser", "headless", "executable", "started_at"
))


class RuntimeStateError(BrowserError):
    """Metadata is invalid or cannot safely be used."""


@dataclass(frozen=True)
class RuntimeState:
    instance_id: str
    pid: int
    port: int
    token: str = field(repr=False)
    browser: str
    headless: bool
    executable: str | None
    started_at: float


def runtime_dir(paths: BrowserPaths) -> Path:
    return paths.home / "runtime" / paths.browser


def state_path(paths: BrowserPaths) -> Path:
    return runtime_dir(paths) / "daemon.json"


def _windows_security(path: Path, *, establish: bool = False) -> None:
    """Use a protected DACL, not Windows' non-security chmod emulation."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    dword = wintypes.DWORD
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, dword, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, pointer, dword, ctypes.POINTER(dword)]
    advapi.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(pointer)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, dword, ctypes.POINTER(pointer), ctypes.POINTER(dword)]
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, dword, pointer]
    advapi.GetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, dword, ctypes.POINTER(pointer), pointer, ctypes.POINTER(pointer), pointer, ctypes.POINTER(pointer)]
    advapi.GetNamedSecurityInfoW.restype = dword
    advapi.EqualSid.argtypes = [pointer, pointer]
    advapi.GetAclInformation.argtypes = [pointer, pointer, dword, ctypes.c_int]
    advapi.GetAce.argtypes = [pointer, dword, ctypes.POINTER(pointer)]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer

    def require(ok: object) -> None:
        if not ok:
            raise RuntimeStateError("Cannot establish private daemon runtime permissions.")

    token = wintypes.HANDLE()
    descriptor = pointer()
    sid_text = wintypes.LPWSTR()
    allowed_sids: list[ctypes.c_void_p] = []
    try:
        require(advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)))
        size = dword()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        require(size.value > 0)
        info = ctypes.create_string_buffer(size.value)
        require(advapi.GetTokenInformation(token, 1, info, size, ctypes.byref(size)))
        user_sid = ctypes.cast(info, ctypes.POINTER(pointer))[0]
        require(advapi.ConvertSidToStringSidW(user_sid, ctypes.byref(sid_text)))
        owner = pointer()
        dacl = pointer()
        result = advapi.GetNamedSecurityInfoW(str(path), 1, 0x00000005, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(descriptor))
        require(result == 0)
        require(advapi.EqualSid(owner, user_sid))
        if establish:
            new_descriptor = pointer()
            try:
                sddl = f"D:P(A;OICI;FA;;;{sid_text.value})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
                require(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(new_descriptor), None))
                require(advapi.SetFileSecurityW(str(path), 0x80000004, new_descriptor))
            finally:
                if new_descriptor:
                    kernel.LocalFree(new_descriptor)
        else:
            # A null DACL grants everyone access. Reject unexpected allow ACEs,
            # including object/callback forms, rather than guessing their meaning.
            require(dacl.value is not None)
            # Python 3.13+ mode=0o700 uses OWNER RIGHTS on Windows. The owner
            # was verified above, so this grants only that same current user.
            for value in ("S-1-5-18", "S-1-5-32-544", "S-1-3-4"):
                sid = pointer()
                require(advapi.ConvertStringSidToSidW(value, ctypes.byref(sid)))
                allowed_sids.append(sid)

            class AclSize(ctypes.Structure):
                _fields_ = [("count", dword), ("used", dword), ("free", dword)]

            acl_size = AclSize()
            require(advapi.GetAclInformation(dacl, ctypes.byref(acl_size), ctypes.sizeof(acl_size), 2))
            has_user = False
            for index in range(acl_size.count):
                ace = pointer()
                require(advapi.GetAce(dacl, index, ctypes.byref(ace)))
                ace_type = ctypes.c_ubyte.from_address(ace.value).value
                if ace_type == 1:  # A deny ACE cannot expose the token.
                    continue
                require(ace_type == 0)
                trustee = pointer(ace.value + 8)
                is_user = bool(advapi.EqualSid(trustee, user_sid))
                require(is_user or any(advapi.EqualSid(trustee, sid) for sid in allowed_sids))
                has_user = has_user or is_user or bool(advapi.EqualSid(trustee, allowed_sids[2]))
            require(has_user)
    finally:
        for sid in allowed_sids:
            kernel.LocalFree(sid)
        if descriptor:
            kernel.LocalFree(descriptor)
        if sid_text:
            kernel.LocalFree(ctypes.cast(sid_text, pointer))
        if token:
            kernel.CloseHandle(token)


def _check_path(path: Path, *, directory: bool, secure: bool = True) -> None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise RuntimeStateError("Daemon runtime must not use links or reparse points.")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise RuntimeStateError("Daemon runtime has an unsafe file type.")
    if os.name == "nt":
        if secure:
            _windows_security(path)
    elif info.st_uid != os.getuid() or (secure and info.st_mode & 0o077):
        raise RuntimeStateError("Daemon runtime is not private to the current user.")


def prepare_runtime(paths: BrowserPaths) -> None:
    try:
        # Secure each new containing directory before storing any credentials.
        # Existing home directories are also private: this is dedicated app data.
        for directory in (paths.home, paths.home / "runtime", runtime_dir(paths)):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            _check_path(directory, directory=True, secure=False)
            if os.name == "nt":
                _windows_security(directory, establish=True)
            else:
                directory.chmod(0o700)
            _check_path(directory, directory=True)
    except OSError:
        raise RuntimeStateError("Cannot prepare private daemon runtime storage.") from None


def _validate_directory(paths: BrowserPaths) -> None:
    for directory in (paths.home, paths.home / "runtime", runtime_dir(paths)):
        _check_path(directory, directory=True)


def _validated_state(paths: BrowserPaths, data: object) -> RuntimeState:
    invalid = RuntimeStateError("Daemon metadata is invalid; use start or stop to recover it safely.")
    if not isinstance(data, dict) or data.keys() != _STATE_KEYS:
        raise invalid
    if not isinstance(data["instance_id"], str) or re.fullmatch(r"[0-9a-fA-F]{32}", data["instance_id"]) is None:
        raise invalid
    if type(data["pid"]) is not int or not 0 < data["pid"] <= 0xFFFFFFFF:
        raise invalid
    if type(data["port"]) is not int or not 0 < data["port"] <= 65535:
        raise invalid
    if data["browser"] not in ("chrome", "brave", "chromium", "firefox") or data["browser"] != paths.browser:
        raise invalid
    if type(data["headless"]) is not bool:
        raise invalid
    token = data["token"]
    if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token) is None:
        raise invalid
    executable = data["executable"]
    if executable is not None and (not isinstance(executable, str) or not executable or len(executable) > 32768 or "\0" in executable):
        raise invalid
    timestamp = data["started_at"]
    if type(timestamp) not in (int, float) or timestamp < 0:
        raise invalid
    try:
        if not math.isfinite(timestamp):
            raise invalid
    except OverflowError:
        raise invalid from None
    return RuntimeState(**data)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate metadata field")
        result[key] = value
    return result


def load_state(paths: BrowserPaths) -> RuntimeState | None:
    """Read only existing, private metadata; never create state on inspection."""
    path = state_path(paths)
    try:
        _validate_directory(paths)
        _check_path(path, directory=False)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            data = stream.read(_MAX_STATE_BYTES + 1)
        if len(data) > _MAX_STATE_BYTES:
            raise RuntimeStateError("Daemon metadata exceeds its safe size limit.")
        return _validated_state(paths, json.loads(data, object_pairs_hook=_unique_object))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise RuntimeStateError("Cannot read valid private daemon metadata.") from None


@contextmanager
def _metadata_lock(paths: BrowserPaths) -> Iterator[None]:
    lock_path = runtime_dir(paths) / "metadata.lock"
    if lock_path.exists() or lock_path.is_symlink():
        _check_path(lock_path, directory=False)
    try:
        with FileLock(lock_path, timeout=5, mode=0o600):
            yield
    except Timeout:
        raise RuntimeStateError("Daemon metadata is busy; retry the command.") from None


def write_state(paths: BrowserPaths, state: RuntimeState) -> None:
    data = asdict(state)
    _validated_state(paths, data)
    encoded = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > _MAX_STATE_BYTES:
        raise RuntimeStateError("Daemon metadata exceeds its safe size limit.")
    prepare_runtime(paths)
    temporary: str | None = None
    try:
        with _metadata_lock(paths):
            current = load_state(paths)
            if current is not None and current.instance_id != state.instance_id:
                raise RuntimeStateError("Another daemon owns the runtime metadata.")
            descriptor, temporary = tempfile.mkstemp(prefix=".daemon-", dir=runtime_dir(paths))
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            _check_path(Path(temporary), directory=False)
            os.replace(temporary, state_path(paths))
            temporary = None
    except OSError:
        raise RuntimeStateError("Cannot publish private daemon metadata.") from None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            except OSError:
                raise RuntimeStateError("Cannot clean up private temporary daemon metadata.") from None


def remove_state(paths: BrowserPaths, instance_id: str) -> None:
    try:
        _validate_directory(paths)
        with _metadata_lock(paths):
            current = load_state(paths)
            if current is not None and current.instance_id == instance_id:
                state_path(paths).unlink()
    except FileNotFoundError:
        return
    except OSError:
        raise RuntimeStateError("Cannot remove daemon metadata safely.") from None


def _discard_stale_state(paths: BrowserPaths) -> None:
    """Caller MUST hold both lifecycle lock and the actual profile lease."""
    try:
        _validate_directory(paths)
        with _metadata_lock(paths):
            _check_path(state_path(paths), directory=False)
            state_path(paths).unlink()
    except FileNotFoundError:
        return
    except OSError:
        raise RuntimeStateError("Cannot remove stale daemon metadata safely.") from None
