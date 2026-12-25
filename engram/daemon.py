"""The daemon — runs the whole system on auto."""
from __future__ import annotations

import json
import os
import sys
import time

from engram import attest as _attest
from datetime import datetime
from pathlib import Path

from engram import chain as _chain_mod
from engram.chain import Chain
from engram import config
from engram import logs
from engram import mcp_reap
from engram.linter import Linter
from engram.links import suggest_links
from engram.store import Store, page_hash
from engram.paths import atomic_write


class AlreadyHeld(Exception):
    """`run` was asked to start a daemon on a store another daemon already holds."""

    def __init__(self, root: Path):
        super().__init__(
            f"engram daemon: another daemon already holds {root} — refusing to start a second "
            f"writer on one store. Stop that one first, or check `engram doctor`.")


def _anchor_ok(store: Store) -> bool:
    """The daemon's continuous full-rewrite check: the chains are still consistent with the externally-
    anchored roots. True when nothing is anchored yet — no external commitment to violate.
    """
    from engram.anchor import verify_against_anchor
    return verify_against_anchor(store)


def _default_falsifier_runner(claim_id: str) -> bool:
    """Run the named registry falsifier's proof; True iff it PASSES (green). A claim-id absent from the
    registry is a failure — a `tested` attestation pointing at nothing cannot stand. This is the real
    self-check the daemon runs; tests inject a deterministic runner instead.
    """
    import subprocess
    import sys
    repo = Path(__file__).resolve().parents[1]
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from tests.falsifiers import FALSIFIERS
    proof = next((f.proof for f in FALSIFIERS if f.id == claim_id), None)
    if proof is None:
        return False
    r = subprocess.run([sys.executable, "-m", "pytest", proof, "-x", "-q", "--no-header",
                        "-p", "no:cacheprovider"], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode == 0


def run_attestation_checks(store: Store, runner=None) -> int:
    """Re-run each LIVE `tested` attestation's registry falsifier; a red/missing result appends a `refute`
    event and returns how many were refuted (the auto-runner). Verification is self-checking: a `tested`
    claim that no longer holds is revoked by a NEW sealed event referencing the exact attestation
    payload — never a silent pass, never a deletion. The derivation (`Store._derived_axes`,
    `cli._real_attestations`) then drops the refuted attestation, so the page decays to `stale`.
    `runner` is injected in tests; the daemon uses the real one.
    """
    runner = runner or _default_falsifier_runner
    chain = Chain(store.chain_path("attest"))
    events = chain.events()
    refuted = {(e.page, e.content_hash) for e in events if e.kind == "refute"}
    n = 0
    for e in events:
        if e.kind != "attest" or (e.page, e.content_hash) in refuted:
            continue
        # ONE decoder; the format is owned by `engram/attest.py`.
        _a = _attest.decode(e.content_hash)
        if not _a.page_hash:
            continue
        dead = False
        if _a.method == "tested":                          # re-run the named registry falsifier
            dead = not runner(_a.evidence)                  # the evidence is the registry claim-id
        elif _a.method == "traced":                        # re-check the cited source hasn't moved (claim 6)
            dead = _source_moved(_a.evidence, _a.source_hash or "")
        if dead:
            chain.append("refute", e.page, e.content_hash)  # refute references the attest payload exactly
            refuted.add((e.page, e.content_hash))
            n += 1
    return n


def _source_moved(evidence: str, recorded: str) -> bool:
    """"""
    from engram.chain import content_hash

    if evidence.startswith("commit:"):
        from engram.cli import _commit_resolves, _commit_reverted
        sha = evidence[len("commit:"):]
        return (not _commit_resolves(sha)) or _commit_reverted(sha)
    path, _, line = evidence.rpartition(":")
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        return content_hash(lines[int(line) - 1]) != recorded
    except (OSError, ValueError, IndexError):
        return True


def confirm_commits(store: Store) -> dict:
    """"""
    from engram import schema
    from engram.chain import Chain
    from engram.cli import _commit_resolves, _commit_reverted
    from engram.store import page_hash

    chain = Chain(store.chain_path("attest"))
    checked = confirmed = reverted = unresolved = 0
    for page in store.pages():
        if not page.commits:
            continue
        checked += 1
        if any(_commit_reverted(sha) for sha in page.commits):
            reverted += 1
            continue                      # seals nothing — the page decays on evidence
        if not all(_commit_resolves(sha) for sha in page.commits):
            unresolved += 1
            continue
        method, evidence = schema.confirms_by(page.kind or "")
        if method != "traced":
            method, evidence = "traced", "commit"
        detail = f"{evidence}: {', '.join(page.commits)}"
        payload = _attest.encode(method, detail, page_hash(page))
        if chain.sealed(page.name, payload):        # idempotent: the tick runs every hour
            continue
        chain.append("attest", page.name, payload)
        confirmed += 1
    return {"commits_checked": checked, "commits_confirmed": confirmed,
            "commits_reverted": reverted, "commits_unresolved": unresolved}


def derive_cross_refs(store: Store, min_projects: int) -> int:
    """Auto-derive `cross-ref` attestations from the link graph (claim 7): a page independently linked by ≥
    `min_projects` DISTINCT projects earns a sealed `cross-ref` attestation (weight 2) carrying its
    corroboration ratio + the exact source set. Links from within ONE project are not independent, so a
    single-project cluster never qualifies. Each is a normal sealed/anchored attest event, consciously
    overridable by a later sealed event (a `refute` is honoured — a cross-ref already on the chain for
    the current content, live or refuted, is never recreated). Returns how many minted.
    """
    pages = store.pages()
    by_name = {p.name: p for p in pages}
    linker_projects: dict[str, set[str]] = {}
    for p in pages:
        for link in p.links:
            if link in by_name and link != p.name:
                linker_projects.setdefault(link, set()).update(p.projects)   # independent = distinct project
    chain = Chain(store.chain_path("attest"))
    seen: set[tuple[str, str]] = set()                                       # (page, page-hash) already cross-ref'd
    for e in chain.events():
        if e.kind == "attest":
            _a = _attest.decode(e.content_hash)
            if _a.page_hash and _a.method == "cross-ref":
                seen.add((e.page, _a.page_hash))
    n = 0
    for target, projs in linker_projects.items():
        if len(projs) < min_projects:
            continue
        h = page_hash(by_name[target])
        if (target, h) in seen:                                             # idempotent + respects overrides
            continue
        evidence = f"{len(projs)}/{min_projects}:{','.join(sorted(projs))}"  # ratio + exact source set
        chain.append("attest", target, _attest.encode("cross-ref", evidence, h))
        n += 1
    return n


def seal_changed(store: Store, chain: Chain) -> int:
    """Snapshot every page whose current whole-file hash is not yet in the chain; return how many were
    sealed. The snapshot binds the WHOLE FILE (frontmatter + body, `page_hash`) so a frontmatter edit is
    captured too — a content snapshot, never an attestation ( claim 1).
    """
    sealed = 0
    already = chain.sealed_keys()
    for page in store.pages():
        h = page_hash(page)
        if (page.name, h) not in already:
            chain.append("verify", page.name, h)
            already.add((page.name, h))   # keep the in-memory view true to what we just wrote
            sealed += 1

    from engram import context as _context
    from engram.chain import content_hash as _content_hash
    for node in _context.all_contexts(store.root):
        p = _context.path_for(store.root, node.id, node.src)
        try:
            h = _content_hash(p.read_text(encoding="utf-8"))
        except OSError:
            continue                      # a node that vanished mid-pass is next tick's problem
        if (node.id, h) not in already:
            chain.append("verify", node.id, h)
            already.add((node.id, h))
            sealed += 1

    from engram import patterns as _patterns
    for pat in _patterns.all_patterns(store.root):
        pp = _patterns.patterns_dir(store.root, pat["type"]) / f"{pat['id']}.json"
        try:
            h = _content_hash(pp.read_text(encoding="utf-8"))
        except OSError:
            continue
        if (pat["id"], h) not in already:
            chain.append("verify", pat["id"], h)
            already.add((pat["id"], h))
            sealed += 1
    return sealed


#: how many over-and-pageless sessions one slow tick pages (the hook does 3 per SessionStart).
CATCHUP_PER_TICK = 10


def tick(root: Path, attest_runner=None, *, daily_follows: bool = False) -> dict:
    """One maintenance cycle. Returns the status it also writes to store/daemon_status.json."""
    _slow_started = time.perf_counter()                     # the SLOW lane's real duration
    store = Store(root)
    store.harden()                                          # enforce owner-only perms every tick
    # every step below runs inside a named stage, so a slow cycle says where its time went and a cycle
    # killed at its ceiling says which stage it was in. A mark closes the stage before it.
    from engram import lanes as _lanes_st
    _stages = _lanes_st.Stages(_lanes_st.SLOW)
    # 🚨 the daemon reclaims its OWN abandoned claims. It is the actor that claims records,
    # so it is the actor that owes them a liveness contract — before this, `reclaim` ran only when a
    # human closed a session, and every daemon restart stranded the drain it was running.
    _stages.enter("queue-maintenance")
    from engram import queue as _queue_maint
    out_maint = _queue_maint.maintain(root)
    _stages.enter("session-pages")
    try:
        from engram import cli as _cli_catchup
        out_maint["sessions_paged"] = _cli_catchup.catch_up_sessions(
            root, None, CATCHUP_PER_TICK, spawn=lambda sid: _cli_catchup.cmd_digest_session(root, sid, None))
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "paging the sessions that are over without a page", exc, advisory=False)
    # a stale FAILED model status is re-checked here, so an idle engram's red can clear (or be renewed).
    _stages.enter("model-reverify")
    try:
        from engram import llm as _llm_reverify
        out_maint["model_reverified"] = _llm_reverify.reverify(root)
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "re-verifying a stale model failure", exc, advisory=False)
    _stages.enter("recall-gauge")
    try:
        from engram import doctor as _doctor_recall
        out_maint["recall"] = _doctor_recall.measure_recall(root).get("rate")
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "measuring the recall gauge", exc, advisory=False)
    _stages.enter("trace-maintenance")
    from engram import trace as _trace_maint
    try:
        out_trace_maint = _trace_maint.maintain(root)
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "sweeping expired session traces", exc, advisory=False)
        out_trace_maint = {"swept": 0, "bytes": 0}
    # MEASURE what each op writes, so a call's time limit follows the model as it is now. No model call.
    _stages.enter("op-sizes")
    try:
        from engram import llm as _llm_sizes
        out_maint["op_output_sizes"] = len(_llm_sizes.measure_output_chars(root))
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "measuring each op's output size", exc, advisory=False)
    _stages.enter("staging-sweep")
    from engram import partials as _partials
    # 5 — AND the private home: `lane_state/`, `queue/`, `releases/` live there, and 3,339 abandoned lane-state
    # files sat in it because this swept the store alone. Each home separately, so one failing cannot hide the other.
    from engram import paths as _paths_home
    partials_swept, legacy_swept = 0, []
    _priv, _root = _paths_home.private_home_path().resolve(), Path(root).resolve()
    # A store INSIDE the private home (the Windows default, `~/.engram/store`) is walked once, as part of the home.
    for _home in ([_priv] if _priv == _root or _priv in _root.parents else [_root, _priv]):
        try:
            partials_swept += len(_partials.sweep(_home, legacy=legacy_swept))
        except Exception as exc:              # a maintenance extra may never fail the whole tick
            from engram import logs as _logs
            _logs.swallowed("daemon", f"sweeping abandoned staging files under {_home}", exc, advisory=False)
    partials_swept -= len(legacy_swept)
    _stages.enter("framing-top-up")
    try:
        from engram import frames_gate as _frames_gate
        out_maint["framing_queued"] = len(_frames_gate.top_up(root))
        out_maint["distil_queued"] = len(_frames_gate.top_up_distil(root))
        out_maint["checkpoints_queued"] = len(_frames_gate.checkpoint_due(root))
    except Exception as exc:                  # a maintenance extra may never fail the whole tick
        from engram import logs as _logs
        _logs.swallowed("daemon", "topping up the framing queue", exc, advisory=False)
    _stages.enter("build-index")
    chain = Chain(store.log_path)
    auto_atomized: list[str] = []
    merged: list[str] = []
    pages = store.build_index(deep=True, step=_stages.step)    # the build's own steps, in this cycle's record
    _stages.enter("seal")
    newly_sealed = seal_changed(store, chain)
    _stages.enter("attestations")
    refuted = run_attestation_checks(store, runner=attest_runner)  # self-check tested attestations
    _stages.enter("cross-refs")
    cross_refs = derive_cross_refs(store, config.load(root).cross_ref_min_projects)  # link-graph corroboration

    _stages.enter("disputes")
    from engram import context as _context, miners as _miners
    from engram.advise import ledger as _ledger

    reconciled = _miners.reconcile_deletions(root)
    proposed = _miners.propose_links(root)
    disputed = _context.adjudicate(root, _ledger.offered_edges(store), _ledger.used_pages(store),
                                   config.load(root).context_dispute_threshold)
    # verdicts expire BEFORE new ones are rendered, so the report never shows a judgement
    # the system has already let go of.
    expired = _context.expire_verdicts(root, config.load(root).dispute_verdict_ttl_days)
    _context.render_disputes(root)

    _stages.enter("patterns")
    from engram.patterns import miners as _pminers
    mined = _pminers.mine_all(root)

    _stages.enter("infra-probes")
    from engram import probes as _probes
    infra = _probes.confirm_infra(store)
    _stages.enter("commits")
    commits = confirm_commits(store)
    # phase 6 — the DERIVED layers (wiki hubs · arc skeletons · the session brief). Rebuilt
    # every pass so a summary can never disagree with what it summarises; bounded by MAX_WIKI_PAGES
    # because a synthesis that can write unboundedly is how turned 168 pages into 1,120.
    _stages.enter("synthesis")
    from engram import synthesis as _synth
    derived = _synth.synthesise(store, apply=True)
    _stages.enter("lint")
    defects = Linter(store).run()
    _stages.enter("link-suggestions")
    suggestions = suggest_links(store, backend="lexical")

    drained = 0
    # control sockets are per-store and named by hash, so a deleted or moved store leaves one
    # behind forever in the user's private dir. Identified by sidecar, never by "nobody answers".
    _stages.enter("run-dir-sweep")
    from engram.control import sweep_run_dir
    swept = sweep_run_dir(root)
    # keep the semantic row-vector cache warm. Bounded per tick (69 ms/row) so a cold corpus
    # converges over a few ticks instead of turning one into a minute of unrelated work.
    _stages.enter("embeddings")
    from engram import control as _control, embed as _embed
    _model = _control._warm_model(root)
    embedded = _embed.refresh(store, _model) if _model is not None else 0
    _stages.enter("status")
    status = {
        "pages": pages,
        "digests_drained": drained,
        "stale_sockets_swept": swept,
        "rows_embedded": embedded,
        # the gap, as a number: sessions whose material we can still re-distill, over all
        # sessions ever digested. Anything below 1.0 is history a better distiller can never reach.
        "newly_sealed": newly_sealed,
        "refuted": refuted,
        "cross_refs": cross_refs,
        **infra,
        **derived,
        "auto_atomized": len(auto_atomized),
        "merged": len(merged),
        # 🚨 DEFECTS ONLY — an orphan is advisory, and the rule is the finding's (`linter.Defect
        # advisory`), never a filter this caller has to remember. Counting every finding here made
        # `engram stats` say "lint defects 692" where `engram lint` said 27, on the same corpus.
        "lint_defects": sum(1 for d in defects if not d.advisory),
        "lint_advisories": sum(1 for d in defects if d.advisory),
        "link_suggestions": len(suggestions),
        # the SAME sweep `verify-chain` runs, never a second subset.
        "chain_ok": _chain_mod.all_ok(_chain_mod.verify_all(store)),
        "anchor_ok": _anchor_ok(store),                        # full-rewrite check vs anchored roots
        "perms_ok": store.perms_ok(),
        "mcp_reaped": len(mcp_reap.reap()),
    }
    _stages.enter("corpus-faults")
    _log = logs.get("daemon")
    try:
        from engram import health as _health, quality as _quality
        _corpus_faults = _quality.faults(root)
        for _f in _corpus_faults:
            _log.error("corpus fault: %s (%d) — %s", _f.name, _f.count, _f.detail)
        _health.save_corpus(root, _corpus_faults)       # and to the sessions, not the journal alone
        from engram import site_check as _site_check
        _site_check.run_scheduled(root)                 # only where `site_origin` is declared
    except Exception as _exc:              # noqa: BLE001 — a diagnostic may never kill the tick
        _log.error("could not compute corpus faults: %s: %s", type(_exc).__name__, _exc)
    _stages.enter("finish")
    store.root.mkdir(parents=True, exist_ok=True)
    from engram import lanes as _lanes
    _lanes.record_completion(_lanes.SLOW, int((time.perf_counter() - _slow_started) * 1000),
                             still_running=daily_follows)       # a cycle lasts as long as its process
    try:
        status["reconciled"] = reconciled
        status["links_proposed"] = proposed
        status["disputed"] = disputed
        status["verdicts_expired"] = expired
        # what the five miners COMPILED this pass. A per-type breakdown, not a total: a
        # single number cannot distinguish "the corpus is quiet" from "one miner has been throwing
        # for a week", and `mine_all` reports a broken miner as `-1` precisely so it is visible here.
        status["patterns_mined"] = mined
        from engram import patterns as _patterns
        _ps = _patterns.all_patterns(root)
        status["pattern_steps_skipped"] = sum(_patterns.steps_skipped(p) for p in _ps)
        status["patterns_by_stage"] = {st: sum(1 for p in _ps if _patterns.stage(root, p["id"]) == st)
                                       for st in (_patterns.NEW, _patterns.TESTING, _patterns.FULL)}
        status["lanes"] = _lanes.status(root, config.load(root))
        status["lanes_as_of"] = datetime.now().isoformat(timespec="seconds")
        status["lanes_note"] = ("a tick-time SNAPSHOT on the slow cadence; for CURRENT lane health "
                                "run `engram stats` (exits non-zero on a stalled lane)")
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("daemon", "deriving lane status", exc)
    status["queue_maintenance"] = out_maint
    # and placed ABOVE the write for the reason the paragraph above records — the same
    # field-never-reached-the-file mistake, one key along.
    status["trace_maintenance"] = out_trace_maint
    status["partials_swept"] = partials_swept                  # above the write likewise
    status["legacy_swept"] = len(legacy_swept)                 # 6: the old names, removed once
    if out_trace_maint.get("swept"):
        logs.get("daemon").info(
            "swept %d session trace(s), %.1f MB — traces whose knowledge is captured or whose "
            "session no consumer can reach", out_trace_maint["swept"],
            out_trace_maint.get("bytes", 0) / 1e6)
    if out_maint.get("reclaimed"):
        logs.get("daemon").warning(
            "reclaimed %d abandoned claim(s) — a worker died mid-drain and nothing else would have "
            "handed them back", out_maint["reclaimed"])
    status["stage_ms"] = _stages.close()                       # where this cycle's time went
    status["stage_mem"], status["stage_steps"] = _stages.mem, _stages.steps   # and its memory, by stage and step
    status["peak_mb"], status["peak_at"] = _stages.peak_mb, _stages.peak_at
    from engram import procs as _procs_mem
    status["memory_cap_mb"] = _procs_mem.memory_cap_mb()       # the cap this cycle ran under, as the kernel applies it
    atomic_write(store.root / "daemon_status.json", json.dumps(status, indent=2))
    from engram import telemetry
    telemetry.record(store, "tick", status)   # log the snapshot for the article's real numbers

    return status


