"""THE DAILY EXTERNAL-LLM SPEND LEDGER — one number, one home, survives a restart."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

#: One file, keyed by date. Small, append-free (read-modify-write), and trivially inspectable — an
#: operator asking *"what did this box spend today?"* should not need a tool.
LEDGER = "llm_spend.json"
#: Days kept. Enough to see a trend, short enough that the file never becomes a log.
KEEP_DAYS = 30


def _path() -> Path:
    from engram import paths
    return paths.private_home() / LEDGER


def _today() -> str:
    """The budget's day — the MACHINE'S LOCAL day: timing follows the user's machine. Every other day in
    engram is local already: `date.today()`, `datetime.now()`, and the "today" of `stats`; this one was
    the UTC date, so off UTC the budget's total and its per-op breakdown covered different days, and the
    budget reset at a midnight that was not the user's.
    """
    return datetime.now().date().isoformat()


def _read() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}                     # a corrupt ledger must not make the budget UNLIMITED — see below


def _split(entry) -> dict:
    """One day's entry as `{in, out}`. A legacy day stored as a bare int counts entirely as INPUT — honest,
    because prompts dominate every call we make and inventing an out/in ratio would put a fabricated
    number into a money figure.
    """
    if isinstance(entry, dict):
        return {"in": int(entry.get("in", 0)), "out": int(entry.get("out", 0))}
    return {"in": int(entry or 0), "out": 0}


def today_split(root: Path | None = None, *, day: str | None = None) -> dict:
    """`{in, out}` for `day` — kept apart because providers price the two directions differently, so a
    single total cannot be converted to money at all.
    """
    return _split(_read().get(day or _today(), 0))


def today(root: Path | None = None, *, day: str | None = None) -> int:
    """TOTAL tokens spent on `day` (the machine's local day, default today) — what the budget is checked
    against.
    """
    v = today_split(root, day=day)
    return v["in"] + v["out"]


def usd(root: Path, *, day: str | None = None, cfg=None) -> float | None:
    """What `day` cost in USD, or **None** when the user has not stated their rates."""
    if cfg is None:
        from engram import config
        cfg = config.load(root)
    pin = float(getattr(cfg, "llm_price_in_per_mtok", 0.0) or 0.0)
    pout = float(getattr(cfg, "llm_price_out_per_mtok", 0.0) or 0.0)
    if pin <= 0 and pout <= 0:
        return None
    v = today_split(root, day=day)
    return v["in"] / 1_000_000 * pin + v["out"] / 1_000_000 * pout


def month_totals(root: Path | None = None, days: int = 30) -> dict:
    """`{in, out, days}` over the last `days` present in the ledger — the rolling view a bill has."""
    data = _read()
    keys = sorted(data)[-days:]
    tin = sum(_split(data[k])["in"] for k in keys)
    tout = sum(_split(data[k])["out"] for k in keys)
    return {"in": tin, "out": tout, "days": len(keys)}


def record(root: Path | None = None, tokens: int = 0, *,
           tokens_in: int = 0, tokens_out: int = 0) -> int:
    """Add a call's cost to today and return the new TOTAL."""
    tin, tout = int(tokens_in or 0), int(tokens_out or 0)
    if not (tin or tout):
        tin = int(tokens or 0)
    if tin <= 0 and tout <= 0:
        return today(root)
    data = _read()
    d = _today()
    cur = _split(data.get(d, 0))
    data[d] = {"in": cur["in"] + tin, "out": cur["out"] + tout}
    for old in sorted(data)[:-KEEP_DAYS]:        # keep the file bounded without a sweeper
        data.pop(old, None)
    try:
        from engram.paths import atomic_write
        atomic_write(_path(), json.dumps(data, indent=2, sort_keys=True), private=True)
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("spend", "writing the daily LLM spend ledger", exc)
    return data[d]["in"] + data[d]["out"]


def remaining(root: Path, cfg=None) -> int:
    """How many tokens today's budget still allows. `0` means STOP."""
    if cfg is None:
        from engram import config
        cfg = config.load(root)
    budget = int(getattr(cfg, "llm_tokens_per_day", 0) or 0)
    if budget <= 0:
        return 0                       # 0 means OFF, and switching the LLM lane off relies on exactly that
    return max(0, budget - today(root))
