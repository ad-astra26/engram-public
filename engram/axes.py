"""The trust axes, DERIVED INCREMENTALLY — the rule that a derived view costs what changed, applied
where it never was.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

#: The derived view's home. A sibling of the chains it is derived from, never inside them: these are
#: our bytes, and a chain directory holds only sealed events.
DIRNAME = ".axes"

#: The chains whose movement invalidates every sidecar. `attest` supplies the events; `log` supplies
#: the rename map `_derived_axes` canonicalises through.
SOURCES = ("attest", "log")


def _dir(root: Path) -> Path:
    return Path(root) / DIRNAME


STAMP_FORMAT = 3   # 3: an `observed` attestation without its kind's evidence weighs 0; rebuild every sidecar


def _stamp_path(root: Path) -> Path:
    return _dir(root) / "_stamp.json"


def _record_path(root: Path, page: str) -> Path:
    # A page name is a slug (`naming.slug`), so it is already path-safe. `/` is refused rather than
    # escaped: a name that could traverse is a bug upstream, and quietly rewriting it would hide it.
    if "/" in page or page in ("", ".", ".."):
        raise ValueError(f"refusing to derive a sidecar path from {page!r}")
    return _dir(root) / f"{page}.json"


def _source_chains(store) -> list:
    """The chains whose movement invalidates every cache here."""
    from engram.chain import Chain

    return [Chain(store.chain_path("attest")), Chain(store.log_path)]


def _source_files(store) -> list:
    """`(chain-dir, device-file)` for every source — the KEY has to carry both."""
    out = []
    for chain in _source_chains(store):
        try:
            for f in chain._device_files():
                out.append((f"{f.parent.name}/{f.name}", f))
        except Exception:  # silent-ok: a source that cannot be enumerated leaves the stamp NOT
            continue       # matching, which degrades to the full derivation — the safe direction.
    return sorted(out)


def current_stamp(store) -> dict:
    out = {"__format__": STAMP_FORMAT}
    for key, f in _source_files(store):
        try:
            st = f.stat()
            out[key] = [st.st_size, st.st_mtime_ns]
        except OSError:
            continue
    return out


def is_current(store) -> bool:
    """Do the sidecars reflect today's chains? `(size, mtime_ns)`, never a sequence of our own."""
    try:
        written = json.loads(_stamp_path(store.root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    # A stamp from another version is NOT "stale chains" — it is a file this code cannot interpret.
    # Both answer False here, but only one of them is fixed by a rebuild, and saying so in the code
    # is what stops the next format change from silently disabling the cache for a whole deploy.
    if written.get("__format__") != STAMP_FORMAT:
        return False
    return written == current_stamp(store)


def _write_stamp(store) -> None:
    from engram.paths import atomic_write

    _dir(store.root).mkdir(parents=True, exist_ok=True)
    atomic_write(_stamp_path(store.root), json.dumps(current_stamp(store)))


def _renames_path(root: Path) -> Path:
    return _dir(root) / "_renames.json"


def renames(root: Path) -> dict[str, str]:
    """The former-name → current-name map, from the sidecar."""
    try:
        return json.loads(_renames_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _load(root: Path, page: str) -> dict:
    try:
        return json.loads(_record_path(root, page).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"a": [], "r": []}


def note_event(store, ev) -> None:
    """Fold ONE attest-chain event into the sidecars. Called from `Chain.append`, inside its lock."""
    from engram import attest as _attest
    from engram.paths import atomic_write

    if ev.kind not in ("attest", "refute"):
        return
    rec = _load(store.root, ev.page)
    if ev.kind == "refute":
        if ev.content_hash not in rec["r"]:
            rec["r"].append(ev.content_hash)
    else:
        a = _attest.decode(ev.content_hash)
        _kind = _attest.kind_reader(store.root)
        w = _attest.weight(a, lambda: _kind(ev.page))                  # the one conversion
        if not a.page_hash or w < 2:
            _touch_half(store, "attest/")
            return
        rec["a"].append([a.page_hash, w, ev.content_hash])
    _dir(store.root).mkdir(parents=True, exist_ok=True)
    atomic_write(_record_path(store.root, ev.page), json.dumps(rec))
    _touch_half(store, "attest/")


STAMP_DEPENDS_ON_LOG: dict[str, str] = {
    "rename": "rename_map — the axes and rename_map both canonicalise through it",
    "cite": "links._cocite_from_chain — co-citation groups share this stamp",
}


def _touch_half(store, prefix: str) -> None:
    """Advance ONLY the `prefix` half of the stamp, leaving the other half exactly as found."""
    from engram.paths import atomic_write

    path = _stamp_path(store.root)
    if not path.exists():
        return                             # nothing derived yet — a rebuild will stamp it correctly
    try:
        stamp = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return                             # unreadable ⇒ not current ⇒ the reader rebuilds
    if stamp.get("__format__") != STAMP_FORMAT:
        return                             # a foreign format is a REBUILD, not a patch

    fresh = {}
    for key, f in _source_files(store):
        if not key.startswith(prefix):
            continue
        try:
            st = f.stat()
        except OSError:
            continue                       # unreadable ⇒ leave it stale ⇒ the reader rebuilds
        fresh[key] = [st.st_size, st.st_mtime_ns]

    merged = {k: v for k, v in stamp.items() if not k.startswith(prefix)}
    merged.update(fresh)
    if merged == stamp:
        return                             # nothing moved — no write, and no `.partial` churn
    atomic_write(path, json.dumps(merged))


def note_log_event(store, ev) -> None:
    """Fold ONE **log-chain** event. Called from `Chain.append`, inside its lock."""
    if ev.kind in STAMP_DEPENDS_ON_LOG:
        return                             # the stamp is already stale; let the reader rebuild
    _touch_half(store, "log/")


def rebuild(store, events) -> None:
    """Derive every sidecar from the chain in ONE pass, then stamp. The fallback path's repair."""
    from engram import attest as _attest
    from engram.paths import atomic_write

    recs: dict[str, dict] = {}
    _kind = _attest.kind_reader(store.root)
    for ev in events:
        if ev.kind == "refute":
            recs.setdefault(ev.page, {"a": [], "r": []})["r"].append(ev.content_hash)
        elif ev.kind == "attest":
            a = _attest.decode(ev.content_hash)
            w = _attest.weight(a, lambda _p=ev.page: _kind(_p))        # the one conversion
            if a.page_hash and w >= 2:
                recs.setdefault(ev.page, {"a": [], "r": []})["a"].append(
                    [a.page_hash, w, ev.content_hash])
    _dir(store.root).mkdir(parents=True, exist_ok=True)
    try:
        from engram import rename as _rename
        atomic_write(_renames_path(store.root), json.dumps(_rename.rename_map(store)))
    except Exception:                    # silent-ok: no map written ⇒ the stamp still gets written,
        pass                             # and `renames()` returns {} which the reader treats as a miss
    rebuild_cocite(store)
    for name, rec in recs.items():
        try:
            atomic_write(_record_path(store.root, name), json.dumps(rec))
        except ValueError:               # a name we refuse to path — skip it, the stamp still tells
            continue                     # the truth because the reader compares the whole answer
    _write_stamp(store)


def _cocite_path(root: Path) -> Path:
    return _dir(root) / "_cocite.json"


def cocite_groups(root: Path) -> dict[str, list[str]]:
    """`{query_hash: [pages]}` — every query that was answered, and by which pages."""
    try:
        return json.loads(_cocite_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def rebuild_cocite(store) -> None:
    """Derive the co-citation groups from the log chain in ONE pass. Called by `rebuild`."""
    from engram.chain import Chain
    from engram import cites as _cites, rename as _rename
    from engram.paths import atomic_write

    mapping = renames(store.root) or _rename.rename_map(store)
    groups: dict[str, set] = {}
    for ev in Chain(store.log_path).events():
        if ev.kind == "cite" and ev.content_hash:
            groups.setdefault(_cites.query_of(ev.content_hash), set()).add(
                _rename.canonical(ev.page, mapping))
    _dir(store.root).mkdir(parents=True, exist_ok=True)
    # Only groups that can produce a PAIR are kept: a query answered by one page is not co-occurrence,
    # and storing it would be bytes that can never affect an answer.
    atomic_write(_cocite_path(store.root),
                 json.dumps({q: sorted(p) for q, p in groups.items() if len(p) >= 2}))

def axes_of(store, page_names: list[str], canonical) -> dict[str, tuple[dict, bool]]:
    """`{name: ({page_hash: best_live_weight}, ever_attested)}` for these pages, from the sidecars."""
    # Bounded by the records that EXIST: one live listing per call, never an `open` per candidate
    # (141,295 in one doctor run, for 280 files). A name with no record is `({}, False)`, what a missing file answered.
    try:
        held = {e.name[:-5] for e in os.scandir(_dir(store.root)) if e.name.endswith(".json")}
    except FileNotFoundError:   # silent-ok: no sidecar written yet — every page is unattested, which is the answer
        held = set()
    former: dict[str, list[str]] = {}
    for old, new in canonical.items():
        former.setdefault(new, []).append(old)
    out: dict[str, tuple[dict, bool]] = {}
    for name in page_names:
        best: dict[str, int] = {}
        ever = False
        # A page answers to its former names too, so every alias's record is folded in.
        for alias in {name, *former.get(name, ())} & held:
            rec = _load(store.root, alias)
            refuted = set(rec.get("r", ()))
            for entry in rec.get("a", ()):
                try:
                    page_hash, weight, event_hash = entry
                except (TypeError, ValueError):
                    continue
                ever = True              # a real attestation existed, refuted or not
                if event_hash not in refuted:
                    best[page_hash] = max(best.get(page_hash, 0), int(weight))
        out[name] = (best, ever)
    return out