def daily_boundary(root: Path, stamp: bool = True) -> dict:
    """The once-a-day cadence: seal a genesis block + Bitcoin-anchor it, and run the embedding-backed link
    pass (too heavy for the hourly tick).
    """
    from engram import lanes as _lanes_day
    stages = _lanes_day.Stages.resumed(_lanes_day.SLOW)
    _enter = stages.enter if stages is not None else (lambda name: None)
    from engram import vault
    from engram.anchor import anchor, last_anchor, upgrade_pending as anchor_upgrade
    from engram.links import suggest_links
    store = Store(root)
    cfg = config.load(root)
    # each component records its own completion, so a retry redoes only what FAILED. Anchoring
    # twice would write a second genesis block for one day, and a re-backup is minutes of work that
    # already succeeded — "retry the day" must not mean "redo the day".
    done = _daily_done(store)
    anchoring_on = cfg.enables("anchor")
    timings: dict[str, float] = {}                # every component names its own cost
    _t = time.perf_counter()
    _enter("daily-anchor")
    a = anchor(store, stamp=stamp and anchoring_on) if "anchor" not in done else last_anchor(store)
    if "anchor" not in done:
        _mark_daily(store, "anchor")
    timings["anchor"] = round(time.perf_counter() - _t, 3); _t = time.perf_counter()
    embeddings_on = cfg.enables("embeddings")
    _enter("daily-links")
    _step = stages.step if stages is not None else None       # the pass says which of its parts it is in
    links = suggest_links(store, backend="embed", step=_step) if embeddings_on else []
    timings["embed_links"] = round(time.perf_counter() - _t, 3); _t = time.perf_counter()
    _enter("daily-anchor-upgrade")
    upgrade = anchor_upgrade(store) if ("upgrade" not in done and anchoring_on) \
        else {"skipped": "profile" if not anchoring_on else "done today"}
    if "upgrade" not in done:
        _mark_daily(store, "upgrade")
    timings["upgrade"] = round(time.perf_counter() - _t, 3); _t = time.perf_counter()
    _enter("daily-backup")
    backup_path = vault.backup(store.root) if ("backup" not in done and cfg.backup_enabled) else None
    if "backup" not in done:
        _mark_daily(store, "backup")
    timings["backup"] = round(time.perf_counter() - _t, 3); _t = time.perf_counter()
    _enter("daily-paraphrases")
    paraphrases = None
    if "paraphrases" not in done:
        try:
            from engram import doctor as _doctor_para
            paraphrases = _doctor_para.measure_paraphrases(root)
            _mark_daily(store, "paraphrases")
        except Exception as exc:              # a maintenance extra may never fail the daily run
            logs.swallowed("daemon", "measuring the paraphrase recall set", exc, advisory=False)
    timings["paraphrases"] = round(time.perf_counter() - _t, 3)
    if stages is not None:
        stages.close()                                # the once-a-day work is over: the record says no stage
    status = {"anchored_root": a["root"][:16], "ots": bool(a["ots"]),
              "chains": a["chains"], "backup": str(backup_path) if backup_path else (
                  "off by config (backup_enabled)" if not cfg.backup_enabled else "(already done today)"),
              # SKIPPED and FOUND-NOTHING are different facts, and `daily_status.json` is what a human
              # reads to judge the daemon healthy. Reporting 0 for both is the false-green shape.
              "embeddings": "enabled" if embeddings_on else f"disabled (profile={cfg.profile})",
              "paraphrases": (paraphrases or {}).get("rate") if paraphrases else ("done today" if "paraphrases" in done else "not configured"),
              "embed_suggestions": len(links) if embeddings_on else None,
              "timings": timings,
              # where the parts' own time went, and the memory held there (`lanes.Stages.step`) — the link pass's
              "steps": {k: v for k, v in (stages.steps if stages is not None else {}).items() if k.startswith("daily-")},
              "ots_upgrade": upgrade,
              "anchoring": ("disabled (stamp=False)" if not stamp else
                            "enabled" if anchoring_on else f"disabled (profile={cfg.profile})")}
    atomic_write(store.root / "daily_status.json", json.dumps(status, indent=2))
    return status


