"""The advisor's offer ledger — a sealed `advise` sidechain."""
from __future__ import annotations

from engram.chain import Chain, ReadOnlyChain
from engram.store import Store

#: The sidechain's name (`store/chains/advise.jsonl`).
CHAIN = "advise"

#: The silence sidechain (`store/chains/advise_silence.jsonl`) — see the module docstring for why the
#: two are not one file.
SILENCE_CHAIN = "advise_silence"

#: The one event kind recorded here: a card was surfaced for a page, in a session.
OFFER = "offer"

#: The advisor ran and decided to say nothing. `page` carries WHICH silence (a `core.SILENCE_*` slug).
SILENCE = "silence"

PULL = "pull"       # the card led to the page being read — OBSERVED
USE = "use"
ACTED = "acted"     # the claim the card made was OBSERVED to happen


def _chain(store: Store, name: str = CHAIN) -> Chain:
    store.chains_dir.mkdir(parents=True, exist_ok=True)
    return Chain(store.chain_path(name))


#: Separates the session id from the interpretation that produced the offer, inside the event's one
#: content slot. Same idiom `cmd_observe` already uses for its attestation payload.
EDGE_SEP = "\x1f"


def record_offer(store: Store, page: str, session_id: str | None, interp_hash: str = "",
                 via_pattern: str = "", checkpoint: str = "", project: str = "") -> None:
    """Seal that `page` was offered in `session_id`, and THROUGH WHICH interpretation."""
    if not project and session_id:
        from engram import session as _session

        project = _session.project_for_session(store.root, session_id)

    if project:
        tail = EDGE_SEP + EDGE_SEP.join((interp_hash, via_pattern, checkpoint, project))
    else:
        tail = f"{EDGE_SEP}{interp_hash}" if (interp_hash or via_pattern or checkpoint) else ""
        if via_pattern or checkpoint:
            tail += f"{EDGE_SEP}{via_pattern}"
        if checkpoint:
            tail += f"{EDGE_SEP}{checkpoint}"
    _chain(store).append(OFFER, page, f"{session_id or ''}{tail}")
    note_offer(store, page, session_id)      # the session's record moves with the chain


def offers_by_checkpoint(store: Store) -> dict[str, int]:
    """`{checkpoint: offers}` — WHERE the advisor spoke, not just what it said."""
    out: dict[str, int] = {}
    for ev in Chain(store.chain_path(CHAIN)).events():        # see `counts`: no path guard
        if ev.kind != OFFER:
            continue
        parts = (ev.content_hash or "").split(EDGE_SEP)
        where = parts[3] if len(parts) > 3 else ""
        out[where] = out.get(where, 0) + 1
    return out


def record_silence(store: Store, reason: str, session_id: str | None) -> None:
    """Seal that the advisor RAN and chose to say nothing, and which silence it was."""
    try:
        _chain(store, SILENCE_CHAIN).append(SILENCE, reason, session_id or "")
    except (ReadOnlyChain, OSError):
        pass          # silent-ok: a deliberately fenced chain and a missing store are NORMAL
    except Exception as exc:      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("advise", "sealing an advisor silence", exc, advisory=False)


NOT_CONSIDERED = {"context-too-short", "no-index"}


def record_pull(store: Store, page: str, session_id: str | None) -> None:
    """Seal that an advisor card led to the page being READ (the `pulled` stage of the advisor's funnel).
    Observed, not declared: it fires because `engram ask --from-advisor` actually ran.
    """
    try:
        _chain(store).append(PULL, page, session_id or "")
    except (ReadOnlyChain, OSError):
        pass


def record_use(store: Store, page: str, session_id: str | None) -> None:
    """Seal that a card was USED without needing the page (the `used` stage of the advisor's funnel).
    **Self-reported.**
    """
    try:
        _chain(store).append(USE, page, session_id or "")
    except (ReadOnlyChain, OSError):
        pass


