"""one place that turns a MISSING external prerequisite into a CLEAR, actionable message."""
from __future__ import annotations

import importlib.util
import shutil

#: name -> how to install it. Keep the hint OS-agnostic and copy-pasteable.
_INSTALL_HINT = {
    "openssl": "install it with your OS package manager, e.g. `apt install openssl` or `brew install openssl`",
    "opentimestamps": "install the client: `pip install opentimestamps-client`",
}


def _hint(name: str) -> str:
    return _INSTALL_HINT.get(name, f"install `{name}` and make sure it is on your PATH")


class MissingPrereq(Exception):
    """A required external prerequisite (binary or package) is absent. `str(exc)` is the one-line,
    actionable message shown to the user — what is missing and how to install it. The CLI catches this
    and exits non-zero with that message instead of leaking a traceback.
    """


def have_binary(name: str) -> bool:
    """True iff `name` is an executable resolvable on PATH (same resolution subprocess will use)."""
    return shutil.which(name) is not None


def have_module(name: str) -> bool:
    """True iff the Python package `name` is importable — without importing it (no side effects)."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def require_binary(name: str) -> None:
    """Raise `MissingPrereq` (actionable message) unless `name` is on PATH. Call before shelling out."""
    if not have_binary(name):
        raise MissingPrereq(f"`{name}` is required but was not found on PATH — {_hint(name)}")