def _daily_marker(store: Store) -> Path:
    return store.root / "last_daily.json"


def _daily_done(store: Store) -> set[str]:
    """Which components already completed TODAY. A new day starts empty."""
    from datetime import datetime as _dt
    marker = _daily_marker(store)
    if not marker.exists():
        return set()
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError):
        return set()
    if data.get("date") != _dt.now().date().isoformat():
        return set()
    return set(data.get("done", []))


def _mark_daily(store: Store, component: str) -> None:
    """Record that ONE component finished today — written only after it actually returned."""
    from datetime import datetime as _dt
    today = _dt.now().date().isoformat()
    done = _daily_done(store) | {component}
    atomic_write(_daily_marker(store), json.dumps({"date": today, "done": sorted(done)}, indent=2))


#: Every component the daily boundary owes. The day is done when all of them are.
DAILY_COMPONENTS = ("anchor", "upgrade", "backup", "paraphrases")    # the realistic recall figure, daily


def _maybe_daily(root: Path) -> None:
    """Run the daily boundary until it actually SUCCEEDS."""
    store = Store(root)
    if _daily_done(store) >= set(DAILY_COMPONENTS):
        return                                        # genuinely finished today — do not repeat it
    try:
        daily_boundary(root)
        # The day is complete only once the boundary RETURNED. `daily_boundary` marks each component
        # as it lands (so a partial failure retries only the rest); this marks the whole day, which is
        # what makes a successful day stop repeating on every hourly tick.
        for component in DAILY_COMPONENTS:
            _mark_daily(store, component)
    except Exception as exc:
        # No marker advance here, on purpose: the next tick retries, and `_daily_done` means it
        # retries only the components that have not yet landed.
        logs.swallowed("daemon", "running the daily boundary (will retry next tick)", exc,
                       advisory=False)


