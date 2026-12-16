"""one place that turns a MISSING external prerequisite into a CLEAR, actionable message."""
from __future__ import annotations

import importlib.util

class MissingPrereq(Exception):
    """A required external prerequisite (binary or package) is absent. `str(exc)` is the one-line,
    actionable message shown to the user — what is missing and how to install it. The CLI catches this
    and exits non-zero with that message instead of leaking a traceback.
    """


def have_module(name: str) -> bool:
    """True iff the Python package `name` is importable — without importing it (no side effects)."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


