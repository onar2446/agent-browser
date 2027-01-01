from agent_browser.browser import validate_url
from agent_browser.config import BrowserError

# Each RPC operation has one closed schema; bool is never accepted as an integer.
_ACTIONS = {
    "click": ({"selector": str}, {"button": str}),
    "fill": ({"selector": str, "text": str}, {}),
    "press": ({"selector": str, "key": str}, {}),
    "select": ({"selector": str, "values": list}, {}),
    "check": ({"selector": str, "checked": bool}, {}),
    "wait": ({"selector": str}, {"state": str, "timeout": int}),
    "back": ({}, {}), "forward": ({}, {}), "reload": ({}, {}),
    "close": ({}, {}), "snapshot": ({}, {}),
    "screenshot": ({}, {"full_page": bool}),
    "file.upload": ({"selector": str, "paths": list}, {}),
    "file.download": ({"selector": str}, {}),
}


def validate_operation(operation: object, params: object) -> tuple[str, dict]:
    if not isinstance(operation, str) or not isinstance(params, dict):
        raise BrowserError("The RPC request is invalid.")
    if operation in ("status", "tabs", "stop", "vault.list"):
        required, optional = {}, {}
    elif operation == "open":
        required, optional = {"url": str}, {"tab": str}
    elif operation == "secret.capture":
        required, optional = {"origin": str}, {}
    elif operation == "secret.fill":
        required = {"ref": str, "tab": str, "email_selector": str, "password_selector": str}
        optional = {}
    elif operation == "login":
        required = {"tab": str, "email_selector": str, "password_selector": str,
                    "submit_selector": str, "success_selector": str}
        optional = {"ref": str}
    elif operation == "vault.delete":
        required, optional = {"ref": str}, {}
    elif operation in _ACTIONS:
        action_required, action_optional = _ACTIONS[operation]
        required = {**action_required, "tab": str}
        optional = action_optional
    else:
        raise BrowserError("The RPC operation is not supported.")
    if not set(required).issubset(params) or set(params) - (required.keys() | optional.keys()):
        raise BrowserError("The RPC request is invalid.")
    for name, value in params.items():
        if type(value) is not (required | optional)[name]:
            raise BrowserError("The RPC request is invalid.")
        if isinstance(value, str) and (len(value) > 8192 or "\0" in value):
            raise BrowserError("The RPC request is invalid.")
        if isinstance(value, list) and (
            len(value) > 100 or any(type(item) is not str or len(item) > 4096 for item in value)
        ):
            raise BrowserError("The RPC request is invalid.")
    if operation == "open":
        validate_url(params["url"])
    if "button" in params and params["button"] not in ("left", "right", "middle"):
        raise BrowserError("The RPC request is invalid.")
    if "state" in params and params["state"] not in ("visible", "hidden", "attached", "detached"):
        raise BrowserError("The RPC request is invalid.")
    if "timeout" in params and not 1 <= params["timeout"] <= 30000:
        raise BrowserError("The RPC request is invalid.")
    return operation, params


BROWSER_ACTIONS = frozenset(_ACTIONS)