def effective_interval(root: Path, interval: float | None) -> float:
    """The cadence that applies RIGHT NOW: an explicit `--interval` PINS it, otherwise config decides."""
    return float(interval) if interval is not None else config.load(root).daemon_interval


KEEPALIVE_INTERVAL_S = 20.0


def _keepalive_loop(root: Path) -> None:
    """Hold the embedding model warm while someone is working, and publish what it costs."""
    import time as _t

    from engram import control as _c
    from engram import warmth as _w
    while True:
        try:
            _t.sleep(KEEPALIVE_INTERVAL_S)
            if not _w.recently_active(root):
                continue                       # idle box: warm nothing, spend nothing
            model = _c._warm_model(root)
            if model is None:
                continue                       # no model on this store — nothing to keep warm
            t0 = _t.time()
            from engram import links as _links_mod
            _links_mod.embed_locked(model, "ping")                # deliberately tiny: this measures WARMTH, not work
            _w.record(root, _t.time() - t0)
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("daemon", "keepalive loop", exc, advisory=True)
            continue                           # soft, always


REEXEC_ENV = "ENGRAM_DAEMON_REEXEC_FOR"


class _ReleaseMoved(Exception):
    """`current` moved: unwind the loop through its `finally`, then re-execute (`run`)."""


def _release_moved() -> bool:
    try:
        from engram import release as _release
        return _release.stale()
    except Exception as exc:                       # noqa: BLE001 — a check may never stop the cadence
        logs.swallowed("daemon", "checking whether the release moved", exc, advisory=False)
        return False


