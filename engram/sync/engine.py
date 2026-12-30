"""Pushing a store to a transport it does not trust."""
from __future__ import annotations

from engram.paths import atomic_write, atomic_write_stream  # the one writer

import os

import hashlib
from pathlib import Path, PurePosixPath

import json

from engram import config
from engram.sync import crypto, keyring, merge, segments

#: The manifest's reserved "path". A NUL cannot occur in a real store-relative path, so this can
#: never collide with a file — and it is sealed and named exactly like any other object, so the
#: transport cannot tell the map from the territory.
MANIFEST = "\x00manifest"

HEADS = ".sync/heads.json"

#: What THIS machine has already put on the transport (`rel -> sha256`), so a push ships only what
#: changed. Machine-local: it records what *this* device sent, and syncing it would make one
#: device's history another's.
PUSHED = ".sync/pushed.json"


class RollbackDetected(RuntimeError):
    """The transport served an OLDER view than this machine has already seen."""

_SYNCED_ROOTS = ("pages", "chains", "log", "anchors", "sources", "context")

_SYNCED_FILES = ("log.jsonl", "config.toml",
                 "projects.json")

#: Machine-local runtime artefacts. Named individually so the reason for each is reviewable.
_NEVER = (
    "index",              # DERIVED — rebuilt locally, never shipped
    "telemetry.jsonl",    # local measurement
    "recall.jsonl",       # local measurement too, `recalls.FILE` — the default-deny floor already refuses it
    "daemon.log",
    "digest-claims",
)
_NEVER_SUFFIXES = (".lock", ".pid", ".tmp", ".torn", ".partial")   # `.torn`: LOCAL evidence; `.partial`: a write in flight
_NEVER_NAMES = ("daemon.pid", "daemon_status.json", "daily_status.json",
                "last_daily.json", "last_daily.txt")


def is_syncable(rel: str) -> bool:
    """Does this store-relative path cross the wire?"""
    p = PurePosixPath(rel)
    parts = p.parts
    if not parts:
        return False
    if any(part.startswith(".") for part in parts):
        return False
    if p.suffix in _NEVER_SUFFIXES or p.name in _NEVER_NAMES:
        return False
    if any(parts[0].startswith(n) or parts[0] == n for n in _NEVER):
        return False
    if parts[0] in _SYNCED_ROOTS:
        return True
    return rel in _SYNCED_FILES


def pushed_path(store_root: Path) -> Path:
    return Path(store_root) / PUSHED