def offer_attribution(store: Store, page: str, session_id: str | None) -> str:
    """The TAIL of the most recent offer of `page` in `session_id` — `interp␟pattern␟checkpoint`."""
    sid = session_id or ""
    tail = ""
    for ev in _chain(store).events():
        if ev.kind != OFFER or ev.page != page:
            continue
        parts = (ev.content_hash or "").split(EDGE_SEP)
        if parts and parts[0] == sid:
            tail = EDGE_SEP.join(parts[1:])
    return tail


def record_acted(store: Store, page: str, session_id: str | None, attribution: str = "",
                 project: str = "") -> None:
    """Seal that the CLAIM a card made was OBSERVED to happen."""
    if not project and session_id:
        from engram import session as _session

        project = _session.project_for_session(store.root, session_id)

    # fixed shape when a project is stamped, for the same reason as `record_offer`.
    if project:
        tail = EDGE_SEP + EDGE_SEP.join((attribution, project))
    else:
        tail = f"{EDGE_SEP}{attribution}" if attribution else ""
    try:
        _chain(store).append(ACTED, page, f"{session_id or ''}{tail}")
    except (ReadOnlyChain, OSError):
        pass


def _acted_events(store: Store) -> list:
    """The `ACTED` rows that COUNT — the ONE reader of them."""
    from engram import schema as _schema
    from engram.store import parse_page as _parse
    kinds: dict[str, str] = {}
    out = []
    for ev in _chain(store).events():
        if ev.kind != ACTED:
            continue
        if ev.page not in kinds:
            p = store.pages_dir / f"{ev.page}.md"
            kinds[ev.page] = _parse(p).kind if p.exists() else ""
        if kinds[ev.page] == "" or kinds[ev.page] in _schema.OUTCOMES_BY:
            out.append(ev)
    return out


def acted(store: Store, session_id: str | None) -> set[str]:
    """Pages whose claim was observed to happen in `session_id`."""
    sid = session_id or ""
    return {ev.page for ev in _acted_events(store) if (ev.content_hash or "").split(EDGE_SEP)[0] == sid}


def acted_edges(store: Store) -> dict[tuple[str, str], int]:
    """`{(page, interp_hash): times the claim was observed to happen}` — the signal the CONTEXT layer
    consumes. Mirrors `offered_edges`, so a rate is a division of two things shaped the same way.
    """
    out: dict[tuple[str, str], int] = {}
    for ev in _acted_events(store):
        parts = (ev.content_hash or "").split(EDGE_SEP)
        interp = parts[1] if len(parts) > 1 else ""
        if interp:
            out[(ev.page, interp)] = out.get((ev.page, interp), 0) + 1
    return out


def project_of_offer(store: Store, page: str, session_id: str | None) -> str:
    """The project STAMPED on the most recent offer of `page` in this session."""
    sid = session_id or ""
    found = ""
    for ev in _chain(store).events():
        if ev.kind != OFFER or ev.page != page:
            continue
        parts = (ev.content_hash or "").split(EDGE_SEP)
        if parts and parts[0] == sid and len(parts) >= 5:
            found = parts[4]
    return found


def acted_by_project(store: Store) -> set[tuple[str, str]]:
    """`{(page, project)}` for outcomes that carry a stamped project: what project scoping reads. An
    outcome without one is simply absent: unscoped is not the same as global.
    """
    out: set[tuple[str, str]] = set()
    for ev in _acted_events(store):
        parts = (ev.content_hash or "").split(EDGE_SEP)
        if len(parts) >= 3 and parts[2]:
            out.add((ev.page, parts[2]))
    return out


def _order_key(ev) -> tuple:
    """Sortable position of an event. `hlc` orders within a day; `ts` is the day."""
    try:
        hlc = float(getattr(ev, "hlc", "") or 0)
    except (TypeError, ValueError):
        hlc = 0.0
    return (getattr(ev, "ts", "") or "", hlc)


def _session_of_offer(ev) -> str:
    r"""An offer stores `session\x1finterp\x1fpattern`. Slot 0 is the session."""
    return (ev.content_hash or "").split(EDGE_SEP)[0]