#: How long a re-exec waits for the lane threads to RETURN — not for their cycles: a running cycle is detached.
DRAIN_WAIT_S = 30.0


def _drain_lanes(threads) -> None:
    """Wait for the lane threads to return. 🚨: this waited out one cycle's ceiling, so every release paused
    EVERY lane for up to 16 min while a slow cycle finished. A thread now DETACHES its running cycle
    when `stop` is set (`lanes.run_cycle_fresh`) and returns within one poll; the cycle keeps running,
    and its recorded pid keeps the next daemon from overlapping it (`lanes.is_due`).
    """
    deadline = time.monotonic() + DRAIN_WAIT_S
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    alive = [t.name for t in threads if t.is_alive()]
    if alive:
        logs.get("daemon").error("re-executing with lane threads still in a cycle: %s", ", ".join(alive))


def _reexec(root: Path, interval: float | None) -> None:
    """Become `engram daemon` again through `releases/current` — the same pid, the new release. Returns
    only when the re-exec would not help (a `PYTHONPATH` that does not follow `current`); the caller
    then exits and the unit restarts.
    """
    import engram
    from engram import release as _release
    cur = _release.current()
    target = os.path.realpath(cur) if cur else ""
    if os.environ.get(REEXEC_ENV) == target:
        logs.get("daemon").error(
            "still on an old release after re-executing for %s — PYTHONPATH does not follow `current`; exiting", target)
        return
    os.environ[REEXEC_ENV] = target
    logs.get("daemon").warning("the release moved to %s — re-executing on it", os.path.basename(target))
    drop = getattr(engram, "_drop_lease", None)
    if drop is not None:
        drop()                                     # `execv` skips `atexit`: a lease left for a live pid blocks pruning
    argv = [sys.executable, "-m", "engram.cli", "--store", str(root), "daemon"]
    if interval is not None:
        argv += ["--interval", repr(interval)]
    os.execv(sys.executable, argv)


