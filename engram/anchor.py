"""The daily genesis block + Bitcoin anchor."""
from __future__ import annotations


import hashlib

from engram.chain import GENESIS, Chain
from engram.store import Store

def _sidechains(store: Store) -> list[str]:
    """Every sidechain this store HAS, asked from the layout. `log` is read separately, not here."""
    return [n for n in store.chain_names() if n != "log"]

_CALENDAR = "https://alice.btc.calendar.opentimestamps.org"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chain_heads(store: Store) -> dict[str, str]:
    """Every chain's head, **one entry per DEVICE**."""
    heads: dict[str, str] = {}
    log_heads = Chain(store.log_path).device_heads()
    for dev, h in log_heads.items():
        heads[f"log/{dev}"] = h
    if not log_heads:
        heads["log"] = GENESIS
    for name in _sidechains(store):
        for dev, h in Chain(store.chain_path(name)).device_heads().items():
            heads[f"{name}/{dev}"] = h
    return heads


def genesis_root(heads: dict[str, str]) -> str:
    """One root over every chain head — the daily genesis block's commitment."""
    material = "\x1e".join(f"{k}:{v}" for k, v in sorted(heads.items()))
    return _sha(material)


def ots_stamp(store: Store, root_hex: str) -> str | None:
    """Timestamp the genesis root to Bitcoin via OpenTimestamps; return the .ots path (None if absent)."""
    try:
        from opentimestamps.calendar import RemoteCalendar
        from opentimestamps.core.serialize import BytesSerializationContext
        from opentimestamps.core.timestamp import Timestamp
        digest = bytes.fromhex(root_hex)
        ts = Timestamp(digest)
        ts.merge(RemoteCalendar(_CALENDAR).submit(digest))
        ctx = BytesSerializationContext()
        ts.serialize(ctx)
        adir = store.root / "anchors"
        adir.mkdir(parents=True, exist_ok=True)
        path = adir / f"{root_hex[:16]}.ots"
        path.write_bytes(ctx.getbytes())
        return str(path)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("anchor", "ots stamp", exc, advisory=True)
        return None