def funnel(store: Store, session_id: str | None = None) -> dict[str, int]:
    """`(offered -> pulled -> used)` for the advisor: its funnel, THREE numbers by evidence strength."""
    from engram import cites as _cites

    def _n(kind: str) -> int:
        return sum(1 for ev in Chain(store.chain_path(CHAIN)).events()
                   if ev.kind == kind
                   and (session_id is None or _session_of_offer(ev) == session_id))

    # earliest offer per (page, session) — the moment the card could first have caused a read
    first_offer: dict[tuple[str, str], tuple] = {}
    for ev in Chain(store.chain_path(CHAIN)).events():
        if ev.kind != OFFER:
            continue
        sess = _session_of_offer(ev)
        if not sess or (session_id is not None and sess != session_id):
            continue
        key = (ev.page, sess)
        pos = _order_key(ev)
        if key not in first_offer or pos < first_offer[key]:
            first_offer[key] = pos

    co_occurring, unorderable = set(), set()
    for ev in Chain(store.log_path).events():
        if ev.kind != "cite":
            continue
        sess = _cites.session_of(ev.content_hash)
        if not sess:
            continue                    # no session on the cite: unattributable, and not guessed at
        key = (ev.page, sess)
        offered_at = first_offer.get(key)
        if offered_at is None:
            continue
        pos = _order_key(ev)
        if pos > offered_at:
            co_occurring.add(key)
        elif pos == offered_at:
            unorderable.add(key)        # the cite and the offer share a clock key: order UNKNOWABLE

    # ⚠️ `acted` sits BESIDE `used_declared`, never inside it. The ledger's own rule: self-reported
    # signal may not be summed with observed signal. `acted` is the only entry here that nobody
    # declares — a card's claim was watched happening.
    return {"offered": _n(OFFER),
            "attributed": _n(PULL),
            "co_occurring": len(co_occurring),
            # A stage of its own, beside the others and summed into none of them: these are
            # pairs whose order the clock cannot resolve, so they are neither evidence of a read the card
            # caused nor evidence that it caused none.
            "unorderable": len(unorderable),
            "acted": sum(1 for ev in _acted_events(store)          # the one reader of ACTED
                         if session_id is None or _session_of_offer(ev) == session_id),
            "used_declared": _n(USE)}


def counts(store: Store, session_id: str | None = None) -> dict[str, int]:
    """Live advisor counts — offers, silences, and the split that makes them mean something."""
    def _events(name: str, kind: str):
        return [ev for ev in Chain(store.chain_path(name)).events()
                if ev.kind == kind and (session_id is None or ev.content_hash == session_id)]

    offer_events = _events(CHAIN, OFFER)
    offers = len(offer_events)
    silences = _events(SILENCE_CHAIN, SILENCE)
    declined = sum(1 for ev in silences if ev.page not in NOT_CONSIDERED)
    reasons: dict[str, int] = {}
    last: dict[str, str] = {}                       # each reason's latest date — a crash says WHEN
    for ev in silences:
        reasons[ev.page] = reasons.get(ev.page, 0) + 1
        last[ev.page] = max(last.get(ev.page, ""), ev.ts[:10])
    # these counts are ALL-TIME; `since` lets every surface say so, beside a windowed NET.
    since = min((ev.ts[:10] for ev in (*offer_events, *silences) if ev.ts), default=None)
    return {"offers": offers, "silences": len(silences), "declined": declined,
            "considered": offers + declined, "invocations": offers + len(silences),
            "reasons": reasons, "reason_last": last, "since": since}


_OFFERED_DIR = ".offered"


def _offered_path(store: Store, session_id: str) -> "Path | None":
    """One file per session. `None` when the id cannot be a filename — refused, never sanitised: a session
    id that needs escaping is a bug upstream, and rewriting it would hide it.
    """
    from pathlib import Path as _P

    sid = (session_id or "").strip()
    if not sid or "/" in sid or sid in (".", "..") or len(sid) > 128:
        return None
    return _P(store.root) / _OFFERED_DIR / f"{sid}.json"