def run(root: Path, interval: float | None = None, max_ticks: int | None = None) -> int:
    """Loop tick on a cadence. `max_ticks` bounds it (for tests); None = forever (watchdog/systemd)."""
    import select

    from engram.sync.auto import State as _SyncState
    sync_state = _SyncState()      # one per daemon lifetime, in memory (see auto.State)

    from engram import control

    store = Store(root)
    store.root.mkdir(parents=True, exist_ok=True)
    from engram.chain import _try_lock
    _own = (store.root / "daemon.lock").open("a+", encoding="utf-8")
    if not _try_lock(_own):
        _own.close()
        raise AlreadyHeld(store.root)
    from engram import procs as _procs
    _started = _procs.started_at(os.getpid())
    (store.root / "daemon.pid").write_text(
        str(os.getpid()) if _started is None else f"{os.getpid()} {_started}", encoding="utf-8")
    # The service BEFORE this one: did it stop, or did it end without stopping? Its cycles' marks are read by that.
    from engram import lanes as _lanes_svc
    _ended = _lanes_svc.record_service_start(os.getpid(), _started)
    if _ended is not None:
        logs.get("daemon").error("the service before this one ended without stopping; in flight: %s",
                                 ", ".join(f"{k}{v}" for k, v in _ended["in_flight"].items()) or "no cycle")
    # the control socket. `None` if it cannot be bound — the API is an accelerator, and a daemon
    # that cannot open it must still run its cadence.
    server = control.listen(root) if max_ticks is None else None
    pending: set[str] = set()
    # Hoisted out of the `if` below: a conditional import makes the name function-LOCAL, so the lane
    # threads — which start whether or not the socket did — raised `UnboundLocalError` on it.
    import threading

    if server is not None:
        import signal
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, lambda *_: sys.exit(0))
            except (ValueError, OSError):
                pass                               # not the main thread, or the platform disallows it
        threading.Thread(target=control.serve_forever, args=(server, root, pending.add),
                         daemon=True, name="engram-control").start()
        from engram import advisor_server as _adv
        _adv.spawn(root)
        threading.Thread(target=_keepalive_loop, args=(root,),
                         daemon=True, name="engram-keepalive").start()

    # 🧵 ONE THREAD PER LANE. Before this, `_run_due_lanes` was called only from inside
    # `_wait_cadence` — the gap BETWEEN slow ticks — so a ~100 s `tick` blocked every other lane and
    # a 60 s lane provably missed cycles. Each lane now owns its own clock.
    from engram import lanes as _lanes
    lane_stop = threading.Event()
    lane_threads: dict[str, threading.Thread] = {}

    def _spawn(lane: str) -> None:
        t = threading.Thread(target=_lane_loop, args=(root, lane, lane_stop),
                             daemon=True, name=f"engram-lane-{lane}")
        lane_threads[lane] = t
        t.start()

    if max_ticks is None:
        for _lane in _lanes.LANES:
            _spawn(_lane)
    n = 0
    moved = stopping = False
    try:
        while max_ticks is None or n < max_ticks:
            if max_ticks is None and _release_moved():
                raise _ReleaseMoved()
            if max_ticks is not None:
                try:
                    tick(root)
                except Exception as exc:  # a transient error must not kill the daemon
                    logs.swallowed("daemon", "running a tick", exc, advisory=False)
            n += 1
            if max_ticks is None:
                for _lane, _t in list(lane_threads.items()):
                    if not _t.is_alive():
                        from engram import logs as _logs
                        _logs.get("daemon").critical(
                            "lane %s: THREAD EXITED — restarting. Work has not been running since it "
                            "died; check `engram stats` for the lane's last completion.", _lane)
                        _spawn(_lane)
                # Re-resolved EVERY cycle, so a `config-set daemon_interval` lands without a restart.
                effective = effective_interval(root, interval)
                _wait_cadence(root, effective, store, pending, pinned=interval is not None,
                              sync_state=sync_state)
    except _ReleaseMoved:
        moved = True
    except _Shutdown:
        stopping = True               # asked to exit (`engram update`): drain like a release move, then do NOT re-exec
    finally:
        # An ORDERLY end — a stop signal (`sys.exit(0)` above), an asked-for exit, the run finished — leaves its mark,
        # with the cycles alive at this moment. A crash leaves none, and the next daemon says so. A release move is
        # the same service going on in the same process: no stop.
        _ending = sys.exc_info()[0]
        if not moved and (_ending is None or issubclass(_ending, (SystemExit, KeyboardInterrupt, _Shutdown))):
            _lanes_svc.record_service_stop(os.getpid(), _started)
        lane_stop.set()               # ask the lane threads to finish their current wait and exit
        if moved or stopping:
            _drain_lanes(list(lane_threads.values()))
        if server is not None:
            server.close()
            control.socket_path(root).unlink(missing_ok=True)
    if moved:
        _own.close()                  # the single-instance lock: the new image takes it again
        _reexec(root, interval)
    return n