def _read_pushed(store_root: Path) -> dict:
    try:
        return json.loads(pushed_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_pushed(store_root: Path, rec: dict) -> None:
    p = pushed_path(store_root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, json.dumps(rec))           # the one writer
    except OSError:
        pass


def heads_path(store_root: Path) -> Path:
    return Path(store_root) / HEADS


def _read_heads(store_root: Path) -> dict:
    try:
        return json.loads(heads_path(store_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_heads(store_root: Path, heads: dict) -> None:
    p = heads_path(store_root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, json.dumps(heads))         # the one writer
    except OSError:
        pass


def _check_freshness(store_root: Path, counters: dict) -> dict:
    """Refuse a manifest that moved BACKWARDS for any device. Returns the merged heads."""
    seen = _read_heads(store_root)
    for dev, n in seen.items():
        incoming = counters.get(dev)
        if incoming is None or incoming < n:
            raise RollbackDetected(
                f"the transport rolled back device {dev[:8]}…: it served counter "
                f"{incoming if incoming is not None else 'ABSENT'} where this machine has already "
                f"seen {n}. Nothing was written. Encryption proves nobody read or forged these "
                f"objects; it cannot prove you were served TODAY'S — that is what this counter is for."
            )
    merged = dict(seen)
    for dev, n in counters.items():
        merged[dev] = max(merged.get(dev, 0), int(n))
    return merged


def _prunable_dir(rel: str) -> bool:
    """Can NOTHING under this directory ever sync? Then do not descend into it."""
    head = rel.split("/", 1)[0]
    return head.startswith(".") or any(head == n or head.startswith(n) for n in _NEVER)


def syncable_paths(store_root: Path) -> list[str]:
    """Every store-relative path that crosses the wire, sorted for a deterministic push."""
    import os

    root_s = str(store_root)
    out: list[str] = []
    stack = [("", root_s)]
    while stack:
        rel_dir, abs_dir = stack.pop()
        try:
            entries = list(os.scandir(abs_dir))
        except OSError:                                  # unreadable dir: skip, never abort a sync
            continue
        for e in entries:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    if not _prunable_dir(rel):
                        stack.append((rel, e.path))
                elif e.is_file(follow_symlinks=False) and is_syncable(rel):
                    out.append(rel)
            except OSError:
                continue
    return sorted(out)


class KeyringUnavailable(RuntimeError):
    """No keyring where one was required. Raised rather than returning 0, so a shred that destroyed nothing
    can never be reported as a shred that succeeded.
    """


class SyncRefused(RuntimeError):
    """A push was STOPPED before anything was written, because the store is not safe to ship."""


def _refuse_secrets_in_config(store_root: Path) -> None:
    """Fail closed if `<store>/config.toml` still holds anything secret-shaped."""
    from engram import secrets as secrets_mod

    path = Path(store_root) / "config.toml"
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    if (found := secrets_mod.scan(text)):
        kinds = ", ".join(sorted({f.kind for f in found}))
        raise SyncRefused(
            f"{path} still contains something secret-shaped ({kinds}) and this push would seal it "
            f"onto the transport. Move it to {config.machine_secrets_path()} — machine scope, never "
            f"synced — and push again. Nothing was written.")


def behind(store_root: Path, tp, vault: str | None = None) -> list[str]:
    """Which devices have published work THIS machine has not pulled. `[]` means current."""
    from engram.sync import keyring

    ring = keyring.load(tp, vault or keyring.DEFAULT_VAULT)
    raw = tp.get(crypto.object_id(ring.name_key, MANIFEST))
    if raw is None:
        return []                       # nothing published ⇒ nothing to be behind on
    doc = _manifest_doc(_unpack(crypto.open_for(tp, raw, vault)))
    seen = _read_heads(store_root)
    return sorted(dev for dev, n in (doc.get("counters") or {}).items()
                  if int(n) > int(seen.get(dev, 0)))

def shred(tp, vault: str | None = None) -> int:
    """CRYPTO-SHRED this vault: overwrite every wrapped keyring with random bytes. Returns how many."""
    from engram.sync import keyring

    v = vault or keyring.DEFAULT_VAULT
    ring = keyring.load(tp, v)
    if ring is None:
        raise KeyringUnavailable(
            "no keyring on this transport — refusing to report a shred that destroyed nothing")

    shredded = 0
    for pub in list(ring.devices):
        oid = keyring._oid(tp, pub, v)
        existing = tp.get(oid)
        if not existing:
            continue
        # `os.urandom`, not a PRNG: this is the byte pattern that must not be distinguishable from
        # the ciphertext it replaces, and it is the last thing to touch these bytes.
        tp.put(oid, os.urandom(len(existing)))
        shredded += 1
    return shredded


def push(store_root: Path, tp, key: bytes | None = None, full: bool = False,
         vault: str | None = None) -> int:
    """Seal every syncable object and hand it to `tp`. Returns the number of objects written."""
    ring = keyring.ensure(tp, vault or keyring.DEFAULT_VAULT)
    key = ring.name_key
    root = Path(store_root)

    # the store config is about to be sealed and shipped, so this is the moment its
    # machine-local half must already be gone. Migrate, then VERIFY: a migration is a best effort, a
    # refusal is a guarantee, and only the second one is a security property.
    config.migrate_machine_local(root)
    _refuse_secrets_in_config(root)

    paths = syncable_paths(root)

    present = set() if full else set(tp.ids())
    sent = {} if full else _read_pushed(root)
    now: dict = {}
    written = 0

    seg_counts: dict = {}
    for rel in paths:
        content = (root / rel).read_bytes()
        # a chain is append-only, so it ships as segments and an append costs the OPEN one
        # rather than the whole 3.6 MB file. Pages deliberately do NOT take this path — their middles
        # are rewritten, so segmenting one would re-send everything after the edit and buy nothing.
        if segments.is_chain(rel):
            written += _push_segments(tp, key, rel, content, vault, sent, present, now, full)
            seg_counts[rel] = len(segments.split(content))
            merge.base_set(root, rel, content)
            continue
        digest = hashlib.sha256(content).hexdigest()
        oid = crypto.object_id(key, rel)
        now[rel] = digest
        if not full and sent.get(rel) == digest and oid in present:
            merge.base_set(root, rel, content)     # unchanged, but still the merge ancestor
            continue
        tp.put(oid, crypto.seal_for(tp, content, vault))
        written += 1
        # After a push, what the transport holds IS this machine's last-synced state — so it is the
        # ancestor the next 3-way merge must diff against. Recording it here (rather than only on
        # pull) is what makes the FIRST divergence after a push mergeable instead of a bare fork.
        merge.base_set(root, rel, content)
    # The manifest LAST: until it lands, a puller sees the previous (consistent) view rather than a
    # half-published one. It is the only thing that maps ids back to paths, so it is also the only
    # object whose absence makes the rest unreadable — which is why it is sealed like any other.
    known = set(paths)
    counters: dict = {}
    seg_known: dict = {}
    prev = tp.get(crypto.object_id(key, MANIFEST))
    if prev is not None:                       # keep other devices' paths; a push is not a delete
        doc = _manifest_doc(_unpack(crypto.open_for(tp, prev, vault)))
        known |= set(doc["paths"])
        counters = dict(doc["counters"])
        seg_known = dict(doc["segments"])      # another device's chains stay addressable
    # This device's own counts win for its own paths: it just wrote them, so it is the authority on
    # how many segments they now have.
    seg_known.update(seg_counts)

    from engram.device import device_id
    me = device_id()
    counters[me] = int(counters.get(me, 0)) + 1
    tp.put(crypto.object_id(key, MANIFEST), crypto.seal_for(
        tp, _pack({"paths": sorted(known), "counters": counters, "segments": seg_known}), vault))
    _write_heads(root, _read_heads(root) | {k: max(_read_heads(root).get(k, 0), int(v))
                                            for k, v in counters.items()})
    _write_pushed(root, now)                   # only after the manifest lands, so a failed push retries
    return written


def _pack(doc: dict) -> bytes:
    """Manifest bytes: gzip'd JSON, marked so an older/newer reader can tell which it has."""
    import gzip
    return b"MZ1" + gzip.compress(json.dumps(doc).encode("utf-8"), mtime=0)


def _unpack(raw: bytes):
    """Accept packed AND plain JSON — a store written before this change must still read."""
    import gzip
    if raw.startswith(b"MZ1"):
        return json.loads(gzip.decompress(raw[3:]).decode("utf-8"))
    return json.loads(raw.decode("utf-8"))


def _manifest_doc(raw) -> dict:
    """Accept both manifest shapes. A bare list is the format from before the manifest carried counters,
    and a store written by the previous version must still be readable: no flag day, as when chains
    became per-device.
    """
    if isinstance(raw, list):
        return {"paths": raw, "counters": {}, "segments": {}}
    # `segments` absent = a pre-S1-14 manifest, where every path is one whole object. Defaulting it
    # to empty is what makes that store readable without a flag day, exactly as `counters` did.
    return {"paths": raw.get("paths", []), "counters": raw.get("counters", {}),
            "segments": raw.get("segments", {})}


def verify_push(store_root: Path, tp, key: bytes | None = None,
                vault: str | None = None) -> tuple[int, int]:
    """Read back what was just written and prove one object still opens. `(objects_present, checked)`."""
    key = keyring.load(tp, vault or keyring.DEFAULT_VAULT).name_key
    root = Path(store_root)
    present = len(tp.ids())
    paths = syncable_paths(root)
    if not paths:
        return present, 0
    rel = paths[0]
    source = (root / rel).read_bytes()
    # `paths` is sorted, so `paths[0]` is often a CHAIN — which no longer has a whole-file
    # object. Reassembling through the same `_fetch` the pull uses keeps this a real end-to-end
    # check; asking for a whole object here would have raised on every segmented store.
    nsegs = len(segments.split(source)) if segments.is_chain(rel) else 0
    got = _fetch(tp, key, rel, nsegs, vault)
    if got is None:
        raise RuntimeError(f"push wrote nothing addressable for {rel!r} — the transport is not holding it")
    if got != source:
        raise RuntimeError(f"the object for {rel!r} did not open back to its source — the seal is broken")
    return present, 1


def _fetch(tp, key: bytes, rel: str, nsegs: int, vault: str | None) -> bytes | None:
    """Reconstruct one store path from the transport — a whole object, or a chain's SEGMENTS."""
    if not nsegs:
        blob = tp.get(crypto.object_id(key, rel))
        return None if blob is None else crypto.open_for(tp, blob, vault)
    out = []
    for k in range(nsegs):
        blob = tp.get(crypto.object_id(key, segments.segment_path(rel, k)))
        if blob is None:
            return None
        out.append(crypto.open_for(tp, blob, vault))
    return b"".join(out)


def _push_segments(tp, key: bytes, rel: str, content: bytes, vault: str | None,
                   sent: dict, present: set, now: dict, full: bool) -> int:
    """Ship a chain as segments, re-sending only the open one. Returns objects written."""
    segs = segments.split(content)
    sealed = segments.open_segment(content)
    written = 0
    for k, seg in enumerate(segs):
        spath = segments.segment_path(rel, k)
        oid = crypto.object_id(key, spath)
        prior = sent.get(spath)
        if not full and k < sealed and prior and oid in present:
            now[spath] = prior
            continue
        digest = hashlib.sha256(seg).hexdigest()
        now[spath] = digest
        if not full and prior == digest and oid in present:
            continue
        tp.put(oid, crypto.seal_for(tp, seg, vault))
        written += 1
    return written


def _write(target: Path, content: bytes) -> None:
    """Publish a file atomically. One definition, because a reader must never see a half-written page and a
    second copy of this is how one caller eventually forgets the rename.
    """
    atomic_write_stream(target, (content,))        # and that one definition is the engine's one writer


def _is_page(rel: str) -> bool:
    """A page of the store itself: `pages/<name>.md`, the one place a name's departure is asked about."""
    return rel.startswith("pages/") and rel.count("/") == 1 and rel.endswith(".md")


def _safe_target(store_root: Path, rel: str) -> Path | None:
    """Resolve a manifest entry to a path INSIDE the store, or `None` to refuse it."""
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or not is_syncable(rel):
        return None
    root = Path(store_root).resolve()
    target = (root / rel).resolve()
    if root not in target.parents and target != root:
        return None
    return root / rel


def pull(store_root: Path, tp, key: bytes | None = None, vault: str | None = None) -> dict:
    """Fetch everything the transport holds into this store. Never overwrites a local edit."""
    key = keyring.load(tp, vault or keyring.DEFAULT_VAULT).name_key
    root = Path(store_root)
    out = {"written": 0, "merged": 0, "identical": 0,
           "conflicts": [], "refused": [], "missing": [], "tiers": {}, "retired": [], "departed": []}

    raw = tp.get(crypto.object_id(key, MANIFEST))
    if raw is None:
        return out
    doc = _manifest_doc(_unpack(crypto.open_for(tp, raw, vault)))
    # The freshness check FIRST, before a single byte is written: a refusal must leave the
    # store untouched, or the attack partially succeeded — which is worse than failing, because it
    # looks like it worked.
    merged_heads = _check_freshness(root, doc["counters"])
    paths = doc["paths"]
    seg = doc["segments"]                      # rel -> segment count, absent = whole object
    # The chains before the pages: what the log says about a page's name is asked before that page is written.
    paths = sorted(paths, key=_is_page)
    gone = None

    for rel in paths:
        target = _safe_target(root, rel)
        if target is None:
            out["refused"].append(rel)
            continue
        if _is_page(rel):
            if gone is None:
                from engram import retire as _retire
                from engram.store import Store
                gone = _retire.departed(Store(root))
                out["retired"] = _retire.apply_at_pull(root, gone)   # a page another device retired leaves here too
            if Path(rel).stem in gone and not target.exists():
                out["departed"].append(rel)    # retired, merged or renamed away: a push is not a delete, and this is
                continue                       # where the page would have come back
        incoming = _fetch(tp, key, rel, int(seg.get(rel, 0)), vault)
        if incoming is None:
            out["missing"].append(rel)
            continue
        if not target.exists():
            _write(target, incoming)
            merge.base_set(root, rel, incoming)
            out["written"] += 1
            continue

        local = target.read_bytes()
        resolved, tier = resolve(tp, key, merge.base_get(root, rel), local, incoming, vault)
        out["tiers"][tier] = out["tiers"].get(tier, 0) + 1
        if tier == "identical":
            merge.base_set(root, rel, incoming)
            out["identical"] += 1
        elif resolved is None:
            out["conflicts"].append(rel)
        else:
            if resolved != local:
                _write(target, resolved)
                out["merged" if tier.startswith("merged") else "written"] += 1
            else:
                out["identical"] += 1
            merge.base_set(root, rel, resolved)
    _write_heads(root, merged_heads)
    return out


def resolve(tp, key: bytes, base: bytes | None, local: bytes, incoming: bytes,
            vault: str | None = None) -> tuple[bytes | None, str]:
    """Reconcile, preferring a merge one of this user's devices has ALREADY published."""
    mid = merge.merge_id(local, incoming)
    oid = crypto.object_id(key, merge.merge_object_path(mid))
    cached = tp.get(oid)
    if cached is not None:
        return crypto.open_for(tp, cached, vault), "merged-adopted"

    resolved, tier = merge.reconcile(base, local, incoming)
    if resolved is not None and tier == "merged":
        # Publish so the other device adopts instead of recomputing. A fork is deliberately NOT
        # published: there is no resolution to share, and writing one would assert agreement we do
        # not have.
        tp.put(oid, crypto.seal_for(tp, resolved, vault))
    return resolved, tier