def _chain_position(store: Store) -> list:
    """`(size, mtime_ns)` per advise-chain device file — the SAME identity key `Chain._read`'s cache and
    the index fingerprint use. Not an event count of our own: `chain._tail_event` warns that *"a cached
    head is a second copy of a load-bearing fact"*.
    """
    from engram.chain import Chain

    out = []
    for f in Chain(store.chain_path(CHAIN))._device_files():
        try:
            st = f.stat()
            out.append([f"{f.parent.name}/{f.name}", st.st_size, st.st_mtime_ns])
        except OSError:
            continue
    return sorted(out)


def note_offer(store: Store, page: str, session_id: str | None) -> None:
    """Fold ONE offer into this session's record — called by `record_offer`, after the seal."""
    import json as _json
    from engram.paths import atomic_write

    path = _offered_path(store, session_id or "")
    if path is None:
        return
    try:
        rec = _json.loads(path.read_text(encoding="utf-8"))
        pages = set(rec.get("pages", ()))
    except (OSError, ValueError):
        pages = set()
    pages.add(page)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, _json.dumps({"at": _chain_position(store), "pages": sorted(pages)}))


def offered(store: Store, session_id: str | None) -> set[str]:
    """Every page already offered in `session_id`: the set a new offer must not repeat."""
    import json as _json

    path = _offered_path(store, session_id or "")
    if path is not None:
        try:
            rec = _json.loads(path.read_text(encoding="utf-8"))
            if rec.get("at") == _chain_position(store):
                return set(rec.get("pages", ()))
        except (OSError, ValueError):
            pass                    # no record, or an unreadable one — the scan is the answer

    return {ev.page for ev in Chain(store.chain_path(CHAIN)).events()   # see `counts`: no path guard
            if ev.kind == OFFER
            and ev.content_hash.split(EDGE_SEP)[0] == (session_id or "")}


def offered_edges(store: Store) -> dict[tuple[str, str], int]:
    """`{(interpretation-hash, engram): times offered}`: the evidence for disputing an edge that is offered
    and never used, DERIVED from sealed events.
    """
    out: dict[tuple[str, str], int] = {}
    for ev in Chain(store.chain_path(CHAIN)).events():
        if ev.kind != OFFER or EDGE_SEP not in ev.content_hash:
            continue
        interp = ev.content_hash.split(EDGE_SEP)[1]
        if interp:
            out[(interp, ev.page)] = out.get((interp, ev.page), 0) + 1
    return out


def offered_by_pattern(store: Store) -> dict[tuple[str, str], int]:
    """`{(pattern-id, engram): times offered THROUGH that pattern}`: derived from sealed offers, never
    stored on the pattern.
    """
    out: dict[tuple[str, str], int] = {}
    for ev in Chain(store.chain_path(CHAIN)).events():
        if ev.kind != OFFER:
            continue
        parts = ev.content_hash.split(EDGE_SEP)
        if len(parts) < 3 or not parts[2]:
            continue
        out[(parts[2], ev.page)] = out.get((parts[2], ev.page), 0) + 1
    return out


def used_pages(store: Store) -> set[str]:
    """Every page a card was OBSERVED to lead to — `PULL` only."""
    ch = Chain(store.chain_path(CHAIN)).events()
    return {ev.page for ev in ch if ev.kind == PULL}


def edge_evidence(store: Store) -> tuple[dict[tuple[str, str], int], set[str]]:
    """`(offered_edges, used_pages)` from a SINGLE pass over the chain."""
    offered: dict[tuple[str, str], int] = {}
    used: set[str] = set()
    for ev in Chain(store.chain_path(CHAIN)).events():
        if ev.kind == OFFER:
            parts = ev.content_hash.split(EDGE_SEP)
            if len(parts) > 1 and parts[1]:
                key = (parts[1], ev.page)
                offered[key] = offered.get(key, 0) + 1
        elif ev.kind == PULL:
            used.add(ev.page)          # OBSERVED only — see `used_pages` and `signals`
    return offered, used