def _maybe_fetch_notices(root: Path) -> None:
    """pull the notice feed on its own cadence. The daemon owns this, not a hook."""
    try:
        from engram import config as _config
        from engram.sync import notice_feed
        notice_feed.poll_if_due(root, _config.load(root))
    except Exception as exc:                      # noqa: BLE001 — a notice may not end the daemon
        from engram import logs as _logs
        _logs.swallowed("notices", "polling the notice feed", exc)


def _maybe_sync(root: Path, store: Store, state) -> None:
    """push if the store moved. Rides the wait loop the daemon already runs."""
    from engram.sync import auto
    r = auto.sync_if_changed(root, state)
    if r and r.get("error"):
        logs.get("daemon").error("sync failed: %s", r["error"])


#: How often a lane thread re-checks its own due-ness. Small against every lane period (60 s / 300 s),
#: so a lane starts within a second of becoming due, and cheap: `derive_state` is a stat and a compare.
LANE_POLL_S = 1.0

#: After a cycle RAISES, wait this long before retrying. A lane that fails instantly and retries
#: instantly is a hot loop that fills the journal and starves the box — the opposite of loud.
LANE_ERROR_BACKOFF_S = 30.0


def _lane_loop(root: Path, lane: str, stop) -> None:
    """ONE lane, on ITS OWN CLOCK, in its own thread — /."""
    from engram import config as _config, lanes as _lanes, logs as _logs
    log = _logs.get("daemon")
    while not stop.is_set():
        try:
            cfg = _config.load(root)
            # SCHEDULING, not health ( follow-on). `derive_state` answers "should a human
            # look?" and one of its verdicts is `wedged` — cycles landing on time over a queue
            # that will not move. Using it here made a wedged lane spawn a process every poll.
            if _lanes.reap_overdue(lane):                       # a cycle detached by a re-exec, past its backstop
                log.error("lane %s: %s", lane, _lanes._read_lane(lane).get("last_error"))
            if not _lanes.is_due(lane, cfg):
                stop.wait(LANE_POLL_S)
                continue
            outcome = _lanes.run_cycle_fresh(lane, root, stop=stop)   # a re-exec DETACHES it, never waits
            if outcome.get("error"):
                # LOUDLY. A child crash must not read as a completed cycle.
                log.error("lane %s: %s", lane, outcome["error"])
                _lanes.record_completion(lane, 0, error=outcome["error"])
        except BaseException as exc:                            # noqa: BLE001 — a lane may not die quietly
            log.error("lane %s: cycle FAILED — %s: %s", lane, type(exc).__name__, exc, exc_info=True)
            try:
                _lanes.record_completion(lane, 0, error=repr(exc))
            except Exception as stamp_exc:                      # noqa: BLE001
                log.error("lane %s: could not even record the failure — %s", lane, stamp_exc)
            stop.wait(LANE_ERROR_BACKOFF_S)
            continue
        stop.wait(LANE_POLL_S)


