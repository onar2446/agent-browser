#!/bin/sh
# Run from a trusted local checkout: sh /path/to/agent-browser/install.sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
VENV="$ROOT/.venv"
PYTHON="$VENV/bin/python"

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

supports_python() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

[ -f "$ROOT/pyproject.toml" ] || fail 'Run this installer from the complete local Agent Browser source checkout.'
[ ! -L "$VENV" ] || fail 'Refusing a linked .venv; use a local virtual environment in this checkout.'

if [ -e "$VENV" ]; then
    [ -d "$VENV" ] && [ -x "$PYTHON" ] || fail 'Existing .venv is not usable on this platform; move it aside before installing.'
else
    BOOTSTRAP=''
    for candidate in python3 python python3.14 python3.13 python3.12 python3.11; do
        if command -v "$candidate" >/dev/null 2>&1 && supports_python "$candidate"; then
            BOOTSTRAP=$candidate
            break
        fi
    done
    [ -n "$BOOTSTRAP" ] || fail 'Python 3.11 or newer with venv is required. Install it, then run this local script again.'
    "$BOOTSTRAP" -m venv "$VENV"
fi

supports_python "$PYTHON" || fail 'The local .venv requires Python 3.11 or newer; move an older environment aside and retry.'
# Verify pip cannot fall through to a global interpreter, even for an existing venv.
"$PYTHON" -c 'import pathlib, sys; expected = pathlib.Path(sys.argv[1]).resolve(); raise SystemExit(0 if sys.prefix != sys.base_prefix and pathlib.Path(sys.prefix).resolve() == expected else 1)' "$VENV" || fail 'The .venv interpreter does not belong to this checkout.'

# Normal dependency resolution is allowed; do not fetch source or install browsers.
# Ignore externally configured pip destination overrides: installation stays in .venv.
(
    unset PIP_TARGET PIP_PREFIX PIP_ROOT PIP_USER PYTHONHOME PYTHONPATH
    export PIP_REQUIRE_VIRTUALENV=true
    export PYTHONNOUSERSITE=1
    export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
    export PIP_CONFIG_FILE=/dev/null
    "$PYTHON" -m pip install --editable "$ROOT"
)

"$PYTHON" - <<'PY'
import shlex
import sys
command = shlex.quote(sys.executable) + " -m agent_browser"
print("Installed the local package in .venv. No browser was downloaded; no skills were changed.")
print("Run in sh/bash/zsh:")
print(command + " --help")
print(command + " start --browser brave --headed")
print("Optional, from the target project (or add --project /absolute/project/path):")
print(command + " install-skills all")
PY
