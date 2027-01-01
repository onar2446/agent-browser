"""Opt-in Windows Credential Manager persistence test using synthetic data only."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


_ORIGIN = "https://native-keyring.example.invalid"
_EMAIL = "native-keyring-check@example.invalid"
_PASSWORD = "Synthetic-keyring-check-only-42"


def _worker(home: str, operation: str, ref: str | None = None) -> None:
    """Run the real vault in a fresh interpreter; never print keys or credentials."""
    from agent_browser.config import BrowserError, BrowserPaths
    from agent_browser.vault import Vault
    import keyring

    backend_type = type(keyring.get_keyring())
    if (backend_type.__module__, backend_type.__name__) != (
        "keyring.backends.Windows", "WinVaultKeyring"
    ):
        raise RuntimeError("The native Windows backend is required.")
    vault = Vault(BrowserPaths(Path(home), "chrome"))
    if operation == "save":
        ref = vault.save(_ORIGIN, _EMAIL, _PASSWORD)
        encrypted = (Path(home) / "vault" / "credentials.fernet").read_bytes()
        if _EMAIL.encode() in encrypted or _PASSWORD.encode() in encrypted:
            raise RuntimeError("The vault contains plaintext synthetic credentials.")
    elif operation == "resolve":
        if vault.resolve(ref, _ORIGIN) != {"email": _EMAIL, "password": _PASSWORD}:
            raise RuntimeError("Credentials did not survive the interpreter restart.")
        if vault.list() != [{"ref": ref, "origin": _ORIGIN}]:
            raise RuntimeError("The reference metadata did not persist.")
        try:
            vault.resolve(ref, "https://other.example.invalid")
        except BrowserError:
            pass
        else:
            raise RuntimeError("The reference was accepted for a different origin.")
    elif operation == "delete":
        vault.delete(ref)
        if vault.list():
            raise RuntimeError("The synthetic vault record was not deleted.")
    else:
        raise RuntimeError("Unknown native keyring check operation.")
    print(json.dumps({"pid": os.getpid(), "ref": ref}))


@pytest.mark.native_keyring
@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows Credential Manager")
@pytest.mark.skipif(
    os.environ.get("AGENT_BROWSER_NATIVE_KEYRING_TEST") != "1",
    reason="Opt in with AGENT_BROWSER_NATIVE_KEYRING_TEST=1; creates a temporary native credential",
)
def test_native_windows_keyring_survives_process_restart(tmp_path):
    import keyring

    backend = keyring.get_keyring()
    assert (type(backend).__module__, type(backend).__name__) == (
        "keyring.backends.Windows", "WinVaultKeyring"
    ), "The selected backend must be native Windows Credential Manager, not a fallback."
    home = tmp_path / "native-keyring"
    root = os.path.normcase(str(home.resolve()))
    namespace = "AgentBrowser.vault." + hashlib.sha256(root.encode("utf-8")).hexdigest()
    account = "fernet-v1"
    # Never touch an existing entry, even if a temporary-root collision occurs.
    assert backend.get_password(namespace, account) is None

    def run(operation, ref=None):
        command = [sys.executable, "-I", str(Path(__file__).resolve()), str(home), operation]
        if ref is not None:
            command.append(ref)
        completed = subprocess.run(
            command, cwd=tmp_path, capture_output=True, text=True, timeout=20,
        )
        if completed.returncode != 0:
            pytest.fail(f"Native keyring {operation} failed; child output withheld for safety.", pytrace=False)
        return json.loads(completed.stdout)

    try:
        saved = run("save")  # Process exits before the next interpreter starts.
        assert saved["ref"].startswith("secret_")
        assert backend.get_password(namespace, account) is not None
        resolved = run("resolve", saved["ref"])
        assert resolved["ref"] == saved["ref"]
        assert saved["pid"] != os.getpid() and resolved["pid"] != os.getpid()
        run("delete", saved["ref"])
    finally:
        if backend.get_password(namespace, account) is not None:
            backend.delete_password(namespace, account)
        assert backend.get_password(namespace, account) is None, "Temporary native credential cleanup failed."


if __name__ == "__main__":
    try:
        _worker(*sys.argv[1:])
    except Exception:
        # Native backend exceptions can contain account data; do not echo them.
        print("Native keyring check failed; private diagnostics withheld.", file=sys.stderr)
        raise SystemExit(1) from None