def _run_due_lanes(root: Path) -> None:
    """Run the FAST and WORK lanes if their own periods have elapsed —"""
    try:
        from engram import config as _config, lanes as _lanes
        cfg = _config.load(root)
        st = _lanes.load_state()
        for lane, run in ((_lanes.FAST, _lanes.fast_cycle), (_lanes.WORK, _lanes.work_cycle)):
            blk = _lanes.derive_state(lane, cfg, st)
            if blk["state"] in _lanes.HEALTHY_STATES:
                continue                      # inside its period, or a cycle is already running — nothing due
            if lane == _lanes.FAST:
                run(root)
            else:
                run(root, cfg, llm_fn=_work_llm(root), propose=_work_propose(root))
            st = _lanes.load_state()          # re-read: the cycle just stamped itself
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("daemon", "running due lanes", exc)


class _Shutdown(Exception):
    """`engram update` asked the daemon to exit (the `shutdown` op): it drains its lanes and exits, so a
    cycle in flight is never killed by an upgrade and never counted as an error.
    """


def _wait_cadence(root: Path, interval: float, store: Store, pending: set,
                  pinned: bool = False, sync_state=None) -> None:
    """Wait out the cadence, running any slow op the control thread scheduled."""
    if sync_state is None:
        from engram.sync.auto import State as _S
        sync_state = _S()
    deadline = time.monotonic() + interval
    while time.monotonic() < deadline:
        if _release_moved():
            return                                  # the loop re-executes on the new release at its top
        if pending:
            op = pending.pop()
            if op == "shutdown":
                # OUTSIDE the try below: its `except Exception` keeps one failed op from killing the daemon, and it
                # caught this too — the first version logged the shutdown as a failed op and kept running.
                raise _Shutdown()
            try:
                if op == "config-reload":
                    if not pinned:
                        interval = effective_interval(root, None)
                    deadline = time.monotonic() + interval
                    continue
                if op == "tick":
                    tick(root)
                    return                          # a requested sweep restarts the cadence
                if op == "reindex":
                    store.build_index(deep=True)   # an explicit reindex rebuilds EVERYTHING
            except Exception as exc:
                logs.swallowed("daemon", f"running scheduled {op}", exc, advisory=False)
            continue
        _maybe_sync(root, store, sync_state)
        _maybe_fetch_notices(root)
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _work_llm(root: Path):
    """The model the work lane judges with — or `None` when none is configured."""
    from engram import llm as _llm
    if not _llm.provider_status(root).get("key"):
        return None

    def _fn(prompt: str, op: str) -> str:
        return _llm.complete(prompt, store_root=root, op=op)
    return _fn


def _work_propose(root: Path):
    """The failed-ask repairer's proposal function — semantic candidates, then the model picks."""
    fn = _work_llm(root)
    if fn is None:
        return None

    def _propose(ask: str, before: str, after: str, candidates=()) -> str:
        from engram import control as _control, router as _router
        from engram.store import Store
        store = Store(root)
        index_text = "\n".join(store.index_path_for(ns).read_text(encoding="utf-8")
                               for ns in store.searched_namespaces()
                               if store.index_path_for(ns).exists())
        rows = dict(_router._index_rows(index_text))
        query = f"{ask} {after[:400]}".strip()
        short = [c for c in (candidates or []) if c in rows]
        got = ((_control.call(root, "embed", {"query": query, "k": PICK_SHORTLIST}) or {})
               .get("result") or {})
        if got.get("backend") == "embed" and got.get("candidates"):
            short += [n for n, _s in got["candidates"] if n in rows]
        else:
            from engram import logs as _logs
            _logs.get("daemon").info("pick: semantic rung unavailable (%s) — lexical shortlist",
                                     got.get("backend") or "daemon unreachable")
            short += _router.select(index_text, query, k=PICK_SHORTLIST, authority={})
        short = list(dict.fromkeys(short))[:PICK_SHORTLIST]
        if not short:
            return ""                    # nothing to pick from: no call, never a paid guess
        listing = "\n".join(f"{n} — {rows[n][:200]}" for n in short)
        reply = fn(f"Which ONE page answers this question? Reply with the page name only, or NONE.\n\n"
                   f"Question: {ask}\nWhat happened next: {after[:400]}\n\n"
                   f"Pages:\n{listing}", "pick")
        name = (reply or "").strip().splitlines()[0].strip() if reply else ""
        return "" if name.upper().startswith("NONE") else name
    return _propose


#: How many pages the failed-ask repairer may offer the model — a SHORTLIST.
PICK_SHORTLIST = 12