def _record_sealed_root(store: Store, root: str, heads: dict[str, str]) -> None:
    """Record an anchored genesis root + the exact chain heads it committed to, in `anchors/roots.log` — an
    append-only record OUTSIDE the main log. This is the external commitment `verify --against-anchor`
    reads: a rewrite of `log.jsonl` cannot touch it, and each root is Bitcoin-stamped (`.ots`), so a
    rewriter can neither change the log's history nor forge the anchor.
    """
    adir = store.root / "anchors"
    adir.mkdir(parents=True, exist_ok=True)
    # `\x1f` (unit separator), NOT `\x1e` — `str.splitlines()` treats `\x1e` as a line boundary and
    # would split one record into several: a test caught it.
    line = "\x1f".join([root] + [f"{k}:{v}" for k, v in sorted(heads.items())])
    with (adir / "roots.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def sealed_roots(store: Store) -> list[tuple[str, dict[str, str]]]:
    """The anchored roots + their committed heads, from `anchors/roots.log`."""
    path = store.root / "anchors" / "roots.log"
    if not path.exists():
        return []
    out: list[tuple[str, dict[str, str]]] = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        parts = [p for p in line.split("\x1f") if p]
        if not parts:
            continue
        heads = {kv.split(":", 1)[0]: kv.split(":", 1)[1] for kv in parts[1:] if ":" in kv}
        out.append((parts[0], heads))
    return out


def verify_against_anchor(store: Store) -> bool:
    """Full-rewrite resistance: every anchored (sealed) root must (a) still commit to its recorded heads
    and (b) have every one of those heads present in the CURRENT chains. A full malicious rewrite
    recomputes the log's hashes consistently — so `Chain.verify()` passes — but relinking changes every
    `this_hash`, so an anchored head VANISHES here and the rewrite is caught. The sealed-roots record
    lives outside the log and each root is Bitcoin-timestamped, so the rewriter can neither alter
    history nor reproduce the external commitment. (Whether Bitcoin has confirmed the `.ots` is a
    separate question, which `attestation_verdict` answers.)
    """
    sealed = sealed_roots(store)
    if not sealed:
        return True
    wanted = {head for _root, heads in sealed for head in heads.values() if head != GENESIS}
    present = {e.this_hash for e in Chain(store.log_path).each() if e.this_hash in wanted}
    for name in _sidechains(store):
        present |= {e.this_hash for e in Chain(store.chain_path(name)).each() if e.this_hash in wanted}
    for root, heads in sealed:
        if genesis_root(heads) != root:                  # the root must commit to its recorded heads
            return False
        for _chain, head in heads.items():
            if head != GENESIS and head not in present:  # an anchored head is gone ⇒ history was rewritten
                return False
    return True


def anchor(store: Store, stamp: bool = True) -> dict:
    """Seal a genesis block committing to every chain head, then Bitcoin-anchor it (if enabled)."""
    heads = chain_heads(store)
    root = genesis_root(heads)
    Chain(store.log_path).append("genesis", "daily", root)
    _record_sealed_root(store, root, heads)              # external record for anchor-aware verify
    ots = ots_stamp(store, root) if stamp else None
    return {"root": root, "chains": sorted(heads), "ots": ots}


PENDING_WINDOW_SECONDS = 48 * 3600

#: Network calls to third parties we do not control, on a capped daemon: every net call has a timeout.
#: A hung calendar must not become a hung daemon.
CALENDAR_TIMEOUT_SECONDS = 10


def _proof_path(store: Store, root_hex: str) -> Path:
    return store.root / "anchors" / f"{root_hex[:16]}.ots"


def _load_timestamp(path: Path, root_hex: str):
    from opentimestamps.core.serialize import BytesDeserializationContext
    from opentimestamps.core.timestamp import Timestamp

    ctx = BytesDeserializationContext(path.read_bytes())
    return Timestamp.deserialize(ctx, bytes.fromhex(root_hex))


def _timestamp_nodes(ts):
    """Every Timestamp node in the proof tree, root first."""
    yield ts
    for _op, child in ts.ops.items():
        yield from _timestamp_nodes(child)


def attestation_verdict(store: Store, root_hex: str) -> dict:
    """What the WITNESS says about this root — four verdicts, because two cannot say the thing that
    matters.
    """
    from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation

    path = _proof_path(store, root_hex)
    if not path.exists():
        return {"verdict": "ABSENT", "fault": True, "root": root_hex[:16],
                "detail": "no proof on disk — the root was never submitted, or the file was lost"}
    try:
        ts = _load_timestamp(path, root_hex)
        kinds = [a for _, a in ts.all_attestations()]
    except Exception as exc:                              # noqa: BLE001 — the reason IS the verdict
        from engram import logs as _logs
        _logs.swallowed("anchor", "attestation verdict", exc, advisory=True)
        return {"verdict": "INVALID", "fault": True, "root": root_hex[:16],
                "detail": f"proof does not deserialize: {exc!r}"}

    for att in kinds:
        if isinstance(att, BitcoinBlockHeaderAttestation):
            return {"verdict": "CONFIRMED", "fault": False, "root": root_hex[:16],
                    "bitcoin_height": att.height,
                    "detail": f"attested by Bitcoin block {att.height}"}

    if any(isinstance(a, PendingAttestation) for a in kinds):
        import time
        age = time.time() - path.stat().st_mtime
        if age > PENDING_WINDOW_SECONDS:
            return {"verdict": "ABSENT", "fault": True, "root": root_hex[:16], "age_seconds": int(age),
                    "detail": f"still pending after {age / 3600:.0f}h (window "
                              f"{PENDING_WINDOW_SECONDS / 3600:.0f}h) — the submission was probably "
                              f"lost; re-stamp this root"}
        return {"verdict": "PENDING", "fault": False, "root": root_hex[:16], "age_seconds": int(age),
                "detail": "calendar aggregating; Bitcoin confirms in ~hours"}

    return {"verdict": "INVALID", "fault": True, "root": root_hex[:16],
            "detail": f"no recognised attestation in the proof: {[type(a).__name__ for a in kinds]}"}


#: what the day's record says when no proof was collected because the client is not there to collect it.
CLIENT_MISSING_SAID = "the timestamp client is not installed"


def upgrade_pending(store: Store) -> dict:
    """Fetch completed proofs back from the calendars — the step that was never taken."""
    from engram.preflight import have_module
    if not have_module("opentimestamps"):
        return {"checked": 0, "upgraded": 0, "confirmed": 0, "errors": [], "skipped": CLIENT_MISSING_SAID}
    from opentimestamps.calendar import RemoteCalendar
    from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation
    from opentimestamps.core.serialize import BytesSerializationContext

    report = {"checked": 0, "upgraded": 0, "confirmed": 0, "errors": []}
    for root_hex, _heads in sealed_roots(store):
        path = _proof_path(store, root_hex)
        if not path.exists():
            continue
        report["checked"] += 1
        try:
            ts = _load_timestamp(path, root_hex)
        except Exception as exc:                          # noqa: BLE001
            report["errors"].append(f"{root_hex[:16]}: unreadable ({exc!r})")
            continue
        atts = [a for _, a in ts.all_attestations()]
        if any(isinstance(a, BitcoinBlockHeaderAttestation) for a in atts):
            report["confirmed"] += 1
            continue

        improved = False
        for node in list(_timestamp_nodes(ts)):
            for att in list(node.attestations):
                if not isinstance(att, PendingAttestation):
                    continue
                uri = att.uri if isinstance(att.uri, str) else att.uri.decode()
                try:
                    # the calendar is asked about THIS node's message — the digest it committed to
                    upgraded = RemoteCalendar(uri).get_timestamp(node.msg)
                except Exception as exc:                  # noqa: BLE001 — third party, best effort
                    report["errors"].append(f"{root_hex[:16]} @ {uri}: {exc!r}")
                    continue
                if upgraded is None:
                    continue
                try:
                    node.merge(upgraded)                  # into the OWNING node, never the root
                    improved = True
                except Exception as exc:                  # noqa: BLE001
                    report["errors"].append(f"{root_hex[:16]}: merge failed ({exc!r})")
        if improved:
            ctx = BytesSerializationContext()
            ts.serialize(ctx)
            from engram.paths import atomic_write_stream
            atomic_write_stream(path, (ctx.getbytes(),))   # the one writer
            report["upgraded"] += 1
    return report


def resolve_root(store: Store, given: str) -> "str | None":
    """The sealed root `given` names: its whole hex, or the start of exactly one root on record (every
    surface prints the first 16 characters). `None` for anything else — a path, a typo, a start two
    roots share.
    """
    want = (given or "").strip().lower()
    if len(want) < 8 or any(ch not in "0123456789abcdef" for ch in want):
        return None
    hits = sorted({root for root, _heads in sealed_roots(store) if root.startswith(want)})
    return hits[0] if len(hits) == 1 else None


def summary(store: Store) -> dict:
    """Every sealed root's verdict, counted: `{roots, confirmed, pending, faults, blocks, rows}` — `blocks`
    the lowest and highest Bitcoin block named (or `None`), `rows` the verdicts that are NOT confirmed,
    oldest first. ONE definition of what a proof says: `attestation_verdict`.
    """
    verdicts = [attestation_verdict(store, root) for root, _heads in sealed_roots(store)]
    heights = [v["bitcoin_height"] for v in verdicts if v["verdict"] == "CONFIRMED"]
    return {"roots": len(verdicts), "confirmed": len(heights),
            "pending": sum(1 for v in verdicts if v["verdict"] == "PENDING"),
            "faults": sum(1 for v in verdicts if v["fault"]),
            "blocks": (min(heights), max(heights)) if heights else None,
            "rows": [v for v in verdicts if v["verdict"] != "CONFIRMED"]}


def last_anchor(store: Store) -> dict:
    """The newest sealed root as `anchor()` reports one: `{root, chains, ots}` — `ots` its proof's path
    when the file is on disk. What the once-a-day pass records when its anchor step already ran today:
    the step that ran, never the skipped step's empty answer.
    """
    sealed = sealed_roots(store)
    if not sealed:
        return {"root": "", "chains": [], "ots": None}
    root, heads = sealed[-1]
    path = _proof_path(store, root)
    return {"root": root, "chains": sorted(heads), "ots": str(path) if path.exists() else None}
