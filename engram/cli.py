"""The `engram` CLI — the product entrypoints a wiring test drives."""
from __future__ import annotations

import argparse
import dataclasses
import re
import time
from pathlib import Path

import hashlib
import json
import os
import sys
import textwrap

from engram import identity
from engram import notices
from engram import config, counterfactual, router, schema, session, work
from engram.advise import adapters as advise_adapters
from engram import hooks_contract as _hooks_contract
from engram import work as _work_mod
from engram import lessons as _lessons_mod
from engram.advise import replay as _replay_mod
from engram.preflight import MissingPrereq
from engram import cites
from engram.chain import Chain, content_hash
from engram.linter import Linter
from engram import projects as _projects
from engram import paths as _paths
from engram.store import Store, page_hash, ATTEST_METHODS
from engram.paths import atomic_write
from engram import pending as _pending

#: the ACT-R content sidechains. `session` is the time-sense chain, handled separately.
CHAINS = {"proc", "epi", "idea", "mile"}

#: The byte-authority methods: their claim rests on a pointer that must RESOLVE, not on the
#: asserter's say-so. `maker-confirmed`/`cross-ref`/`inferred-self`
#: carry no such pointer — a human vouch or a reasoned default needs no source line.
_EVIDENCED_METHODS = {"traced", "tested"}


_HOOK_STDIN_TIMEOUT_S = 2.0

HARVEST_WINDOW_BYTES = 262_144
#: A failed result whose call fell outside the window. `capture` pairs its budget with a counted
#: degrade for the same reason: a heuristic whose misses are counted HAS a reversal
#: condition; one whose misses are invisible does not.
HARVEST_MISS_EVENT = "harvest-window-miss"
#: What a tool record says when the end-of-turn pass rebuilt a call that did NOT fail and that its own hook never
#: recorded. Its `output` then has the transcript's shape, not the hook's.
RECOVERED_AT_END_OF_TURN = "end-of-turn"
#: One row per HALF of `engram pre-compact`, with how long it took: `phase` is `checkpoint` or `frame`, `run`
#: joins the two. The first is written before the second half starts, so a run the terminal cuts there is one row.
PRE_COMPACT_EVENT = "pre-compact"
CAPTURE_BUDGET_S = 25.0

#: Emitted when `capture` abandoned a turn. In normal operation these mean its budget is too tight,
#: and that is read from their COUNT (`telemetry.summary()["capture_degraded"]`), so recording without
#: aggregating would leave the condition unmeasurable — the same pairing `arc.DEGRADED_EVENT` has.
CAPTURE_DEGRADED_EVENT = "capture-degraded"

CAPTURE_SEEDED_EVENT = "capture-seeded"
#: turns a capture CONSUMED without appending: said before the conversation opened, so another session's
#: (a resume after a close inherited 78 of them). Counted, because a turn not appended is a turn some page lacks.
CAPTURE_FOREIGN_EVENT = "capture-foreign"


def _project_of_hook(root: Path, hook: dict) -> str:
    """The project a HOOK is firing in — its reported cwd, else this process's directory."""
    cwd = hook.get("cwd")
    return _projects.resolve(root, cwd) if cwd else _projects.resolve_here(root)


def _payload_dict(payload: str | None) -> dict:
    """A raw hook payload as the dict `_hook_stdin` would have returned — `{}` when it is absent or not
    JSON.
    """
    try:
        obj = json.loads(payload or "{}")
    except (json.JSONDecodeError, ValueError):     # silent-ok: an unreadable payload names no session; the door counts it
        return {}
    return obj if isinstance(obj, dict) else {}


def _hook_session(root: Path, hook: dict, host: str | None = None, *, terminal: str | None = None) -> str:
    """THE DOOR, from a hook — every hook entrypoint's FIRST act, before any session-keyed write."""
    from engram.advise import adapters as _adapters
    ad = _adapters.get(terminal)
    host = host or ad.host_session_id(hook)
    return session.ensure(root, host, cwd=hook.get("cwd"), adapter=ad, source=str(hook.get("source") or ""))


def _hook_stdin() -> dict:
    """Claude Code passes hook input as JSON on stdin; returns {} if none/unparseable/absent."""
    if sys.stdin.isatty():
        return {}
    try:
        fd = sys.stdin.fileno()
    except (OSError, ValueError):          # a closed stdin, or one that is no file: nothing to read
        return {}
    import threading
    pieces: list[bytes] = []
    arrived, ended = threading.Event(), threading.Event()

    def _read() -> None:
        try:
            while True:
                piece = os.read(fd, 1 << 16)
                arrived.set()
                if not piece:
                    break
                pieces.append(piece)
        except OSError:                    # silent-ok: a stdin that cannot be read holds no payload — the answer is {}
            pass
        finally:
            arrived.set()
            ended.set()

    threading.Thread(target=_read, name="engram-hook-stdin", daemon=True).start()
    if not arrived.wait(_HOOK_STDIN_TIMEOUT_S):
        print(f"engram: no hook payload on stdin after {_HOOK_STDIN_TIMEOUT_S}s — continuing without "
              f"it. If this was a hook, it is broken; if you ran this by hand, pass the "
              f"arguments explicitly.", file=sys.stderr)
        return {}
    ended.wait()                           # what remains unbounded: a payload that has started is read to its end
    try:
        payload = json.loads(b"".join(pieces).decode("utf-8", errors="replace") or "{}")
    except (json.JSONDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def cmd_reindex(root: Path) -> int:
    store = Store(root)
    # `engram reindex` is an EXPLICIT, human-invoked rebuild — it builds everything, transcripts
    # included: those are deferred only on the automatic write path.
    # and it makes EVERY derived view current — first what saves still owe (links, context, their rows).
    from engram import pending as _pending
    _pending.drain(root)
    n = store.build_index(deep=True)
    print(f"indexed {n} pages -> {store.root}/index-<namespace>.md "
          f"(searched: {', '.join(store.searched_namespaces())})")
    return 0


def _ask_project_strategy() -> str:
    """Ask once, or take the safe default when nobody is there to answer."""
    from engram import projects as _projects
    if not sys.stdin.isatty():
        return _projects.REPO
    print("\nHow should engram tell your projects apart?")
    print("  1) repo      — one project per git repository (fixes worktrees)   [default]")
    print("  2) folder    — one project per directory (choose this if you are not using git)")
    print("  3) declared  — you list which repos/paths form each project, in config.toml")
    # The prompt on its OWN line, flushed before the wait: through a pipe (the installer shows init via Out-Host) an
    # unfinished line is held back, and the answer appeared above its own prompt.
    print("choice [1] — press Enter for 1:", flush=True)
    try:
        answer = input().strip()
    except (EOFError, KeyboardInterrupt):
        return _projects.REPO
    return {"2": _projects.FOLDER, "3": _projects.DECLARED}.get(answer, _projects.REPO)


def cmd_init(root: Path, profile: str | None = None, projects: str | None = None) -> int:
    """One-command setup that SELF-TESTS. Idempotent: create + harden the store, write a default config,
    then verify the install is healthy (index builds, chain verifies, store is owner-only). A broken
    install must FAIL LOUDLY, not look fine. Prints the remaining setup (hooks, persistence).
    """
    import re
    from engram import storefmt as _storefmt
    store = Store(root)
    existed = store.pages_dir.exists()
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    if not (Path(root) / _storefmt.FORMAT_FILE).exists():
        # a NEW store is this engram's format; one that predates the FORMAT file is stamped what its CONTENT
        # shows, through `storefmt.read` — never current by default, which would skip the migrations
        # it owes.
        _storefmt.write(root, _storefmt.read(root) if existed else _storefmt.STORE_FORMAT)
    cfg = root / "config.toml"
    from engram import config as _config_mod
    _header = (f"# engram config — {_config_mod.SEE}. Only known keys apply; an unknown key warns.\n"
               "# A setting left out follows engram's default, and moves when that default does.\n")
    try:
        import tomllib as _toml_profile
        _was = _toml_profile.loads(cfg.read_text(encoding="utf-8")).get("profile") if cfg.exists() else None
        _profile = profile or "minimal"
        if profile is None and _was in ("minimal", "full"):
            _profile = _was
        _config_mod.edit_key(cfg, "profile", _profile, header=_header)

        chosen = projects
        if chosen is None:
            import tomllib as _tomllib
            _prior = _tomllib.loads(cfg.read_text(encoding="utf-8")).get("project_strategy")
            chosen = _prior if isinstance(_prior, str) and _prior else _ask_project_strategy()
        _config_mod.edit_key(cfg, "project_strategy", chosen)
        # each OWNED section, commented, once, AFTER every flat key — a table must
        # come last, and a flat key appended after one would silently belong to it.
        for _section in _config_mod.OWNED_SECTIONS:
            _config_mod.append_section(cfg, _section, _config_mod.owned_block(_section))
    except _config_mod.ConfigEditRefused as exc:
        print(f"engram init: {exc}", file=sys.stderr)
        return 1
    store.harden()                                          # owner-only from the start

    from engram import config as _config, persist as _persist
    if _persist.is_disposable(root):
        print(f"note: {root} looks disposable, so it was NOT recorded as this machine's store "
              f"location ({_config.machine_config_path()} is unchanged).")
    else:
        print(f"store location recorded in {_config.set_configured_store(root)}")

    checks: list[tuple[str, bool]] = []

    # mint this machine's identity. It names this device's chain, so it is part of a
    # healthy install, not an optional extra — and minting it here means the id exists BEFORE the
    # first append rather than being created mid-write by whichever path happens to get there first.
    try:
        from engram import device as _device
        _ident = _device.device_id()
        checks.append((f"machine identity ({_ident[:8]}…)", len(_ident) == _device.ID_BYTES * 2))
    except Exception as exc:                                # a broken identity must not look fine
        checks.append((f"machine identity — {exc!r}", False))

    try:
        store.build_index()
        checks.append(("index builds", all(store.index_path_for(ns).exists()
                                           for ns in store.searched_namespaces())))
    except Exception as exc:                                # a broken/unwritable store must not look fine
        checks.append((f"index builds — {exc!r}", False))
    if config.load(root).enables("embeddings"):
        try:
            from engram import embed as _embed, links as _links
            _model = _links._embed_model()
            if _model is None:
                from engram import extras as _extras
                print("  note: embeddings are enabled but the local encoder is not installed — recall stays "
                      f"lexical. Add it: `{_extras.hint('embeddings')}`")
            else:
                print(f"  ✅ semantic cache warmed: {_embed.refresh(store, _model, budget=100000)} pages")
        except Exception as exc:
            print(f"  note: could not warm the semantic cache ({exc!r}) — recall stays lexical")

    checks.append(("chain verifies", Chain(store.log_path).verify()))
    checks.append(("store is owner-only (0700/0600)", store.perms_ok()))
    ok = all(passed for _, passed in checks)

    print(f"engram init → {root}")
    for name, passed in checks:
        print(f"  {'✅' if passed else '❌'} {name}")

    # install persistence BY DEFAULT so the daemon stays alive with nobody remembering to —
    # systemd user unit where available, else an idempotent crontab watchdog, both with THIS
    # interpreter baked in. `ENGRAM_PERSIST=off` opts out (CI / externally-managed daemon).
    if os.environ.get("ENGRAM_PERSIST", "auto") != "off":
        from engram import persist
        try:
            result = persist.install(root)
            print(f"  ✅ persistence: {result['method']} → {result['target']}")
            for note in result.get("notes", ()):              # a replaced watchdog line is explained
                print(note)
            if persist.daemon_alive(root):
                print("  ✅ daemon is running")
            else:
                # with cron the worker would start at the next five-minute mark; after a reinstall, which
                # stops it, that is up to five minutes with no worker. Init runs what the cron line runs, now.
                pid = None
                if result["method"] == persist.CRON_METHOD and not persist.is_disposable(root):
                    try:
                        pid = persist.watchdog(root)
                    except Exception as start_exc:          # cron tries again within 5 minutes; the cause is said
                        print(f"  ⚠ could not start the background worker now ({start_exc!r}); cron tries again")
                if pid is not None:
                    print(f"  · {persist.STARTED_NOW} (pid {pid}); cron keeps it running")
                else:
                    # Said per method: this line claimed "systemd now · cron within 5 min" on Windows, where neither runs.
                    when = {"systemd user unit": "now"}.get(result["method"], "within 5 minutes")
                    print(f"  · the background worker starts {when} ({result['method']})")
        except persist.NoStarter as exc:                    # a known state of a machine, said in words
            try:
                pid = persist.start_unscheduled(root)       # nothing else will, so init does
            except Exception as start_exc:                  # never let it fail init; the cause is said
                pid = None
                print(f"  ⚠ could not start the background worker ({start_exc!r}); run `engram daemon` to see why")
            if pid is not None:
                print(f"  · {persist.STARTED_NOW} (pid {pid})")
            elif persist.is_disposable(root):
                print("  · no background worker is started for a store in a temporary folder")
            print(f"  ⚠ {exc}.\n      {persist.NO_STARTER_REMEDY[0].upper()}{persist.NO_STARTER_REMEDY[1:]}.")
        except Exception as exc:                            # never let a persistence hiccup fail init
            print(f"  ⚠ persistence: not installed ({exc!r}) — see docs; run `engram daemon` manually")
    else:
        print("  · persistence: skipped (ENGRAM_PERSIST=off)")

    if not os.environ.get("ENGRAM_INSTALLER"):
        print("\nnext steps:")
        print("  · Claude Code: the installer adds the session hooks and the MCP server — or by hand:")
        print("      claude plugin marketplace add ad-astra26/engram-public && claude plugin install engram@engram -s user")
        print("      claude mcp add engram -s user -- engram mcp")
        print("  · then ask:  engram ask \"<your question>\"   ·   check health:  engram doctor")
        print(f"  · getting started: {GETTING_STARTED_URL}")
    print(f"\n{'✅ engram is ready.' if ok else '❌ self-test FAILED — fix the above before using engram.'}")
    return 0 if ok else 1


def _grep_counterfactual(store: Store, query: str) -> counterfactual.Counterfactual:
    """The HONEST grep baseline over the pages a blind grep would sift."""
    surfaceable = {n for ns in store.searched_namespaces()
                   for n, _row in router._index_rows(store.index_path_for(ns).read_text(
                       encoding="utf-8") if store.index_path_for(ns).exists() else "")}
    paths = (p for p in (store.pages_dir / f"{n}.md" for n in sorted(surfaceable)) if p.exists())
    return counterfactual.measure(paths, counterfactual.terms(query))


#: A recorded gap keeps a bounded PREFIX of the query — enough to name the topic, never enough for a
#: pasted document to land in the store. `query_len` still carries the true length, so truncation is
#: visible rather than silent.
GAP_QUERY_MAX = 200


def _record_gap(store: Store, query: str) -> None:
    """Name a recall MISS."""
    from engram import secrets, telemetry

    metrics: dict = {"query_len": len(query)}
    findings = secrets.scan(query)
    if findings:
        metrics["redacted"] = sorted({f.kind for f in findings})   # a CATEGORY, never the secret
    else:
        metrics["query"] = query[:GAP_QUERY_MAX]
    telemetry.record(store, "recall-gap", metrics)


class NoSuchProject(ValueError):
    """`ask --project <name>` named a project this store does not have."""


def asked_project(root: Path, asked: "str | None") -> str:
    """What `ask --project` narrows to: `""` for nothing (not given, or `all`), `box`, or one project's
    name.
    """
    asked = (asked or "").strip()
    if not asked or asked == router.PROJECT_ALL:
        return ""
    if asked == router.PROJECT_BOX:
        return asked
    from engram import projects as _projects
    if asked == router.PROJECT_HERE:
        here = _projects.resolve_here(root)
        if not here or here == _projects.UNASSIGNED:      # a scratch folder is no project, and "unassigned" is not one
            raise NoSuchProject("this folder is no project engram knows: name one, or leave the filter out")
        return here
    names = _projects.load_registry(root).get("names") or {}
    filed = {p for page in Store(root).index_entries() for p in page.projects}
    name = _projects.canonical(root, asked)
    if name in names or name in filed:
        return name
    by_repo = sorted(n for n, entry in names.items()
                     if str((entry or {}).get("identity", "")).rstrip("/").endswith("/" + asked.strip("/")))
    if len(by_repo) == 1:
        return _projects.canonical(root, by_repo[0])
    known = ", ".join(sorted(filed | set(names))) or "none yet"
    raise NoSuchProject(f"no project named {asked!r}. There are: {known}. Also: here, box, all")


def answer(root: Path, query: str, k: int | None = None,
           from_advisor: bool = False, frames: bool = False,
           threads: bool = False, kinds=None, *, text: bool = False, project: str = "") -> "router.AskResult":
    """The SHARED ask product path: index-first retrieval + seal one `cite` per surfaced page — the
    tamper-evident substrate the `used` axis derives from. The count can never exceed what the log
    witnessed, though the axis measures DISTINCT QUESTIONS, deduplicated by `(page, query)` at read
    time, not calls; only a targeted recall counts as fired usefully. BOTH `engram ask` (CLI) and the
    `engram_ask` MCP tool go through here, so a query seals a cite however it arrives — one product
    path, not two.
    """
    store = Store(root)
    kk = config.load(root).ask_default_k if k is None else k
    # a page's exact NAME is an ADDRESS: the page is opened and nothing is searched. Words are searched.
    result = router.open_address(store, query)
    if result is None:
        result = router.ask(root, query, kk, kinds=kinds, text=text, project=project)
        _scoped = bool(kinds) or bool(project)       # a scope nothing matches returns nothing; a reader the caller named may add
        for want, reader in ((threads, router.ask_threads), (frames, router.ask_frames)):
            if want or (not result.citations and not _scoped):
                tier3 = reader(root, query, kk)
                if tier3.citations:
                    result = dataclasses.replace(           # everything else the answer carries stays with it
                        result,
                        citations=result.citations + [n for n in tier3.citations
                                                      if n not in result.citations],
                        bytes_read=result.bytes_read + tier3.bytes_read)
    chain = Chain(store.log_path)
    for name in result.citations:
        # the slot carries the session, so `pulled` can be DERIVED from sealed offers
        # + cites instead of self-reported by the agent. Slot 0 is unchanged — `used` keys on it.
        chain.append("cite", name, cites.slot(content_hash(query), session.current(root)))
        from engram.keys import remember_context
        remember_context(store, name, query)
        from engram import context as _ctx_active
        _hit = _ctx_active.find_by_ask_hash(root, query)
        if _hit is not None:
            _ctx_active.set_active(root, session.current(root), _hit[0])
    if from_advisor:
        # The funnel's `pulled` stage. A cite alone cannot say whether the read was prompted by a CARD
        # or was a cold ask, and that ambiguity is what made the advisor's usefulness unmeasurable — see
        # `ledger.PULL`. Attribution comes from the card's own pull command, so it is OBSERVED.
        from engram.advise import ledger as _ledger
        for name in result.citations:
            _ledger.record_pull(store, name, session.current(root))
    _sid = session.current(root)
    if _sid and result.citations:
        try:
            _wc = Chain(store.chain_path("work"))
            _mine = {c.subsystem for c in _active_claims(root) if c.session == _sid}
            for _sub in _mine:
                for name in result.citations:
                    work.record_use(_wc, _sid, name, _sub)
        except (OSError, ValueError):
            pass                    # co-use is advisory; it may never break a recall

    if result.opened:
        return result               # an address is not a question: no miss to record, and no search to account for
    if not result.citations:
        _record_gap(store, query)   # the miss is recorded HERE so BOTH entrypoints record it
    _record_recall(store, query, result, kinds=kinds, project=project)   # …and so does the savings row, for the same reason
    return result


def _scrub_query(query: str) -> str:
    """A recall query, made safe and bounded."""
    if not (query or "").strip():
        return ""
    try:
        from engram import secrets as _secrets
        cleaned, _findings = _secrets.redact(query)
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("cli", "scrub query", exc, advisory=True)
        return ""
    return " ".join(cleaned.split())[:300]


def _record_recall(store: Store, query: str, result: "router.AskResult", *, kinds=None, project: str = "") -> None:
    """The `recall` + `over-return` telemetry rows — on the SHARED path, not in `cmd_ask`."""
    from engram import recalls

    cf = _grep_counterfactual(store, query)
    # the recall HOME, never telemetry: telemetry rotates, and a rotated recall row was a key the
    # index stopped learning: 2 of 167 rows were read. Same fields; `recalls.EVENT` is the `event`
    # they carry.
    recalls.record(store, {
        "query": _scrub_query(query),
        "cited": list(result.citations),
        # the filter this ask carried, so whether narrowing helps is counted, not believed.
        "kinds": sorted(kinds or ()), "project": project,
        "query_len": len(query), "citations": len(result.citations),
        "bytes_read": result.bytes_read,
        "context_bytes": counterfactual.context_bytes(store.root / "pages", result.citations),
        "cf_corpus": counterfactual.CORPUS,
        "grep_line_bytes": cf.line_bytes,     # the headline baseline: what grep PRINTS
        "grep_bytes": cf.file_bytes,          # the upper bound: whole matching files
        "grep_files": cf.n_files,
        "bytes_saved": cf.saved_against(result.bytes_read),   # SIGNED — negative is a real answer
    })


def cmd_oracle(root: Path, kind: str = "", limit: int = 0) -> int:
    """`engram oracle` — accuse every page that cannot be found by its own question."""
    from engram import exits as _exits, oracle as _oracle, schema as _schema

    accusations, probed, skipped = _oracle.sweep(root, kind, limit)
    accused = [a for a in accusations if a.accused]
    unmeasured = [a for a in accusations if not a.accused]
    for a in accused:
        print(f"  ✗ {a.detail}")
    print(f"\noracle: {probed} page(s) probed · {len(accused)} unreachable by their own question")
    if unmeasured:
        from engram import schema as _s
        by_kind = sorted({a.kind for a in unmeasured if a.kind in _s.NO_PROBE})
        by_page = sorted({a.kind for a in unmeasured if a.kind not in _s.NO_PROBE})
        if by_kind:
            print(f"  ℹ️  UNMEASURED by design ({', '.join(by_kind)}) — these kinds declare no "
                  f"question side; `schema.NO_PROBE` says why.")
        if by_page:
            n = len([a for a in unmeasured if a.kind not in _s.NO_PROBE])
            print(f"  ℹ️  {n} page(s) UNMEASURED ({', '.join(by_page)}) — their kind DOES declare a "
                  f"question side, but these pages left it empty (free prose predating typed slots). "
                  f"Not a defect, and not a clean bill either.")
    if skipped:
        print(f"  ⚠️  {skipped} page(s) NOT probed (--limit {limit}) — this is not a clean bill for them.")
    if not probed:
        print("  ⚠️  NOTHING was probed. A sweep that finds nothing over an empty set is not a pass.")
        return _exits.FAILED
    # ⛔ Exit 0 even with accusations: this is an ADVISORY reader, not a gate. Making it fail a push
    # would put a 410-ms-per-page probe on the push path and it would be disabled within a week.
    return _exits.OK


def _ask_session(root: Path, wanted: str, *, text: bool = False) -> int:
    """`ask --session <id|prefix>` — the pages of ONE CONVERSATION, across its continuation chain."""
    from engram.chain import Chain as _Chain
    known = [s.id for s in session.sessions_from(_Chain(Store(root).chain_path("session")))]
    exact = [s for s in known if s == wanted]
    matches = exact or sorted({s for s in known if s.startswith(wanted)})
    if len(matches) > 1:
        print(f"ask --session: {len(matches)} sessions start with {wanted!r} — name one:", file=sys.stderr)
        for sid in matches:
            print(f"    --session {sid}", file=sys.stderr)
        return 2
    rows = Store(root).pages_of_session(matches[0]) if matches else []
    if not rows:
        print(f"ask --session: no pages for {wanted!r}"
              f"{' (unknown session)' if not matches else ''}", file=sys.stderr)
        return 0
    # `_budgeted` is the ONE home for the pull's ceiling: 12,000 chars, and it SAYS when it cut
    # — a second cap here would be a fitted constant nobody could argue with.
    from engram.router import _budgeted
    from engram.store import parse_page as _parse_page
    _labels = Store(root).labels()                                  # one read, every row's complete label
    for name, kind, _projects in rows:
        _lab = _labels.get(name)
        print(f"[[{name}]]" + (f" · {kind}" if kind else "") + (f" — {_lab}" if _lab else ""))
        if text:
            page = Store(root).page_path(name)
            if page.exists():
                body = _budgeted(_parse_page(page).body)
                print(body if body.endswith("\n") else body + "\n")
    return 0


def _answer_line(store: "Store", name: str, label: str) -> str:
    """ONE LINE OF AN ANSWER TO A QUESTION: `[[name]] · kind · project — label`."""
    from engram import store as _store
    path = store.page_path(name)
    fm = _store.frontmatter_of(path) if path else {}
    said = " · ".join(part for part in (fm.get("kind", ""), ", ".join(_store.projects_of(fm))) if part)
    head = f"[[{name}]] · {said}" if said else f"[[{name}]]"
    return f"{head} — {label}" if label else head


def _narrowing_line(store: "Store", result: "router.AskResult", kinds, project: str) -> str:
    """THE LINE THAT SAYS WHEN TO NARROW, or `""` when there is nothing to say."""
    under = " · ".join(part for part in (f"kind {', '.join(sorted(kinds))}" if kinds else "",
                                         f"project {project}" if project else "") if part)
    if not result.citations:
        return f"{router.NARROW_LEAD}nothing matched under {under}: ask again without it" if under else ""
    if not result.beyond:
        return ""
    from collections import Counter
    from engram import store as _store
    by_kind, by_project = Counter(), Counter()
    for name in result.beyond:
        path = store.page_path(name)
        fm = _store.frontmatter_of(path) if path else {}
        if fm.get("kind"):
            by_kind[fm["kind"]] += 1
        by_project.update(_store.projects_of(fm))

    def top(counted: "Counter") -> str:
        return ", ".join(f"{what} {n}" for what, n in sorted(counted.items(), key=lambda x: (-x[1], x[0]))[:4])
    offers = [part for part in (f"by kind: {top(by_kind)}" if by_kind and not kinds else "",
                                f"by project: {top(by_project)}" if by_project and not project else "") if part]
    if not offers:
        return ""
    how = " or ".join(word for word in ("" if kinds else "--kind (in the tool: kinds)",
                                        "" if project else "--project (in the tool: project)") if word)
    return (f"{router.NARROW_LEAD}{len(result.beyond)} more ranked next, {' · '.join(offers)}. "
            f"To reach them ask again with {how}")


def cmd_ask(root: Path, query: str, k: int | None = None, from_advisor: bool = False,
            frames: bool = False, threads: bool = False, kind: "list | None" = None,
            *, text: bool = False, session: str | None = None, project: "str | None" = None) -> int:
    if session:
        return _ask_session(root, session, text=text)
    try:
        narrowed = asked_project(root, project)
    except NoSuchProject as exc:                      # said, with the names there are; exit 2 like every refusal
        print(f"engram ask: {exc}", file=sys.stderr)
        return 2
    result = answer(root, query, k, from_advisor, frames=frames, threads=threads,
                    kinds=frozenset(kind) if kind else None, text=text, project=narrowed)
    if result.opened:
        # an ADDRESS. What it names is the answer, as `opened.render` wrote it: nothing beside it, and no
        # invitation to declare a miss, because nothing was searched.
        print(result.bodies[result.opened], end="")
        return 0
    _answered = Store(root)
    labels = _answered.labels()        # each page shown with its COMPLETE label, the link first
    for name in result.citations:
        print(_answer_line(_answered, name, labels.get(name, "")))
        # 🚨 `ask` is a PULL when asked to be. Beneath the citation, never instead of it: the
        # names are what the default surface promises, and an unbounded injection was refused once, when a copy of
        # the index was 79% of a 56 KB session start. So this is an EXPLICIT verb.
        if text and (body := result.bodies.get(name)):
            print(body if body.endswith("\n") else body + "\n")
    print(f"({len(result.citations)} citations · {result.bytes_read} bytes read)")
    if (narrow := _narrowing_line(_answered, result, kind, narrowed)):
        print(narrow)
    print(f'  ↳ nothing here answered it?  engram missed "{query}"')
    return 0


def cmd_missed(root: Path, query: str) -> int:
    """`engram missed "<question>"` — the caller DECLARES that recall failed."""
    from engram import context as _context, queue as _queue
    q = (query or "").strip()
    if not q:
        print("engram missed: give the question that found nothing", file=sys.stderr)
        return 2
    node_id = _context.remember_failure(root, q, src=_context.SRC_ASK)
    if not node_id:
        # Never silent: a caller who reports a miss and gets nothing back cannot tell "recorded" from
        # "swallowed", and would stop reporting.
        print("engram missed: could not record it (nothing written)", file=sys.stderr)
        return 1
    _queue.enqueue(_queue.FAILED_ASK, {"kind": "context", "id": node_id, "src": _context.SRC_ASK},
                   problem=q, session=session.current(root) or "")
    print(f"recorded: recall missed {q!r}")
    return 0


def cmd_signature(root: Path, page: str) -> int:
    """`engram signature <page>` — STAGE 0+1 of the staged frame producer."""
    from engram import frames as _frames, segments as _segments
    hits = sorted(Store(root).pages_dir.glob(f"*{page}*.md"))
    if not hits:
        print(f"engram signature: no page matching {page!r}", file=sys.stderr)
        return 2
    raw = hits[0].read_text(encoding="utf-8", errors="replace")
    turns = _frames.turns_from_page(raw)
    if turns:
        from engram.advise import adapters as _adapters
        _floor = _frames.settings(root)["prose_floor_chars"]
        table = _segments.signature_table(turns, _adapters.get(None).is_machine_turn, _floor)
        if not table:
            # a TRUE zero, not a failed measurement: the page has turns, and no segment in it
            # carries the assistant prose a frame needs. Said as such, exit 0: only the case where there was
            # nothing to measure is refused.
            print(f"{hits[0].name}: {len(turns)} turns -> 0 candidates (no segment has {_floor} chars of "
                  f"assistant prose) — nothing for the drafter, no model call")
            return 0
    else:
        table = []

    if not table:
        print(f"engram signature: {hits[0].name} contains no session turns — nothing to measure",
              file=sys.stderr)
        return 2

    tokens = _segments.token_estimate(table)
    if tokens <= 0:
        print(f"engram signature: {hits[0].name} segmented to {len(table)} segment(s) but zero "
              f"signature tokens — the estimator disagrees with the segmenter, so no ratio is honest",
              file=sys.stderr)
        return 2

    print(_segments.render(table))
    print(f"\n{hits[0].name}: {len(raw):,} bytes -> {len(table)} segments -> "
          f"{tokens:,} signature tokens ({len(raw) // 4 // tokens}x), no model call")
    return 0


def cmd_extend(root: Path, page: str, additions: dict) -> int:
    """`engram extend <page> --<slot> "<text>"` — refine a page in place."""
    from engram import authoring
    try:
        path = authoring.extend_page(root, page, additions)
    except authoring.PageNotFound as exc:
        print(f"engram extend: {exc}", file=sys.stderr)
        return 2
    except (ValueError, KeyError) as exc:
        print(f"engram extend: {exc}", file=sys.stderr)
        return 2
    touched = ", ".join(sorted(k for k, v in additions.items() if (v or "").strip()))
    print(f"extended [[{path.stem}]] ({touched})")
    return 0


def cmd_lane_run(root: Path, lane: str) -> int:
    """`engram lane-run fast|work` — ONE cycle of one lane."""
    from engram import config as _config, daemon as _daemon, lanes as _lanes
    cfg = _config.load(root)
    if lane == _lanes.FAST:
        out = _lanes.fast_cycle(root)
    else:
        out = _lanes.work_cycle(root, cfg, llm_fn=_daemon._work_llm(root),
                                propose=_daemon._work_propose(root))
    print(f"{lane} cycle: " + " ".join(f"{k}={v}" for k, v in (out or {}).items() if k != "errors"))
    return 0


ADVISE_EMBED_BUDGET_S = 0.35


def _semantic_candidates(root: Path, query: str) -> tuple[list, str]:
    """Ask the DAEMON for semantic candidates. Returns `(candidates, backend)`."""
    from engram import control
    from engram import warmth
    warmth.note_activity(root)
    ok, why = warmth.worth_asking(root, ADVISE_EMBED_BUDGET_S)
    if not ok:
        return [], why

    reply = control.call(root, "embed", {"query": query}, timeout=ADVISE_EMBED_BUDGET_S)
    if not reply or not reply.get("ok"):
        return [], "lexical (embed over budget or daemon down)"
    result = reply.get("result") or {}
    if result.get("backend") != "embed":
        return [], "lexical (no model on this store)"
    return [(n, float(s)) for n, s in result.get("candidates", [])], "embed"


#: Moments whose payload is an OPERATION, not a question.
_TOOL_MOMENTS = (schema.PRE_BASH, schema.PRE_EDIT, schema.PRE_READ)


def _tool_verdict(store, root: Path, request, already, *, semantic_of):
    """THE ONE PLACE a checkpoint's verdict is decided."""
    from engram import context as _ctx_q
    from engram.advise import core
    question = ""
    if request.checkpoint in _TOOL_MOMENTS:
        question = _ctx_q.active_ask(root, request.session_id or "").strip()

    if question:
        sem_q, backend_q = semantic_of(question)
        verdict = core.advise(store, question, request.project, request.checkpoint,
                              exclude=already, semantic=sem_q,
                              hosts=getattr(request, "hosts", frozenset()))
        if verdict.offered:
            return verdict, backend_q, sem_q, {"scored": "question", "question": question}
        if request.checkpoint == schema.PRE_READ:
            # the path is evidence, never the query
            return verdict, backend_q, sem_q, {"scored": "question", "question": question}
    elif request.checkpoint == schema.PRE_READ:
        # The COST guard: no question and nothing worth matching, so return before reading any
        # index or scoring any row. This fires on every `Read`, the most frequent tool call there is.
        return core.Verdict(None, core.SILENCE_NO_CANDIDATE), "", [], {"scored": "question", "question": None}

    sem, backend = semantic_of(request.context)
    return (core.advise(store, request.context, request.project, request.checkpoint,
                        exclude=already, semantic=sem,
                        raw_command=request.raw_command, hosts=getattr(request, "hosts", frozenset())), backend, sem,
            {"scored": "context", "question": question or None})


def cmd_advise(root: Path, terminal: str | None, from_stdin: bool, context: str | None,
               measure: bool = False, checkpoint: str | None = None,
               project: str | None = None, emit=print, payload: str | None = None,
               session_id: str | None = None) -> int:
    """The advisor hook entrypoint, WITH THE CRASH GUARD."""
    if from_stdin and not measure and not os.environ.get("ENGRAM_ADVISOR_SERVER"):
        if payload is None:
            try:
                payload = sys.stdin.read()
            except Exception as exc:               # noqa: BLE001
                # This IS the advise's whole input. Failing to read it means the card is answering
                # nothing, and a silent `None` here is indistinguishable from a prompt with no text.
                from engram import logs as _logs
                _logs.swallowed("advise", "reading the hook payload from stdin", exc)
                payload = None
        if session_id is None:
            session_id = _hook_session(root, _payload_dict(payload), terminal=terminal)
            if not session_id:
                return 0          # the door counted it; an advise for no session seals nothing session-keyed
        try:
            from engram import advisor_server as _adv

            reply = _adv.ask(root, payload, project=project, checkpoint=checkpoint,
                             terminal=terminal, session=session_id)
            if reply is not None and reply.get("ok"):
                if reply.get("stdout"):
                    emit(reply["stdout"])
                return int(reply.get("exit", 0))
            if reply is not None and reply.get("stale"):
                pass        # the server is on an older release and is re-executing — answer here, on this one
            elif _adv.socket_path(root).exists() or reply is not None:
                # It EXISTS and did not answer, or answered with a fault — that is an outage, not an
                # absence, and it is the case worth shouting about.
                told = _adv.report_unreachable(root, (reply or {}).get("error", "no reply"))
                print(f"engram: the advisor process is UNREACHABLE — answering in-process (slower). "
                      f"daemon {'notified' if told else 'ALSO unreachable'}.", file=sys.stderr)
        except Exception as exc:                   # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("advise", "asking the supervised advisor", exc, advisory=False)
            print(f"engram: could not reach the advisor process ({type(exc).__name__}) — "
                  f"answering in-process.", file=sys.stderr)

    try:
        return _cmd_advise_inner(root, terminal, from_stdin, context, measure, checkpoint,
                                 project, emit, payload, session_id)
    except Exception as exc:
        from engram import logs
        logs.swallowed("advise", "running the advisor hook", exc, advisory=False)
        try:
            from engram.advise import ledger as _ledger
            _ledger.record_silence(Store(root), f"crash:{type(exc).__name__}", None)
        except Exception as seal_exc:
            logs.swallowed("advise", "sealing the crash event", seal_exc, advisory=False)
        print(f"engram: the advisor CRASHED ({type(exc).__name__}) — see ~/.engram/engram.log",
              file=sys.stderr)
        return 0


def _advise_failure(store: Store, root: Path, request, adapter, emit, measure: bool = False) -> int:
    """At an UNEXPECTED ENVIRONMENT FAILURE, what engram holds, BEFORE the agent reasons about it."""
    from collections import Counter as _Counter
    from engram import schema as _schema, superarc as _superarc, arc as _arc_page
    from engram.advise import core as _core, failure as _failure, ledger as _ledger
    found = _failure.read("Bash", {"command": request.context, "description": request.description},
                          request.output, request.failed, said=request.said)
    if found is None:
        return 0
    if not measure:
        _failure.record_seen(store, found, request.session_id)      # matched or not
    hits = _failure.matches(root, found, request.context, request.project)
    if not hits:
        if not measure:
            _ledger.record_silence(store, _core.SILENCE_FAILURE_UNMATCHED, request.session_id)
        return 0
    kinds, labels = store.kinds(), store.labels()
    counts = _Counter(kinds.get(h, "page") for h in hits)
    ask = found.error.replace("'", "\\'")
    lines = ["engram: " + " · ".join(f"{n} {k}" for k, n in sorted(counts.items())) + " match this failure · "
             + f"`engram_ask('{ask}')`"]
    lines += [f"- [[{h}]]" + (f" — {labels[h]}" if labels.get(h) else "") for h in hits]
    # the walk climbs from THIS SESSION's arc to its project's superarc, so both are the session's
    # project; `request.project` is the cwd's, which only scoped the match above.
    session_project = session.project_for_session(root, request.session_id or "")
    if session_project:
        walk = [f"[[{_superarc.page_name(session_project)}]]"]
        _mine = _arc_page.page_of(root, session_project, request.session_id)
        if _mine is not None:
            walk.append(f"[[{_mine.stem}]]")
        lines.append("walk: " + " → ".join(walk))
    if not measure:
        for h in hits:
            # No `project=`: the ledger reads the session's own through the one door.
            _ledger.record_offer(store, h, request.session_id, checkpoint=_schema.POST_FAIL)
    emit(adapter.emit_text("\n".join(lines), request.event))
    return 0


def _cmd_advise_inner(root: Path, terminal: str | None, from_stdin: bool, context: str | None,
                      measure: bool = False, checkpoint: str | None = None,
                      project: str | None = None, emit=print, payload: str | None = None,
                      session_id: str | None = None) -> int:
    """The advisor hook entrypoint: offer ONE lean card, or inject nothing."""
    from engram import telemetry
    from engram.advise import adapters, core, ledger

    adapter = adapters.get(terminal)
    request = adapter.parse(payload if payload is not None else sys.stdin.read()) if from_stdin else \
        adapters.AdviseRequest(context=context or "", project=project,
                               checkpoint=checkpoint or adapters.AdviseRequest.checkpoint)
    import dataclasses as _dc
    from engram import projects as _projects
    _host = request.session_id or ""
    cwd_project = request.project or project or (_projects.resolve(root, request.cwd) if request.cwd else None)
    request = _dc.replace(
        request, session_id=(session_id if session_id is not None
                             else "" if from_stdin else session.current(root)),
        project=cwd_project)
    store = Store(root)
    if from_stdin and not measure and not request.session_id:
        telemetry.record_degraded(store, session.IDENTITY_DEGRADED_EVENT, session="", host_session=_host,
                                  why="an advise hook request reached the advisor without an engram session")
        return 0
    if request.checkpoint == schema.POST_FAIL:
        return _advise_failure(store, root, request, adapter, emit, measure)
    if measure:
        from engram import chain as _chain
        with _chain.readonly():
            verdict, backend, sem, scored = _tool_verdict(
                store, root, request, ledger.offered(store, request.session_id),
                semantic_of=lambda q: _semantic_candidates(root, q))
        rendered = adapter.emit(verdict.card, request.checkpoint)
        print(json.dumps({"offered": verdict.offered, "page": verdict.card.name if verdict.card else None,
                          "score": round(verdict.best_score, 4), "reason": verdict.reason,
                          **scored,                  # which query this verdict belongs to: the question, or the context
                          "backend": backend, "semantic_candidates": len(sem),
                          "rendered": rendered or ""}, indent=2))
        return 0
    if from_stdin and not adapter.reaches_model(request.event, request.checkpoint):
        return 0
    #: What this run has to say beside its card — gathered, and delivered ONCE with it (`adapter.emit_said`).
    _notes: list[str] = []
    from engram import trace as _trace
    _trace.append(request.session_id, request.checkpoint,
                  {"ask": request.context, "project": request.project})
    # WHERE THE OFFER CHAIN STANDS, taken on the line before the exclusions are read, so the
    # replay corpus can rebuild them EXACTLY. Taken after the verdict it would include this call's own
    # offer, which is sealed before emitting.
    _offers_at = ledger._chain_position(store)
    already = ledger.offered(store, request.session_id)
    if from_stdin and not config.load(root).advisor_cards:
        # cards are off: select nothing (it costs 0.5-2 s a call); the notices below still speak.
        verdict = core.Verdict(None, core.SILENCE_CARDS_OFF)
    else:
        verdict, _backend, _sem, _scored = _tool_verdict(store, root, request, already,
                                                semantic_of=lambda q: _semantic_candidates(root, q))
    try:
        _claims = _active_claims(root)
        _cn = _work_mod.contention_notice(
            root, request.session_id,
            _work_mod.live_contention(root, _claims),      # the rule every reader applies
            _claims)                                       # what each other session says it is doing there
        if _cn:
            _notes.append(_cn)
    except Exception as exc:               # a coordination notice may never break a tool call
        from engram import logs as _logs
        _logs.swallowed("work", "surfacing shared-ledger contention", exc, advisory=True)

    try:
        _ln = _lessons_mod.notice(root, request.session_id)
        if _ln:
            _notes.append(_ln)
    except Exception as exc:               # a nudge may never break a tool call
        from engram import logs as _logs
        _logs.swallowed("lessons", "surfacing a voiced lesson", exc, advisory=True)

    if request.checkpoint == "UserPromptSubmit" and request.session_id:
        try:
            from engram import health as _health
            if (_hn := _health.notice(root, request.session_id)):
                _notes.append(_hn)
        except Exception as exc:               # a notice may never break a prompt
            from engram import logs as _logs
            _logs.swallowed("health", "surfacing the fault notice", exc, advisory=False)
    if request.checkpoint == "UserPromptSubmit" and request.session_id:
        try:
            from engram import arc as _arc_n
            _an = _arc_n.notice(root, request.session_id, session.project_for_session(root, request.session_id))
            if _an:
                _notes.append(_an)
        except Exception as exc:               # a notice may never break a prompt
            from engram import logs as _logs
            _logs.swallowed("arc", "surfacing the arc notice", exc, advisory=True)

    if verdict.card is not None and not already:
        # the session's FIRST card says how to use a card (`core.CARD_TIP`); `already` is what this session
        # was offered before this call, so every later card is the fact alone.
        verdict = _dc.replace(verdict, card=_dc.replace(verdict.card, first=True))
    rendered = adapter.emit(verdict.card, request.checkpoint)
    if rendered:
        ledger.record_offer(store, verdict.card.name, request.session_id,
                            getattr(verdict, "via_interpretation", ""),
                            getattr(verdict, "via_pattern", ""),
                            checkpoint=getattr(request, "checkpoint", "") or "")
        from engram import context as context_mod
        from engram.keys import remember_context
        _tool_moment = request.checkpoint in _TOOL_MOMENTS
        remember_context(store, verdict.card.name,
                         "" if _tool_moment else request.context,
                         cmd=request.context if _tool_moment else "",
                         src=(context_mod.SRC_COMMAND if _tool_moment else context_mod.SRC_PROMPT))
        if not _tool_moment and request.session_id:
            _hit = context_mod.find_by_ask_hash(root, request.context)
            if _hit is not None:
                context_mod.set_active(root, request.session_id, _hit[0])
    # ONE DELIVERY for everything this run says: the notices, then the card. Before a tool call that is one
    # JSON object; plain text printed beside it made the whole output plain, and none of it arrived.
    _said = adapter.emit_said(_notes, verdict.card if rendered else None, request.checkpoint, request.event)
    if _said:
        emit(_said)
    if not rendered:
        ledger.record_silence(store, verdict.reason or "not-rendered", request.session_id)
        if (request.checkpoint in (schema.PROMPT, schema.SESSION_START)
                and verdict.reason in (core.SILENCE_NOT_TOPICAL, core.SILENCE_BELOW_FLOOR,
                                       core.SILENCE_NO_CANDIDATE, core.SILENCE_TIED)):
            from engram import context as context_mod, queue as _queue
            node_id = context_mod.remember_failure(root, request.context)
            if node_id:
                _queue.enqueue(_queue.FAILED_ASK,
                               {"kind": "context", "id": node_id, "src": context_mod.SRC_FAILURE},
                               problem=request.context, session=request.session_id or "")
        telemetry.record(store, "advise", {"reason": verdict.reason,
                                           "best_score": round(verdict.best_score, 4),
                                           "checkpoint": request.checkpoint})
    _replay_mod.record(store, session=request.session_id or "", project=request.project or "",
                       checkpoint=request.checkpoint, context=request.context,
                       raw_command=request.raw_command, k=1, verdict=verdict,
                       offers_at=_offers_at)
    return 0


def cmd_mcp(root: Path, print_tools: bool = False) -> int:
    """Run the MCP stdio server (the universal AI-CLI adapter). A host launches `engram mcp` and speaks
    JSON-RPC over stdio; its tools (`engram_ask`, `engram_save`, `engram_idea`, `engram_note`) drive the
    same product paths the CLI does. Blocks until stdin closes.
    """
    import sys
    from engram import mcp_server
    if print_tools:
        json.dump(mcp_server.TOOLS, sys.stdout)
        sys.stdout.write("\n")
        return 0
    mcp_server.serve(root, sys.stdin, sys.stdout)
    return 0


def cmd_telemetry(root: Path, as_report: bool) -> int:
    from engram import telemetry
    store = Store(root)
    print(telemetry.report(store) if as_report else json.dumps(telemetry.summary(store), indent=2))
    return 0


def _captured_recently(root: Path, days: int = 7) -> int:
    """How many sessions Engram auto-digested into pages in the last `days` — the visible 'it's working and
    growing' signal for session-start. Counts real `digest` events on the main log by timestamp (the
    automatic growth mechanism); never a hand-set number.
    """
    from datetime import date, timedelta
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    # BOTH kinds: `session-digest` is the canonical capture, `digest` the historical
    # transcript import. A counter that watched only one would report zero after the split — a false
    # "nothing was captured", which is the exact shape this codebase keeps finding.
    return sum(1 for e in Chain(Store(root).log_path).events()
               if e.kind in ("digest", "session-digest") and e.ts >= cutoff)


#: How many OPEN threads session-start surfaces. Small on purpose: this is the section that says
#: "you are already mid-something", and a list of twenty is a backlog, which nobody reads as state.
_OPEN_THREADS = 4


def _last_session_arc(store: Store, project: str, entries: list | None = None) -> tuple[str, list[str]]:
    """`(arc page name, lines)` — what the LAST session of this project did, and what is next."""
    from engram import arc as _arc_mod          # the ONE home of `LINKED_KINDS`
    # Find the arc through the INDEX, then read that ONE file — not the corpus.
    arcs = [p for p in (store.index_entries() if entries is None else entries)
            if p.kind == "arc" and project in (p.projects or [])]
    if not arcs:
        return "", []
    newest = max(arcs, key=lambda p: (p.path.stat().st_mtime if p.path else 0))
    text = newest.path.read_text(encoding="utf-8", errors="replace") if newest.path else ""
    head, _sep, body = text.partition("\n---\n")
    lines: list[str] = []

    from engram import schema as _schema_read
    try:
        _slots = _schema_read.parse_slots("arc", body)
    except Exception as exc:                  # noqa: BLE001 — the banner may never fail on one page
        from engram import logs as _logs_read
        _logs_read.swallowed("arc", f"reading the slots of {newest.name}", exc, advisory=True)
        _slots = {}

    def _field(label: str) -> str:
        return (_slots.get(label.lower().replace(" ", "_")) or "").strip()

    from engram import arc as _arc_kind
    _next_src = _arc_kind.source_in(text, "next")
    if (nxt := _field("Next")):
        if _arc_kind.is_unauthored(nxt):
            lines.append("next · the last session did not author one — see `did` and `touched` "
                         "below for where it got to")
        elif _next_src == _arc_kind.DERIVED:
            lines.append(f"next · ⚠️ DERIVED, not confirmed — engram proposed this from sealed "
                         f"evidence and nobody stood behind it yet. Confirm or replace it: "
                         f"`engram arc-so-far --session <id> --next '<the real one>'` · {nxt}")
        else:
            lines.append(f"next · {nxt}")
    for _dead in [i.strip() for i in (_field("Avoid") or "").split("|") if i.strip()]:
        # ⚠️ The prefix supplies the imperative, so strip one the author already wrote — otherwise
        # the line reads "do NOT · do NOT re-derive…". Both styles are natural to write, and the
        # card may not punish either.
        _clean = _dead
        for _lead_in in ("do not ", "don't ", "dont "):
            if _clean.lower().startswith(_lead_in):
                _clean = _clean[len(_lead_in):]
                break
        lines.append(f"⛔ do NOT · {_clean}")

    if (pri := _field("Priority")):
        _src = _field("Priority Source")
        lines.append(f"priority · {pri}" + (f" ({_src})" if _src else ""))

    # ── 2 · THE WALKABLE LINKS — this arc's decisions and deferrals, each with its label ───
    if (m := re.search(r"^links:\s*\[(.*?)\]\s*$", head, re.M)):
        names = [n.strip() for n in m.group(1).split(",") if n.strip()]
        _rows, _more = _arc_mod.settled_view(store, names)
        for _name, _kind, _label in _rows:
            lines.append(f"{_kind} · [[{_name}]]" + (f" — {_label}" if _label else ""))
        if _more:
            _sid = next((l.split(":", 1)[1].strip() for l in head.splitlines() if l.startswith("session:")), "")
            lines.append(f"+{_more} more settled · `engram ask --session {_sid}`")

    _ended = next((l.split(":", 1)[1].strip() for l in head.splitlines()
                   if l.startswith("ended:")), "")
    _snap = next((l.split(":", 1)[1].strip() for l in head.splitlines()
                  if l.startswith("at_write:")), "")
    if _snap:
        from engram import arc as _arc_now
        _now = _arc_now.at_write(store.root)
        _bits = []
        for _pair in _snap.split(" · "):
            _k, _, _v = _pair.partition("=")
            _cur = _now.get(_k)
            if _cur is None or str(_cur) == _v:
                _bits.append(f"{_k} {_v} unchanged")
            else:
                _bits.append(f"{_k} {_v} → {_cur}")
        if _bits:
            lines.append("verify · " + " · ".join(_bits))

    if _ended:
        _since = ""
        try:
            from engram import unlanded as _unl
            _n = _unl._git(Path.cwd(), "rev-list", "--count", f"--since={_ended}", "HEAD")
            if _n and _n != "0":
                _since = f" · {_n} commit(s) landed since"
        except Exception:                         # silent-ok: staleness is advisory, never blocking
            _since = ""
        lines.append(f"age · written {_arc_kind.elapsed_phrase(_ended)}{_since}")

    if (did := _field("did")):
        lines.append("did · the session did not author one" if _arc_kind.is_unauthored(did)
                     else f"did · {did}")
    return newest.name, lines

def _carry_promise(root, arc_name: str, _arc_lines: list[str], sid: str) -> str:
    """Seal the previous session's `next` as a CARRIED promise, once, and return the line to print."""
    from engram import arc as _arc_kind, schema as _schema_mod, work as _work_mod
    page = Path(root) / "pages" / f"{arc_name}.md"
    if not page.exists():
        return ""
    _raw = page.read_text(encoding="utf-8", errors="ignore")
    nxt = (_schema_mod.parse_slots("arc", _raw)
           .get("next") or "").strip()
    if not _arc_kind.is_a_promise(nxt, _arc_kind.source_in(_raw, "next")):
        return ""
    try:
        if not sid:                               # the door could not answer
            return ""
        chain = Chain(Store(root).chain_path("work"))
        if any(page == arc_name for page, _promise in _work_mod.carried_of(chain, sid)):
            return ""                             # already carried: session-start may run twice
        chain.append(_work_mod.CARRIED_KIND, arc_name, _work_mod.encode_carried(sid, nxt))
    except Exception as exc:                      # noqa: BLE001 — a banner may never fail a session
        from engram import logs as _logs
        _logs.swallowed("arc", "carrying the previous session's promise into the work ledger", exc,
                        advisory=True)
        return ""
    return ("carried · this promise is registered in the shared work ledger as CARRIED (not a "
            "claim — `engram work-claim` it when you start, and `engram work-done` when it lands)")


def _owed_across_sessions(root, project: str, top: int = 3, skip: str = "") -> list[str]:
    """The superarc's OWED + DEFERRED, as session-start lines. `[]` when the project has no arcs."""
    from engram import superarc as _superarc
    page = Path(root) / "pages" / f"{_superarc.page_name(project)}.md"
    if not page.exists():
        return []
    text = page.read_text(encoding="utf-8", errors="replace")
    out: list[str] = []
    owed = [l for l in text.split("## What is owed")[-1].split("## ")[0].splitlines()
            if l.startswith("- ")]
    if skip:
        _key = " ".join(skip.split())[:80]
        owed = [l for l in owed if _key not in " ".join(l.split())]
    for line in owed[:top]:
        out.append(f"▸ owed · {line[2:].strip()}")
    if len(owed) > top:
        out.append(f"  …and {len(owed) - top} more — `engram ask \"what is owed\"`")
    # what the newest arc did NOT carry is counted in one line, never listed here: it is history now.
    if "## Earlier promises" in text:
        _earlier = [l for l in text.split("## Earlier promises")[-1].split("\n## ")[0].splitlines() if l.startswith("- ")]
        if _earlier:
            out.append(f"  {len(_earlier)} earlier promise(s) not carried forward — "
                       f"`engram ask \"{_superarc.page_name(project)}\"`")
    if "## Deliberately not done" in text:
        block = text.split("## Deliberately not done")[-1].split("## ")[0]
        for line in [l for l in block.splitlines() if l.startswith("- ")]:
            out.append(f"⏳ deferred · {line[2:].strip()}")
        for line in [l for l in block.splitlines() if "**until:**" in l]:
            out.append(f"     {line.strip()}")
    return out


def _open_threads(store: Store, project: str) -> list[tuple[str, str, str, str]]:
    """Unresolved threads for this project — `(page, problem, why)`, most recent first."""
    out: list[tuple[str, str, str, str]] = []
    rows = sorted((r for r in store.open_threads() if project in r[1]), key=lambda r: (r[2], r[0]))
    for name, _projects, mtime_ns, problem, why in rows[-_OPEN_THREADS:][::-1]:
        age = ""
        try:
            from datetime import datetime, timezone
            from engram.arc import elapsed_phrase as _elapsed
            age = _elapsed(datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).isoformat())
        except Exception:                     # silent-ok: a missing age costs a word, not a row
            age = ""
        out.append((name, problem, why, age))
    return out


def _snip(text: str, limit: int = 150) -> str:
    """Cut on a WORD boundary and mark the cut with `…`, or return the text untouched."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"


def _last_session_line(store: Store, project: str, entries, current: str, cwd: str) -> str:
    """The header line: the project's LAST session (not this one), when its arc ended, and the commits that
    landed in this repo since. `""` when the project has no earlier arc.
    """
    import re as _re
    import subprocess as _sp
    arcs = [p for p in entries if p.kind == "arc" and project in (p.projects or []) and p.path]
    best = None
    for p in arcs:
        try:
            head = p.path.read_text(encoding="utf-8", errors="replace").split("\n---\n", 1)[0]
        except OSError:
            continue                                  # silent-ok: an unreadable arc is not the header's to report
        sid = (_re.search(r"(?m)^session:\s*(\S+)", head) or [None, ""])[1]
        ended = (_re.search(r"(?m)^ended:\s*(\S+)", head) or [None, ""])[1]
        if sid and sid != current and ended and (best is None or ended > best[1]):
            best = (sid, ended)
    if best is None:
        return ""
    sid, ended = best
    line = f"last session `{sid[:8]}` · ended {ended[:16].replace('T', ' ')} UTC"
    try:
        r = _sp.run(["git", "-C", cwd, "rev-list", "--count", f"--since={ended}", "HEAD"], capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=5)
        if r.returncode == 0 and r.stdout.strip().isdigit():
            line += f" · {r.stdout.strip()} commit(s) here since"
    except (OSError, _sp.SubprocessError):
        pass                                          # silent-ok: no git, no repo — the header simply has no commit count
    return line


#: how many work-claim FILES session start lists before a `work-list` handle.
CLAIM_LINES = 12


def cmd_session_start(root: Path, project: str) -> int:
    """Autosearch at session start: surface pages relevant to THIS project + the index."""
    store = Store(root)
    _hook = _hook_stdin()
    _sid = _hook_session(root, _hook)
    # where nothing on this machine starts the background worker by itself (no systemd user session, no cron,
    # no Scheduled Task), the start of a session does. With the worker running, the usual case, it is one file read.
    _started_worker = None                # the pid, kept: the card says that THIS session started it
    try:
        from engram import persist as _persist
        _started_worker = _persist.start_unscheduled(root)
    except Exception as exc:              # a session's start is never failed by the worker's
        from engram import logs as _logs_ps
        _logs_ps.swallowed("session-start", "starting the background worker", exc)
    if not any(store.index_path_for(ns).exists() for ns in store.searched_namespaces()):
        store.build_index()
    _index_behind = store._index_is_current(store._index_fingerprint()) is None
    from dataclasses import replace as _replace
    _used = store._cite_counts()
    _entries = store.index_entries()        # ONCE — `_last_session_arc` below is handed this list
    pages = [_replace(pg, used=_used.get(pg.name, 0)) for pg in _entries]
    relevant = router.select_for_project(pages, project)

    if not pages:
        out = ["# 🧠 Engram — active (building up)",
               "*No pages yet — I capture each session automatically at close, and surface what's "
               "relevant here as your memory grows. Recall is automatic; you never invoke it.*\n"]
    else:
        grew = _captured_recently(root)
        growth = f" · +{grew} captured this week" if grew else ""
        out = [f"# 🧠 Engram — active · `{project}`{growth}"]
        # WHERE THE LAST SESSION LEFT OFF, before anything else: which session, when, what landed since.
        _last = _last_session_line(store, project, _entries, _sid or "", str((_hook or {}).get("cwd") or Path.cwd()))
        if _last:
            out.append(_last)
    from engram import disk as _disk_mod
    if (_disk_line := _disk_mod.warning(root)):
        out.insert(0, _disk_line)
    # the card LEADS with every current fault of every subsystem.
    try:
        from engram import health as _health
        out[1:1] = [ln + "\n" for ln in _health.card_lines(root, _sid or "")]   # what the card lists counts as told
    except Exception as exc:                      # noqa: BLE001 — never break a session open
        from engram import logs as _logs
        _logs.swallowed("health", "leading the card with the faults", exc, advisory=False)
    try:
        from engram import unlanded as _unlanded
        if (_not_landed := _unlanded.summary(Path.cwd())):
            out.append(_not_landed + "\n")
    except Exception as exc:                      # noqa: BLE001 — never break a session open
        from engram import logs as _logs
        _logs.swallowed("unlanded", "deriving what has not landed", exc, advisory=True)

    from engram import diagnostic as _diag
    _by_me = {"started": _started_worker} if _started_worker else {}
    if (_line := _diag.session_start_line(root, **_by_me)) and not _diag.reads_healthy(_line):
        out.append(_line + "\n")
    # an adopted successor, or a newer version live beside a configured model. Beside the health
    # line, never inside it: a healthy line is suppressed above, an adoption must still be said.
    out.extend(_ml + "\n" for _ml in _diag.model_lines(root))
    if (_ready := _diag.readiness_line(root, **_by_me)) and not _diag.reads_healthy(_ready):
        out.append(_ready + "\n")

    _anchor = len(out)
    _lead: list[str] = []

    claims = [c for c in _active_claims(root) if c.project == project]
    # in a SHARED checkout `git status` reports every session's changes — one party, shown once, no contention.
    _shared = work.shared_checkouts(Chain(store.chain_path("work")), claims) if claims else {}
    conts = [c for c in work.live_contention(root, claims) if c[0] == project]    # one function, every reader
    if claims:
        out.append(f"## 🔧 Live work claims · {project}")
        _by_file: dict[str, list] = {}
        for c in claims:
            _by_file.setdefault(c.subsystem, []).append(c)
        _files = sorted(_by_file)
        for f in _files[:CLAIM_LINES]:
            cs = _by_file[f]
            in_shared = [c for c in cs if c.claim in work.GIT_LABELS and c.session in _shared]
            others = [c for c in cs if c not in in_shared]
            parts = []
            if in_shared:
                parts.append(f"uncommitted in a shared checkout ({len(in_shared)} live session(s))")
            parts += [f"{c.session[:8]}" + (f" · {c.claim}" if c.claim else "") for c in others]
            out.append(f"▸ `{f}` — " + " · ".join(parts))
        if len(_files) > CLAIM_LINES:
            out.append(f"  …+{len(_files) - CLAIM_LINES} more file(s) — `engram work-list`")
        if conts:
            out.append("🚨 **CONTENTION** — two live sessions on one subsystem; coordinate before you touch it:")
            for _proj, subsystem, sids in conts:
                out.append(f"⚠️  `{subsystem}` ← {', '.join(sids)}")
        out.append("")

    try:
        _moved = work.moved_under(Chain(store.chain_path("work")),
                                  _sid, _open_sessions(root),
                                  session.heads_of(Chain(store.chain_path("session"))))
        if _moved:
            out.append("🔀 **MOVED UNDER YOU** — another live session has committed over a file you hold:")
            for m in _moved:
                out.append(f"⚠️  `{m.subsystem}` ← {m.session} ({m.from_sha[:8]}…{m.to_sha[:8]})")
            out.append("")
    except Exception as exc:                      # noqa: BLE001 — a derivation may never break the block
        from engram import logs as _logs
        _logs.swallowed("work", "deriving what moved under this session", exc)

    try:
        _sid_now = _sid
        if (_sid_now and work.needs_scope_nudge(Chain(store.chain_path("work")), _sid_now, project)
                and _has_had_a_turn(root, _sid_now)):
            from engram import naming as _naming, paths as _paths
            _seen = _paths.private_home() / "run" / f"scope-nudge-{_naming.slug(_sid_now)}"
            if not _seen.exists():
                _seen.parent.mkdir(parents=True, exist_ok=True)
                _seen.touch()
                out.append(
                    "📌 you are touching files but have not said **what you are doing** — one line "
                    "is what another session needs:\n"
                    "   `engram work-claim --subsystem <path> --claim \"editing: <why>\"`  "
                    "(verbs: " + ", ".join(work.INTENT_VERBS[:3]) + " — optional)")
                out.append("")
    except Exception as exc:                      # noqa: BLE001 — a nudge may never break the block
        from engram import logs as _logs
        _logs.swallowed("work", "deriving the scope nudge", exc)

    _elsewhere = sorted({proj for _sid, proj in (_open_sessions(root) or {}).items()
                         if proj and proj != project})
    if _elsewhere:
        _n = sum(1 for _s, pr in _open_sessions(root).items() if pr and pr != project)
        out.append(f"🌐 elsewhere on this box: {_n} live session{'s' if _n != 1 else ''} · "
                   + ", ".join(_elsewhere))
        out.append("")

    if _index_behind:
        out.append("⏳ engram: the index is BEHIND the store — the daemon rebuilds it on the slow "
                   "lane. Recall below may miss pages written since; `engram reindex` forces it now.")
        out.append("")

    from engram import superarc as _sa_mod
    arc_name, arc_lines = _last_session_arc(store, project, _entries)
    _lead.append(f"## ▶ NEXT · `{project}`")
    if arc_lines:
        for line in arc_lines:
            _lead.append(f"▸ {line}")
        _lead.append(f"arc [[{arc_name}]] · pull it with "
                     f"`engram ask \"{arc_name}\" --from-advisor`")
        if (_carry := _carry_promise(root, arc_name, arc_lines, _sid)):
            _lead.append(_carry)
    else:
        _lead.append("*no arc from a previous session in this project — this is the first, or the "
                     "last one did not close cleanly.*")
    # 🧭 THE PROJECT'S SHAPE OVER TIME, one command away. The superarc is derived from every arc, so
    # it is the right place to go when ONE session back is not enough — and a session that does not
    # know the object exists will never ask for it.
    _lead.append(f"history · `engram ask \"{_sa_mod.page_name(project)}\"` — the project across "
                 f"sessions (what is owed, what was deliberately not done)\n")

    # WHAT IS OWED ACROSS SESSIONS, which the arc above cannot answer. Printed only when
    # the superarc has something to say, so a project with no arcs prints no heading at all.
    # the arc's own `next` is already the lead block — never repeat it here.
    _next_shown = next((l[len("next · "):] for l in arc_lines if l.startswith("next · ")), "")
    _owed = _owed_across_sessions(root, project, skip=_next_shown)
    if _owed:
        _lead.append(f"## ⏳ OWED · `{project}`")
        _lead.extend(_owed)
        _lead.append("")

    from engram import logs as _logs_read
    _sw = _logs_read.recent_swallowed(hours=24)
    if _sw:
        _errs = [s for s in _sw if s["level"] == "ERROR"]
        out.append(f"🩺 swallowed in the last 24h: **{len(_sw)}** "
                   f"({len(_errs)} ERROR) · `engram doctor`")
        for s in _errs[:3]:
            _raised = f"{s['exc_type']}: " if s["exc_type"] else ""          # no exception, no type to print
            out.append(f"   ⚠️ {s['logger']} — {_raised}{s['msg'][:88]}")
        out.append("")

    threads = _open_threads(store, project)
    if threads:
        _lead.append(f"## 🔁 MID-FLIGHT · `{project}`")
        for name, problem, why, age in threads:
            _lead.append(f"▸ {problem}" + (f"  ·  _{age}_" if age else ""))
            _lead.append(f"   ↳ *unresolved: {why}* — [[{name}]]")
        _lead.append("")


    # ══ SPLICE THE LEAD IN ══════════════════════════════════════════════════════════════════════
    # Everything above computed where it always did; this puts the three ACTIONABLE blocks (NEXT,
    # OWED, MID-FLIGHT) ahead of the coordination and health material, without moving their code.
    out[_anchor:_anchor] = _lead

    out.append(f"*{len(pages)} pages indexed · `engram ask \"<your question>\"` pulls any of them "
               f"(index-first: it reads the index, then only the pages it cites).*")
    out.append("*If the `engram_ask` tool is unavailable, the same pull is "
               "`engram ask \"<page>\" --from-advisor` — the flag is what records that the card "
               "earned the read.*")
    out.append(_compaction_frame(root, project, _hook))
    text = "\n".join(p for p in out if p is not None)
    print(text)
    from engram import telemetry  # record the injection COST (tokens the hook adds) for the ROI math
    telemetry.record(store, "session-start", {"project": project, "relevant": len(relevant),
                                              "injected_bytes": len(text.encode("utf-8")),
                                              # WHO, from WHICH fire, and what each section cost — so a
                                              # start that grows says what grew (it was reconstructed from transcripts).
                                              "session": _sid or "", "source": (_hook or {}).get("source") or "",
                                              "sections": _section_bytes(text)})
    return 0


def _section_bytes(text: str) -> dict[str, int]:
    """`{section: bytes}` of an injected text, split at its `## ` headings; `head` is everything before the
    first. Names drop backticked parts (project names) so a section adds up across projects; the values
    sum to the text.
    """
    import re as _re
    out: dict[str, int] = {}
    parts = _re.split(r"(?m)^(?=## )", text)
    for i, part in enumerate(parts):
        if i == 0 and not part.startswith("## "):
            name = "head"
        else:
            name = _re.sub(r"`[^`]*`", "", part.splitlines()[0][3:]).strip(" ·—-") or "untitled"
        out[name] = out.get(name, 0) + len(part.encode("utf-8"))
    return out


def _compaction_frame(root: Path, project: str, hook: dict) -> str | None:
    """The superarc frame plus the ask, but ONLY on the post-compaction `SessionStart` fire."""
    if (hook.get("source") or "").lower() != "compact":
        return None
    from engram import superarc as _superarc
    body = ""
    try:
        path = Path(root) / "pages" / f"{_superarc.page_name(project)}.md"
        if path.exists():
            # bounded — the head and what is owed in full, every other section a handle; never the whole page.
            body = _superarc.bounded_frame(path.read_text(encoding="utf-8"), path, project)
    except OSError as exc:        # noqa: BLE001 — the ask below matters more than the frame
        from engram import logs as _logs
        _logs.swallowed("arc", "reading the superarc after a compaction", exc)
    return ("\n---\n"
            f"# 🧠 Engram — the frame, after that context was compacted (`{project}`)\n\n"
            f"{body}\n"
            "---\n"
            "🚨 **Write this session's arc NOW.** The trace keeps every file and command; it keeps "
            "no REASON, and the reason is the half that cannot be recovered afterwards.\n\n"
            "    engram arc-so-far --did '<what this session is ACTUALLY about>' \\\n"
            "                      --next '<the one thing to do first, blocker first>' \\\n"
            "                      --priority high|low|deferred --priority-source stated|inferred\n\n"
            "Repeated calls UPDATE one page — it is keyed on the session, so saving again is free.")


def cmd_lint(root: Path) -> int:
    """Health-check the store. Only real ROT fails the exit code — a broken/dangling `[[link]]` (a
    reference to a page that doesn't exist) is a defect. An **orphan** (a page nothing links to) is a
    soft ADVISORY: it's expected for a new or lone page (nothing *can* link to it yet), so it surfaces
    but never fails `lint`. So is a link to a page that was RETIRED: the report says so, and it is no
    rot. Missing links stay hard — they're the rot Karpathy's lesson is about.
    """
    defects = Linter(Store(root)).run()
    hard = [d for d in defects if not d.advisory]      # the rule lives on the finding (one home)
    for d in defects:
        tag = "advisory" if d.advisory else "defect"
        print(f"{d.kind}: {d.page}" + (f" -> {d.detail}" if d.detail else "") + f"  [{tag}]")
    print(f"{len(hard)} defect(s), {len(defects) - len(hard)} advisory(ies)")
    return 1 if hard else 0


def cmd_seal(root: Path) -> int:
    """Seal every page: append a `verify` event recording its current content-hash."""
    store = Store(root)
    chain = Chain(store.log_path)
    n = 0
    for page in store.pages():
        chain.append("verify", page.name, page_hash(page))
        n += 1
    print(f"sealed {n} pages -> {chain.path}")
    return 0


def cmd_verify_chain(root: Path, against_anchor: bool = False) -> int:
    """Tamper-evidence check: recompute the whole hash chain. With `--against-anchor`, ALSO check the
    chains against the external Bitcoin-anchored roots — this catches a full malicious rewrite that
    plain hash-linkage cannot, because a rewrite relinks consistently but cannot reproduce the
    externally-committed heads.
    """
    store = Store(root)
    # EVERY chain, from the layout, one line each. This verified `store.log_path` alone
    # and printed `chain OK` over two unreadable sidechains: the command that exists to detect
    # tampering answered for a ninth of the record and read as the whole.
    from engram.chain import all_ok, verify_all
    report = verify_all(store)
    for r in report:
        if r["ok"] and not r["torn"]:
            print(f"  {r['name']:16} {r['events']:>7} events  OK")
        elif r["torn"]:
            where = ", ".join(f"{f}:{ln}" for f, ln in r["torn"][:3])
            print(f"  {r['name']:16} {r['events']:>7} events  TORN line(s) at {where}"
                  f"{' …' if len(r['torn']) > 3 else ''}" + ("" if r["ok"] else "  · linkage BROKEN"))
        elif r.get("missing"):
            print(f"  {r['name']:16}       — MISSING — the store's own records say this chain must exist")
        else:
            print(f"  {r['name']:16} {r['events']:>7} events  TAMPERED — hash linkage broken")
    if not all_ok(report):
        print(f"chain FAULT — {sum(1 for r in report if not (r['ok'] and not r['torn']))} of "
              f"{len(report)} chain(s) not clean (see above)")
        return 1
    if against_anchor:
        from engram.anchor import verify_against_anchor
        if not verify_against_anchor(store):
            print("chain TAMPERED — a full rewrite: the anchored root's heads are gone from the chains")
            return 1
        print("chain OK (hash-linked + consistent with the anchored roots)")
        return 0
    print(f"chain OK — {len(report)} chain(s), {sum(r['events'] for r in report)} events, hash-linked")
    return 0


def cmd_repair(root: Path, dry_run: bool = False) -> int:
    """`engram repair` — quarantine torn chain tails and unreadable pages, sealing the fact."""
    from engram import repair as _repair
    store = Store(root)
    actions = _repair.plan(store)
    if not actions:
        print("repair: nothing to do — every chain is whole and every page is readable")
        return 0
    for a in actions:
        print(_repair.describe(a, dry=dry_run))
    if dry_run:
        print(f"repair: DRY RUN — {len(actions)} action(s) planned, no byte changed")
        return 0
    refused = _repair.apply(store, actions)
    done = len(actions) - refused
    print(f"repair: {done} action(s) applied, {refused} refused"
          + (" — run `engram verify-chain`" if done else ""))
    return 1 if refused else 0


def _real_attestations(store: Store) -> set[tuple[str, str]]:
    """(page, content_hash) pairs carrying a REAL attestation — a `method` above `inferred-self`, bound to
    that exact content. The daemon's `verify` SNAPSHOTS are on the log, not here, so they never back a
    `verified:` claim: without this split a planted `verified:` was backed after one daemon tick.
    """
    events = Chain(store.chain_path("attest")).events()
    refuted = {(e.page, e.content_hash) for e in events if e.kind == "refute"}
    from engram import attest as _attest
    _kind_of = _attest.kind_reader(store.root)
    real: set[tuple[str, str]] = set()
    for ev in events:
        if ev.kind != "attest" or (ev.page, ev.content_hash) in refuted:
            continue                                    # skip refute rows + auto-runner-revoked attestations
        # ONE decoder — the format is owned by `engram/attest.py`, never re-split here.
        a = _attest.decode(ev.content_hash)
        if a.page_hash and _attest.weight(a, lambda _p=ev.page: _kind_of(_p)) >= 2:
            real.add((ev.page, a.page_hash))
    return real


def _registry_claim_ids() -> set[str]:
    """The claim-ids a `tested` attestation may point at — the ids in the falsifier registry."""
    try:
        repo = Path(__file__).resolve().parents[1]
        if str(repo) not in sys.path:
            sys.path.insert(0, str(repo))
        from tests.falsifiers import FALSIFIERS
        return {f.id for f in FALSIFIERS}
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("cli", "registry claim ids", exc, advisory=True)
        return set()


def _commit_resolves(sha: str) -> bool:
    """Does this commit still exist in this repository?"""
    import subprocess
    if not sha or not all(c in "0123456789abcdef" for c in sha.lower()):
        return False
    try:
        return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"],
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False                                  # no git, no repo -> the pointer cannot be trusted


def _commit_reverted(sha: str) -> bool:
    """Has a later commit REVERTED this one? That is the decay trigger."""
    import subprocess
    if not sha:
        return False
    try:
        out = subprocess.run(["git", "log", "--format=%H", f"--grep=This reverts commit {sha}"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        return bool(out.returncode == 0 and out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def _evidence_resolves(method: str, evidence: str | None) -> bool:
    """A byte-authority attestation is refused unless its evidence pointer resolves: nothing load-bearing
    may rest on a claim nobody checked. The weaker methods carry no pointer, so they always resolve.
    """
    if method not in _EVIDENCED_METHODS:
        return True
    if not evidence:
        return False
    if method == "tested":
        return evidence in _registry_claim_ids()
    if evidence.startswith("commit:"):
        return _commit_resolves(evidence[len("commit:"):])
    path, _, line = evidence.rpartition(":")
    if not path or not line.isdigit():
        return False
    f = Path(path)
    if not f.is_file():
        return False
    n_lines = sum(1 for _ in f.open(encoding="utf-8", errors="ignore"))
    return 1 <= int(line) <= n_lines


def _source_line_hash(evidence: str) -> str:
    """The content-hash of the exact source LINE an attestation cites by `file:line`, recorded at attest
    time so the auto-runner can detect when that source moves and mark the page `stale`. Empty if
    unreadable — evidence already resolved at attest time, so this is belt-and-braces.
    """
    path, _, line = evidence.rpartition(":")
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        return content_hash(lines[int(line) - 1])
    except (OSError, ValueError, IndexError):
        return ""


def cmd_attest(root: Path, page: str | None = None, method: str | None = None,
               evidence: str | None = None) -> int:
    """Attest a page (create), or CHECK for unbacked `verified:` claims — confabulations."""
    store = Store(root)
    if page is not None:                                       # create an attestation
        if method not in ATTEST_METHODS:
            print(f"unknown method {method!r}; choose {'/'.join(ATTEST_METHODS)}")
            return 2
        if not _evidence_resolves(method, evidence):
            want = ("a resolving `file:line` or `commit:<sha>`" if method == "traced"
                    else "a falsifier-registry claim-id")
            print(f"unresolved evidence for {method}: {evidence!r} — a {method} attestation needs "
                  f"{want}; nothing sealed")
            return 2
        p = store.page_named(page)                     # one file read, never a store walk, for the page it seals
        if p is None:
            print(f"no such page: {page}")
            return 2
        from engram import attest as _attest
        payload = _attest.encode(method, evidence or "", page_hash(p))
        if method == "traced":                                     # record the cited source (claim 6)
            payload = _attest.encode(method, evidence or "", page_hash(p),
                                     _source_line_hash(evidence))
        Chain(store.chain_path("attest")).append("attest", page, payload)
        print(f"attested {page} [{method}]")
        return 0
    real = _real_attestations(store)
    pages = store.pages()
    # `stale` — the page WAS attested but the content moved off it (or the attestation was refuted); it
    # still looks trusted, so it is the re-verification backlog (derived state).
    stale = [p.name for p in pages if p.verified == "stale"]
    # `unbacked` — a LEGACY frontmatter `verified:` claim with no real attestation for current content
    # (the migration confab; a snapshot never backs it). Stale pages are reported above, not here.
    unbacked = [p.name for p in pages
                if p.verified_claim and p.verified != "stale" and (p.name, page_hash(p)) not in real]
    for name in stale:
        print(f"stale: {name} (was attested; content moved — needs re-verification)")
    for name in unbacked:
        print(f"unbacked: {name} (verified claim with no attestation for current content)")
    print(f"{len(stale)} stale, {len(unbacked)} unbacked verified-claim(s)")
    return 1 if (stale or unbacked) else 0


def cmd_session_open(root: Path, sid: str | None, project: str | None, at: str | None) -> int:
    """Mint this session's CANONICAL id and seal WHO OWNS IT."""
    from engram.advise import adapters
    ad = adapters.get()
    hook: dict = {}
    if sid is None or project is None:  # hook mode — read the CC payload only when not given
        hook = _hook_stdin()
    host = sid or ad.host_session_id(hook)
    minted = session.ensure(root, host, cwd=hook.get("cwd"), adapter=ad,
                            source=str(hook.get("source") or ""), project=project, at=at)
    if not minted:
        # 🚨 a hookless open used to fall back to the literal `unknown` and MINT a real session aliased
        # by it. Refused, out loud; the door has counted it (`identity-degraded`). A SessionStart hook may never
        # break the session, so the exit stays 0.
        print("session-open: the hook payload named no session (or the session chain was busy) — nothing minted",
              file=sys.stderr)
        return 0
    transcript = hook.get("transcript_path")
    if transcript:
        from engram import trace as _trace
        try:
            if _trace.position(transcript) is None:
                _trace.set_position(transcript, adapters.get().complete_end(transcript, 0)
                                    if Path(transcript).exists() else 0)
        except OSError as exc:
            from engram import logs as _logs
            _logs.swallowed("session", "recording where a session begins in its transcript", exc)
    project_now = session.project_for_session(root, minted)
    # The terminal's own id is not on this line: the session's record keeps it as its alias, and
    # no reader of the line used it — 44 of its 101 characters, at every start and after every compaction.
    banner = f"session-open {minted} [{project_now}]"
    if hook and str(hook.get("source") or "") == "compact":
        # The context this session was told things in is gone: the arc ask's whole forms are said once more.
        from engram import arc as _arc_told
        _arc_told.forget_told(root, minted)
    if hook and project_now == _projects.UNASSIGNED and str(hook.get("source") or "") != "compact":
        where = str(hook.get("cwd") or Path.cwd())
        known = ", ".join(n for n in _projects.known(root) if n != _projects.UNASSIGNED) or "none registered yet"
        fix = f"engram project assign {minted} <project>"
        user = (f"engram: this session ({minted[:8]}) has NO PROJECT. It started in {where}, which is not a "
                f"project — engram names a project after a git repo or the folder it sits in, and never after your "
                f"home folder, / or a temporary directory. If you meant to work on a project, start the session in "
                f"its folder, or assign this one: {fix}  (known projects: {known})")
        model = (f"{banner}\n⚠️ engram: this session has NO PROJECT (`{_projects.UNASSIGNED}`) — it started in "
                 f"`{where}`, which is not a project (a home folder, / or a temporary directory). Say this to the "
                 f"user in your first reply, naming that folder, so a wrong start is caught now: they can restart in "
                 f"the project's folder, or run `{fix}` (known projects: {known}).")
        print(ad.emit_alert(user, model, "SessionStart"))
        return 0
    print(banner)
    return 0


def _contexts_learned(root: Path, sid: str) -> int:
    """How many contexts this session added: the accretion number."""
    try:
        from engram import context as _context
        from engram.chain import Chain
        from engram.store import Store
        opened = next((e.ts for e in Chain(Store(root).chain_path("session")).events()
                       if e.kind == "session-open" and e.page == sid), None)
        if not opened:
            return 0
        return sum(1 for c in _context.all_contexts(root)
                   for i in c.interpretations if i.at and i.at >= opened[:19].replace(" ", "T"))
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("cli", "counting interpretations since session open", exc)
        return 0


def _flush_sync_before_shutdown(root: Path) -> None:
    """Get this session's work onto the transport NOW, not within `sync_poll_interval`."""
    try:
        from engram import control
        if control.call(root, "sync-now") is not None:
            return                                  # the daemon has it
        from engram.sync import auto
        auto.sync_if_changed(root, auto.State())    # no daemon: this is the last chance
    except Exception as exc:                        # noqa: BLE001 — a teardown hook never raises
        from engram import logs as _logs
        _logs.swallowed("sync", "flushing at session end", exc)


def cmd_session_end(root: Path, sid: str | None = None, transcript: str | None = None,
                    project: str | None = None, at: str | None = None) -> int:
    """SessionEnd hook: seal the close boundary AND auto-digest the transcript into a durable page."""
    hook: dict = {}
    if sid is None or transcript is None or project is None:
        hook = _hook_stdin()
        transcript = transcript or hook.get("transcript_path")
    from engram import endings as _endings
    host, sid = _endings.session_for(Chain(Store(root).chain_path("session")), hook, sid)
    if not sid:
        # the third copy of the `"unknown"` fallback. A close that names no session
        # would digest the shared bucket into a page asserting a record it does not hold.
        print(f"session-end: no session was opened under host id {host or '(none)'} — nothing closed", file=sys.stderr)
        return 0
    return end_session(root, sid, transcript, project=project, at=at)


def end_session(root: Path, sid: str, transcript: str | None = None, *, project: str | None = None,
                at: str | None = None) -> int:
    """THE SESSION TEARDOWN for a session ALREADY RESOLVED — what `session-end` does once it knows the id.
    🔑 The daemon's drain (`endings.drain`) calls this with the id a request's OWN alias resolved, never
    through the door, so it can never close a session found by the caller's ancestry.
    """
    # 🚨 the transcript page is THIS SESSION's, filed under the project its open sealed, never the
    # directory `SessionEnd` fired from. A session no open sealed a project for (pre-door) is `unassigned`: the one
    # reserved name for "no project" — this read `project or "unknown"` at the page write, a second name for it.
    project = project or session.project_for_session(root, sid) or _projects.UNASSIGNED
    from datetime import datetime
    _ts = at or datetime.now().isoformat()
    _learned = _contexts_learned(root, sid)
    if transcript:
        _capture_at_close(root, sid, transcript)    # the session's own tail, before its page
    _events, _digest_failed, _page = _end_conversation(root, sid, project, _ts, nothing_is_failure=False)
    if _page is not None:
        print(f"session-end {sid} [{project}] — transcript page {_page.stem}")

    from engram import digest as digest_mod
    _digest_state = "NOT written — the page write failed" if _digest_failed else "page written from our own trace"
    _note = f"session-end {sid} [{project}]"

    _flush_sync_before_shutdown(root)

    from engram import diagnostic as _diag
    print(_diag.session_end_line(
        root, events=_events, contexts_learned=_learned, digest=_digest_state,
        failure=("the transcript page could not be written" if _digest_failed else "")))
    print(_note)
    return 0


def _end_conversation(root: Path, sid: str, project: str, _ts: str, *,
                      nothing_is_failure: bool) -> "tuple[int, bool, Path | None]":
    """"""
    _members = session.chain_of(Chain(Store(root).chain_path("session")), sid)

    try:
        from engram import work as _work
        _wc = Chain(Store(root).chain_path("work"))
        for _m in _members:
            for _sub in _work.held_by(_wc, _m):
                _wc.append("work-release", _sub, _m, _ts)
    except Exception as exc:                      # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("work", "releasing this session's claims at close", exc)

    from engram import queue as _queue, trace as _trace
    _events = sum(1 for _m in _members for _row in _trace.rows(_m))   # counted BEFORE the delete below, or it reports 0 forever
    try:
        for _m in _members:
            _queue.correct(_m)
        _queue.maintain(root)
    except Exception as exc:                      # a hook may never fail the user's teardown
        from engram import logs as _logs
        _logs.swallowed("queue", "correcting at session end", exc)
    try:
        _queue.retire_unenrichable(root)
    except Exception as exc:                      # a hook may never fail the user's teardown
        from engram import logs as _logs
        _logs.swallowed("queue", "retiring unenrichable records at session end", exc, advisory=False)
    _digest_failed, _page = False, None
    try:
        from engram import digest as _digest_mod
        # session-end renders OUR OWN live trace, so the route is `capture`. Whether
        # that earns `live` is DERIVED, not assumed — a trace the hooks never filled is stamped
        # `empty`, which is how three pages came to claim `live` over 0 bytes of content.
        _page = _digest_mod.page_from_trace(root, sid, project, route="capture")
    except Exception as exc:                      # a hook may never fail the user's teardown
        _digest_failed = True
        from engram import logs as _logs
        _logs.swallowed("digest", "writing the transcript page", exc)
    _keep = _digest_failed or (_page is None and nothing_is_failure)
    if not _keep:
        _close_arcs(root, _members, _ts)             # the arc's last refresh, while its trace still exists
        for _m in _members:
            _trace.delete(_m)

    if not _keep:
        _sc = Chain(Store(root).chain_path("session"))
        for _m in _members:
            # ONCE per session, checked inside the chain's lock: a second end, or a crash-door
            # recovery racing a clean end, adds nothing. *Closed because it continued* is NOT
            # written — the `session-continues` link already says it.
            _sc.append_unless("session-close", _m, "", _ts,
                              present=lambda evs, _m=_m: any(
                                  ev.kind == "session-close" and ev.page == _m for ev in evs))
    return _events, _digest_failed, _page


def _close_arcs(root: Path, members, closing_at: str) -> None:
    """Each closing member's arc is refreshed ONE last time, with `ended` = the close stamp about to be
    sealed. Only a session that already has an arc gets one (the close owes none by itself).
    """
    from engram import arc as _arc
    for _m in members:
        try:
            project = session.project_for_session(root, _m)
            if project and _arc.page_of(root, project, _m) is not None:
                _arc.write(root, _m, project, derived=_arc.derive(root, _m, project, closing_at=closing_at))
        except Exception as exc:                  # noqa: BLE001 — a hook may never fail the user's teardown
            from engram import logs as _logs
            _logs.swallowed("arc", "refreshing the arc at the session close", exc)


def cmd_digest_session(root: Path, sid: str, project: str | None) -> int:
    """Render ONE session's discussion page from OUR TRACE — the single mechanic."""
    from engram import digest as _digest_mod
    # 🚨 the page is THAT session's, under the project its open sealed. This child is spawned by
    # ANOTHER session's catchup, in that hook's cwd, so the cwd here names whoever ran catchup — never this session.
    # A session no open sealed a project for (pre-door) is `unassigned`, as at `session-end`.
    project = project or session.project_for_session(root, sid) or _projects.UNASSIGNED
    from datetime import datetime
    _events, failed, page = _end_conversation(root, sid, project, datetime.now().isoformat(),
                                              nothing_is_failure=True)
    if failed:
        print(f"digest-session: the page write FAILED for {sid[:12]} [{project}] — its traces are kept for the "
              f"next catchup", file=sys.stderr)
        return 1
    if page is None:
        print(f"digest-session: nothing to render for {sid[:12]} [{project}] — its traces are kept, and it stays open")
        return 0
    print(f"digested -> {page}")
    return 0


def _spawn_digest_from_trace(root: Path, sid: str) -> None:
    """Background-render one missed session's page FROM ITS TRACE — the one mechanic."""
    import subprocess
    from engram import portable as _portable_io
    _portable_io.popen_detached(
        [sys.executable, "-m", "engram.cli", "--store", str(root),
         "digest-session", "--id", sid],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _page_has_turns(page: Path) -> bool:
    """Does this discussion page actually CARRY the session, or is it a shell?"""
    try:
        from engram import frames as _frames
        # streamed, and it stops at the first turn — a page is captured iff the parser finds one.
        with page.open(encoding="utf-8") as fh:
            return any(_frames._TURN.match(line) for line in _frames.page_lines(fh))
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("catchup", f"reading {page.name}", exc)
        return False


#: Stamped on a page whose vendor transcript is gone. The page keeps its identity and its chain seal;
#: it stops claiming a record it does not hold.
UNRECOVERABLE_NOTE = (
    "\n\n> ⚠️ **UNRECOVERABLE.** This session was captured while `engram capture` was not wired, so "
    "only the event boundaries were recorded — no turn text, no tool output. The terminal's own "
    "transcript has since been rotated away, so the content cannot be restored. This page is kept "
    "for its identity and its place on the chain, and it is NOT framing material.\n")


def _fill_trace_from_events(session_id: str, events: list) -> int:
    """Append a vendor transcript's events to OUR trace — the ONE translator step (vendor format in, our
    format out), shared by `repair_empty_page` and the catch-up of a pageless session with no trace.
    Returns the events appended.
    """
    from engram import trace as _trace
    for e in events:
        payload = e.get("payload") or {}
        _trace.append_turn(session_id, e.get("event") or "user", payload.get("text", ""),
                           **{k: v for k, v in payload.items() if k != "text"})
    return len(events)


def _fill_trace_from_transcript(root: Path, rec, chain) -> int:
    """A session that is over, with no page and no trace: fill its trace from the host transcript, when one
    exists and its alias is its own (a transcript shared by several sessions would land whole on each).
    Returns the events appended.
    """
    if not rec.alias or sum(1 for s in session.sessions_from(chain) if s.alias == rec.alias) != 1:
        return 0
    try:
        from engram.advise import adapters as _adapters
        from engram.advise.adapters import events_from_transcript
        vendor = _adapters.get().transcript_for(rec.alias)
        if not vendor:
            return 0
        return _fill_trace_from_events(rec.id, events_from_transcript(Path(vendor)))
    except Exception as exc:                      # noqa: BLE001 — one bad file may not stop the catch-up
        from engram import logs as _logs
        _logs.swallowed("catchup", f"filling {rec.id[:8]}'s trace from its transcript", exc, advisory=False)
        return 0


def repair_empty_page(root: Path, session_id: str, project: str, vendor: Path) -> bool:
    """Refill an empty page's session from the vendor transcript, or MARK it unrecoverable."""
    from engram import trace as _trace, digest as _digest
    from engram.store import Store
    _before = {q.name for q in Store(root).pages_dir.glob("discussion-*.md")
               if f"session: {session_id}" in _paths.read_head(q, 400)}
    events = []
    if vendor and Path(vendor).exists():
        try:
            from engram.advise.adapters import events_from_transcript
            events = events_from_transcript(Path(vendor))
        except Exception as exc:                  # noqa: BLE001 — one bad file may not stop a sweep
            from engram import logs as _logs
            _logs.swallowed("catchup", f"reading vendor transcript for {session_id[:8]}", exc)
            events = []
    if not events:
        # ── Honest, not silent. The page stops claiming a record it does not hold. ────────────────
        store = Store(root)
        page = next((q for q in store.pages_dir.glob("discussion-*.md")
                     if f"session: {session_id}" in _paths.read_head(q, 400)), None)
        if page is not None and "UNRECOVERABLE" not in page.read_text(errors="replace"):
            _pending.write_page(page, page.read_text(encoding="utf-8") + UNRECOVERABLE_NOTE, credentials=_pending.WRITER)
        if page is not None and not _page_has_turns(page):
            text = page.read_text(encoding="utf-8")
            fixed = "\n".join(("fidelity: empty" if l.startswith("fidelity:") else l)
                               for l in text.splitlines())
            if fixed != text:
                _pending.write_page(page, fixed + ("\n" if text.endswith("\n") else ""), credentials=_pending.WRITER)
        return False
    _fill_trace_from_events(session_id, events)
    page = _digest.page_from_trace(root, session_id, project, route="import")
    if page is None:
        return False
    for stale in _before - {page.name}:
        (Store(root).pages_dir / stale).unlink(missing_ok=True)
    return True


def cmd_session_catchup(root: Path, transcript: str | None = None, cap: int = 3) -> int:
    """SessionStart: digest recent transcripts a crashed SessionEnd MISSED — so capture survives a
    crash/kill, not just a clean exit. Makes "mandatory" actually true: killed sessions skip SessionEnd,
    and this is the sweep that answers it.
    """
    hook = {} if transcript else _hook_stdin()
    from engram import trace as _trace
    chain = Chain(Store(root).chain_path("session"))
    known = {x.id: x for x in session.sessions_from(chain)}
    # as a HOOK, through the door (it may be the first of `SessionStart`'s concurrent hooks to
    # arrive); by hand (`--transcript`), a person at a CLI, resolved by ancestry and never minted.
    live = _hook_session(root, hook) if not transcript else session.current(root)
    # *captured* has ONE home. A page a CHECKPOINT rendered is not a capture: a session that died after
    # one still has a tail only its trace holds, and skipping it here left that session unrecovered.
    from engram import digest as _digest_captured
    have = _digest_captured.captured_sessions(Store(root))
    from engram import quality as _quality
    _cut = time.time() - _quality.SHELL_TRIAGE_GRACE_S
    _triaged = 0
    for _f in sorted((Store(root).pages_dir).glob("discussion-*.md")):
        if _triaged >= cap:
            break
        try:
            if _f.stat().st_mtime > _cut or not _quality.is_empty_shell(_f):
                continue
        except OSError:
            continue                       # silent-ok: an unreadable page is `doctor`'s store check
        _head = _paths.read_head(_f, 400)
        _m = re.search(r"^session:\s*(\S+)", _head, re.M)
        _pm = re.search(r"^projects:\s*\[?([^,\]\n]+)", _head, re.M)
        if not _m:
            continue
        # The page's own `projects:` first (it is that page being rebuilt); else ITS session's sealed project
        # — never `"unknown"`, a second name for `unassigned`, which is what a session with neither is.
        repair_empty_page(root, _m.group(1), (_pm.group(1).strip() if _pm else
                                              session.project_for_session(root, _m.group(1)) or _projects.UNASSIGNED),
                          vendor=Path(transcript) if transcript else Path("/nonexistent"))
        _triaged += 1
    if _triaged:
        print(f"session-catchup: triaged {_triaged} empty page(s) — see `engram doctor`")

    n = catch_up_sessions(root, live, cap)
    if n:       # a non-event is not told: 116 of 117 of these lines said "0 missed session(s)"
        print(f"session-catchup: {n} missed session(s) queued for digest [{session.project_for_session(root, live)}]")
    return 0


#: what counts as a REAL prompt for the prompt-log backfill: long enough to say something, never a command.
BACKFILL_MIN_PROMPT_CHARS = 15


def backfill_prompts_plan(root: Path) -> "tuple[dict, dict, dict]":
    """What `engram backfill-prompts` would write, and why — `(todo, projects, real)`, each keyed by the
    terminal's id.
    """
    import collections
    from engram import digest as _digest
    from engram.advise import adapters as _adapters
    store = Store(root)
    chain = Chain(store.chain_path("session"))
    paged = set(_digest.captured_sessions(store))
    alias = {s.id: s.alias for s in session.sessions_from(chain) if s.alias}
    paged |= {alias[i] for i in list(paged) if i in alias}
    prefixes = {tok for p in store.pages_dir.glob("discussion-*.md") for tok in p.stem.split("-")
                if len(tok) == 8 and all(c in "0123456789abcdef" for c in tok)}
    real: dict = collections.defaultdict(list)
    projects: dict = {}
    adapter = _adapters.get()
    for row in adapter.prompt_history():                            # the vendor's log, read through the adapter
        t = row["text"]
        if len(t) < BACKFILL_MIN_PROMPT_CHARS or t.startswith("/") or t == "status":
            continue
        real[row["session"]].append(row)
        projects.setdefault(row["session"], row["project"] or _projects.UNASSIGNED)
    todo = {sid: rows for sid, rows in real.items()
            if len(rows) >= 2 and sid not in paged and sid[:8] not in prefixes
            and not adapter.transcript_for(sid)}     # amended: a surviving transcript is the full route's
    return todo, projects, dict(real)


def cmd_backfill_prompts(root: Path, apply: bool = False) -> int:
    """`engram backfill-prompts [--apply]` — page every session no page holds from your own prompts."""
    import collections
    from engram import digest as _digest
    todo, projects, _real = backfill_prompts_plan(root)
    per = collections.Counter(projects[sid] for sid in todo)
    verb = "writing" if apply else "would write"
    print(f"backfill-prompts: {verb} {len(todo)} prompts-only page(s) · "
          f"{sum(len(r) for r in todo.values()):,} prompts" + ("" if apply else "  (dry run — pass --apply)"))
    for proj, n in per.most_common():
        print(f"   {proj:24} {n}")
    if not apply:
        return 0
    written = 0
    for sid, rows in sorted(todo.items(), key=lambda kv: kv[1][0]["at"]):
        events = [{"event": "user", "at": r["at"], "payload": {"text": r["text"]}} for r in rows]
        try:
            if _digest.render_session_page(root, sid, projects[sid], events, fidelity="prompts-only",
                                           start=rows[0]["at"]) is not None:
                written += 1
        except Exception as exc:                  # noqa: BLE001 — one bad session may not stop the backfill; it is SAID
            from engram import logs as _logs
            _logs.swallowed("backfill", f"paging {sid[:8]} from the prompt log", exc, advisory=False)
    print(f"backfill-prompts: wrote {written} of {len(todo)}")
    return 0 if written == len(todo) else 1


def catch_up_sessions(root: Path, live: "str | None", cap: int, *, spawn=None) -> int:
    """Page every session that is OVER and has no page naming it, newest first, up to `cap`. Returns how
    many.
    """
    from engram import digest as _digest_captured, trace as _trace
    chain = Chain(Store(root).chain_path("session"))
    known = {x.id: x for x in session.sessions_from(chain)}
    have = _digest_captured.captured_sessions(Store(root))
    _continued = session.heads_of(chain)
    spawn = spawn or (lambda sid: _spawn_digest_from_trace(root, sid))
    n = 0
    for sid, rec in sorted(known.items(), key=lambda kv: kv[1].start or "", reverse=True):
        if n >= cap:
            break
        if sid == live or sid in have or sid in _continued or not session.is_over(root, rec):
            continue                      # live, already captured, or still running — not a miss
        held = _trace.path_for(sid).exists()
        if not (held and _trace._has_turns(_trace.path_for(sid))):
            # no turn in our trace — its own Claude transcript may still hold the session
            if held or not _fill_trace_from_transcript(root, rec, chain):
                continue                  # nothing was said, or nothing survives: no page from here
        spawn(sid)
        n += 1
    return n


def _has_had_a_turn(root: Path, sid: str) -> bool:
    """Has this session said or done anything yet? Its trace holds a turn, read to the first one only."""
    from engram import trace as _trace
    rec = session.record_of(Chain(Store(root).chain_path("session")), sid)
    ids = {sid, getattr(rec, "alias", "") or ""} - {""}
    return any(p.exists() and _trace._has_turns(p) for p in (_trace.path_for(i) for i in ids))


def _active_claims(root: Path) -> list:
    """The live work claims, each under the session that holds it NOW: the ONE home for the question."""
    return work.active_claims(Chain(Store(root).chain_path("work")), _open_sessions(root),
                              session.heads_of(Chain(Store(root).chain_path("session"))))


def _open_sessions(root: Path) -> dict[str, str]:
    """`{session_id: project}` for every session that is **actually working** — the ledger's gate."""
    return session.live(root)                    # the rule lives with the sessions it describes


def _presumed_dead_sessions(root: Path) -> dict[str, str]:
    """The sessions `_open_sessions` excluded — so a surface can NAME them instead of hiding them."""
    ss = session.sessions_from(Chain(Store(root).chain_path("session")))
    _live, dead = session.split_by_liveness(root, [s for s in ss if s.end is None])
    return dead


def cmd_capture(root: Path) -> int:
    """RECORD ONE TURN OF THE SESSION, whole. The hook that makes it true that the hooks ARE the
    transcript.
    """
    try:
        from engram import trace as _trace
        hook = _hook_stdin()

        import threading as _threading
        _done: list[bool] = []
        _resolved: list[str] = []                  # the worker's door answer, for the escape path below
        from engram import handover as _handover
        _cap = _handover.new_id()                  # this capture's id — its turn's key, and its request's name

        def _record_the_turn() -> None:
            try:
                _capture_one_turn(root, hook, _trace, _resolved, cap=_cap)
            except Exception as exc:               # noqa: BLE001 — a hook may never break the session
                from engram import logs as _logs
                _logs.swallowed("capture", "recording a turn", exc)
            _done.append(True)                     # FAILED is not TIMED OUT: both are "done waiting"

        _worker = _threading.Thread(target=_record_the_turn, daemon=True, name="engram-capture")
        _worker.start()
        _worker.join(CAPTURE_BUDGET_S)
        if not _done:
            # 🔑 GIVING UP IS A HAND-OVER, NEVER A DROP. A prompt and a tool call exist only in this payload;
            # the daemon's fast lane writes the turn from the request (`handover.drain`), once, within a cycle.
            from engram.advise import adapters as _adapters
            _host = _adapters.get().host_session_id(hook)
            _handed = _handover.write_request(root, hook, cap=_cap, sid=_resolved[0] if _resolved else "",
                                              host_session=_host)
            # 🔑 Safe to record HERE only because `telemetry.record` gives its lock up:
            # before that, the escape hatch took the very lock it was escaping.
            from engram import telemetry as _telemetry
            from engram.store import Store as _Store
            _telemetry.record_degraded(_Store(root), CAPTURE_DEGRADED_EVENT,
                                       session=_resolved[0] if _resolved else "",
                                       host_session=_host,
                                       budget_s=CAPTURE_BUDGET_S,
                                       why=hook.get("hook_event_name") or "unknown-event",
                                       handed_over=bool(_handed))
        return 0
    except Exception as exc:                       # noqa: BLE001 — a hook may never break the session
        from engram import logs as _logs
        _logs.swallowed("capture", "recording a turn", exc)
    return 0


def _capture_at_close(root: Path, sid: str, transcript: str) -> None:
    """Capture the session's transcript tail AT ITS CLOSE, before its page is rendered from the trace."""
    import threading as _threading
    _done: list[bool] = []

    def _work() -> None:
        try:
            _capture_transcript_tail(root, sid, transcript)
        except Exception as exc:                   # noqa: BLE001 — a hook may never break the user's teardown
            from engram import logs as _logs
            _logs.swallowed("capture", "capturing a session's tail at its close", exc)
        _done.append(True)

    _worker = _threading.Thread(target=_work, daemon=True, name="engram-capture-at-close")
    _worker.start()
    _worker.join(CAPTURE_BUDGET_S)
    if not _done:
        from engram import telemetry as _telemetry
        from engram.store import Store as _Store
        _telemetry.record_degraded(_Store(root), CAPTURE_DEGRADED_EVENT, session=sid, budget_s=CAPTURE_BUDGET_S,
                                   why="SessionEnd")


def _capture_one_turn(root: Path, hook: dict, _trace, resolved: list | None = None, *,
                      cap: str = "", sid: str = "", handed_over: str = "") -> None:
    """The work `cmd_capture` runs UNDER its budget — extracted so the bound wraps ONE call."""
    try:
        event = hook.get("hook_event_name") or ""
        sid = sid or _hook_session(root, hook)
        if resolved is not None and sid:
            resolved.append(sid)
        if not sid:
            return
        from engram import handover as _handover
        _key = {"src": _handover.src_of(cap)} if cap else {}
        _late = {"handed_over": handed_over} if handed_over else {}

        if event == "UserPromptSubmit":
            _trace.append_turn(sid, _trace.USER, hook.get("prompt") or "", **_key, **_late)
        elif event in ("PostToolUse", "PreToolUse"):
            _trace.append_turn(
                sid, _trace.TOOL, "",
                tool=hook.get("tool_name") or "",
                phase="post" if event == "PostToolUse" else "pre",
                tool_use_id=hook.get("tool_use_id") or "",
                input=hook.get("tool_input") or {},
                output=hook.get("tool_response") if event == "PostToolUse" else None,
                **({} if hook.get("tool_use_id") else _key), **_late)
        elif event in ("Stop", "SubagentStop"):
            _said = _capture_transcript_tail(root, sid, hook.get("transcript_path"))
            # the lesson just VOICED is remembered here and handed back on the next tool call
            # (`cmd_advise`). `Stop` is the only moment those words arrive: there is no assistant hook.
            _lessons_mod.record(root, sid, _said)
    except Exception as exc:                       # noqa: BLE001 — a hook may never break the session
        from engram import logs as _logs
        _logs.swallowed("capture", "recording a turn", exc)


#: How many passes one `Stop` capture may make for captures that were refused its lock meanwhile.
CAPTURE_CATCHUP_PASSES = 5


def _capture_transcript_tail(root: Path, sid: str, transcript_path: str | None) -> list[str]:
    """Capture the transcript's new tail, ONE capture at a time, and catch up the ones refused meanwhile."""
    if not transcript_path or not Path(transcript_path).exists():
        return []
    from engram import trace as _trace
    said: list[str] = []
    for _ in range(CAPTURE_CATCHUP_PASSES):
        with _trace.holding(transcript_path) as mine:
            if not mine:
                _trace.mark_pending(transcript_path)
                return said
            _trace.take_pending(transcript_path)
            said += _capture_one_pass(root, sid, transcript_path)
        if not _trace.is_pending(transcript_path):
            break
    return said


def _capture_one_pass(root: Path, sid: str, transcript_path: str) -> list[str]:
    """Append the transcript's NEW assistant turns to `sid`'s trace, and harvest the new tool verdicts."""
    from engram import telemetry as _telemetry
    from engram import trace as _trace
    from engram.advise import adapters as _adapters
    from engram.store import Store as _Store
    adapter = _adapters.get()
    # Called UNDER `trace.holding(transcript_path)` — see `_capture_transcript_tail`.
    prior = _trace.position(transcript_path)
    size = Path(transcript_path).stat().st_size
    if prior is None:
        seeded = adapter.complete_end(transcript_path, 0)
        _trace.set_position(transcript_path, seeded)
        # a capture that skipped bytes is a MISS of that session's capture; the row names it, since a
        # non-zero count of these means some session's `SessionStart` never reached `session-open`.
        _telemetry.record_degraded(_Store(root), CAPTURE_SEEDED_EVENT, session=sid,
                                   reason="no-position", skipped_bytes=seeded)
        return []
    if prior > size:
        _telemetry.record_degraded(_Store(root), CAPTURE_SEEDED_EVENT, session=sid,
                                   reason="file-shorter", skipped_bytes=0, was=prior, size=size)
        prior = 0
    end = adapter.complete_end(transcript_path, prior)
    if end <= prior:
        return []
    from engram.advise.adapters import timed_messages_from_transcript
    opened = _conversation_open_utc(root, sid)
    said: list[tuple[str, str]] = []
    foreign: list[str] = []
    unstamped = 0
    # what the trace ALREADY holds, read before appending — a pass killed after its appends left
    # the old position, and its re-run appended the same turns again (148 twice on one page).
    known = _trace.recorded(sid)
    for at, role, text, src in timed_messages_from_transcript(Path(transcript_path), start=prior, end=end, src=True):
        if role != "assistant":
            continue
        if src and src in known.turns:
            continue
        when = _digest_utc(at)
        if when is None:
            unstamped += 1
        elif opened is not None and when < opened:
            foreign.append(at)
            continue
        said.append((text, src))
    for text, src in said:
        _trace.append_turn(sid, _trace.ASSISTANT, text, **({"src": src} if src else {}))
    if foreign or unstamped:
        _telemetry.record_degraded(_Store(root), CAPTURE_FOREIGN_EVENT, session=sid, turns=len(foreign),
                                   unstamped=unstamped, first=min(foreign) if foreign else "",
                                   last=max(foreign) if foreign else "")
    # the trace's id-sets are read HERE — under the lock, and only now that there is something new.
    _harvest_tool_outcomes(root, sid, transcript_path, known, prior, end)
    _trace.set_position(transcript_path, end)
    return [text for text, _src in said]


def _digest_utc(at: str):
    """A source or chain time as aware UTC — the parser the span rule uses (`digest._utc`), never a second
    one.
    """
    from engram import digest as _digest
    return _digest._utc(at) if at else None


def _conversation_open_utc(root: Path, sid: str):
    """When `sid`'s conversation opened (`session.conversation_open`), as UTC; `None` when unknown."""
    from engram.store import Store as _Store
    return _digest_utc(session.conversation_open(Chain(_Store(root).chain_path("session")), sid))


def _harvest_tool_outcomes(root: Path, sid: str, transcript_path: str | None,
                           known, prior: int, end: int) -> int:
    """Attach the vendor's own SUCCESS/FAILURE verdict to the tool calls we recorded."""
    if not transcript_path or not Path(transcript_path).exists():
        return 0
    from engram import telemetry as _telemetry
    from engram import trace as _trace
    from engram.store import Store as _Store
    seen = set(known.outcomes)
    recorded = set(known.tools)
    calls: dict = {}
    n = 0
    _start = max(0, prior - HARVEST_WINDOW_BYTES)
    _missed = 0
    _admits = advise_adapters.get(None).admits
    _model_spoke = advise_adapters.get(None).model_spoke
    _held: list = []

    def _rebuild_held() -> None:
        from engram import handover as _handover
        _waiting = _handover.waiting_calls(root)       # read BEFORE the record: a request leaves only after its write
        _now = _trace.recorded(sid).tools              # … and the record again, the daemon may have written since `known`
        for _tuid, _out in _held:
            if _tuid in recorded or _tuid in _now or _tuid in _waiting:
                continue
            _name, _input = calls[_tuid]
            _trace.append_turn(sid, _trace.TOOL, "", tool=_name, phase="post", tool_use_id=_tuid, input=_input,
                               output=_out, recovered=RECOVERED_AT_END_OF_TURN)
            recorded.add(_tuid)
        _held.clear()
    _opened = _conversation_open_utc(root, sid)     # a verdict said before the conversation is not its own
    with Path(transcript_path).open("rb") as _fh:
        if _start:
            _fh.seek(_start)                   # binary: a TextIOWrapper.seek takes only a tell() cookie
        _raw = _fh.read(max(0, end - _start))
    _off = _start
    for _bline in _raw.split(b"\n"):
        _new = _off >= prior
        _off += len(_bline) + 1
        line = _bline.decode("utf-8", errors="replace")
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not _admits(obj):
            continue                          # by TYPE — a vendor copy is not the conversation
        if _held and _model_spoke(obj):
            _rebuild_held()
        content = (obj.get("message") or obj).get("content")
        for b in (content if isinstance(content, list) else []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("id"):
                calls[b["id"]] = (b.get("name") or "", b.get("input") or {})
                continue
            if b.get("type") != "tool_result" or not _new:
                continue
            _when = _digest_utc(str(obj.get("timestamp") or ""))
            if _opened is not None and _when is not None and _when < _opened:
                continue                      # another conversation's verdict — counted by the turn pass
            tuid, verdict = b.get("tool_use_id"), b.get("is_error")
            if tuid and verdict is True and tuid not in recorded:
                if tuid in calls:
                    _name, _input = calls[tuid]
                    _trace.append_turn(sid, _trace.TOOL, "", tool=_name, phase="post",
                                       tool_use_id=tuid, input=_input, output=b.get("content"))
                    recorded.add(tuid)
                elif _start:
                    # The call fell OUTSIDE the window. The verdict below is still recorded — a miss
                    # costs the reconstructed call, never the knowledge that it failed.
                    _missed += 1
            elif tuid and tuid not in recorded and tuid in calls:
                _held.append((tuid, b.get("content")))
            if not tuid or verdict is None or tuid in seen:
                continue
            _trace.append(sid, "outcome", {"tool_use_id": tuid, "is_error": bool(verdict)})
            # the terminal's own verdict says this Bash call SUCCEEDED: confirm what it confirms, here,
            # because the `PostToolUse` hook never learns it.
            if verdict is False and calls.get(tuid, ("", {}))[0] == "Bash":
                _cmd = str((calls[tuid][1] or {}).get("command") or "").strip()
                if _cmd:
                    try:
                        _confirm_observed(root, sid, _cmd)
                    except Exception as exc:       # noqa: BLE001 — a confirmation may never break the capture
                        from engram import logs as _logs
                        _logs.swallowed("capture", "confirming an observed command", exc)
            seen.add(tuid)
            n += 1
    if _missed:
        # ⛔ COUNTED, never silent. This is the number the window is judged by: if it is
        # ever non-zero in normal operation, 256 KB is too small and the margin was wrong.
        _telemetry.record_degraded(_Store(root), HARVEST_MISS_EVENT, session=sid,
                                   missed=_missed, window_bytes=HARVEST_WINDOW_BYTES, start=_start)
    return n


def cmd_work_claim(root: Path, sid: str | None, project: str | None,
                   subsystem: str, claim: str, at: str | None) -> int:
    from datetime import datetime
    if sid is None or project is None:                 # hook mode — read the CC payload
        hook = _hook_stdin()
        from engram.advise import adapters as _adapters
        sid = sid or _adapters.get().host_session_id(hook)   # the adapter reads it
        _cwd_project = _project_of_hook(root, hook)
        project = project or ""
    sid = session.current(root, sid)
    if not sid:
        print("work-claim: no session — a claim with no owner cannot be attributed", flush=True)
        return 1
    if not project:
        project = session.project_for_session(root, sid) or locals().get("_cwd_project", "") or ""
    _chain = Chain(Store(root).chain_path("work"))
    _chain.append("work-claim", subsystem, work.encode_claim(sid, project, claim),
                  at or datetime.now().isoformat())
    print(f"work-claim {sid} [{project}] {subsystem}")

    try:
        _used = work.used_on(_chain, subsystem, exclude_session=sid)
        if _used:
            _top = sorted(_used.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            print("  📎 other sessions used here: "
                  + " · ".join(f"[[{pg}]] ({n} session{'s' if n > 1 else ''})" for pg, n in _top))
    except Exception as exc:                      # noqa: BLE001 — an advisory may never fail a claim
        from engram import logs as _logs
        _logs.swallowed("work", "surfacing co-use at claim time", exc)
    return 0


def _git_touched_paths(porcelain: str) -> list[str]:
    """The repo-relative paths in a `git status --porcelain` dump — what a worktree is actually touching.
    Handles renames (`R old -> new` ⇒ new) and quoted paths.
    """
    paths: set[str] = set()
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        p = line[3:]                                  # strip the 2 status chars + separating space
        if " -> " in p:                               # a rename: take the destination
            p = p.split(" -> ")[-1]
        paths.add(p.strip().strip('"'))
    return sorted(p for p in paths if p)


def cmd_work_auto(root: Path, sid: str | None, project: str | None, at: str | None,
                  cwd: str | None = None, hook: dict | None = None) -> int:
    """SYNC this session's work claims to what it is ACTUALLY touching, from a DECLARED SOURCE. A session
    declares its footprint without hand-naming each path — closing the 'forgot to claim' gap.
    IDEMPOTENT: it appends a `work-claim` only for a newly-touched path and a `work-release` for one no
    longer touched, so firing it on every file edit (a PostToolUse hook) writes nothing when the
    footprint is unchanged — safe to run often, no chain bloat.
    """
    from datetime import datetime
    hook = hook if hook is not None else (
        _hook_stdin() if (sid is None or project is None or cwd is None) else {})
    # 🚨 `work-auto` is one of `SessionStart`'s CONCURRENT hooks, and it used to resolve a session only
    # `session-open` could mint: 24 live work rows were stamped up to 1.32 s BEFORE their own session existed, under
    # the host's id (or the literal `unknown`). Through the door, whichever hook arrives first opens the session.
    sid = _hook_session(root, hook, sid)
    if not sid:
        print("work-auto: the hook payload named no session — no claim recorded", file=sys.stderr)
        return 0
    # a claim is recorded under the SESSION's project, as `work-claim` records it,
    # never the cwd's: a claim filed under the directory you stand in is invisible to the ledger looking at the session.
    # `""` (a pre-door session that sealed none) stays `""`: the cwd would be a guess about whose work this is.
    project = project or session.project_for_session(root, sid)
    base = str(cwd) if cwd else (hook.get("cwd") or str(Path.cwd()))
    fp = work.footprint(base, hook)
    touched = set(fp.paths)
    chain = Chain(Store(root).chain_path("work"))
    held = {wc.subsystem: wc.claim for wc in work.active_claims(chain, {sid: project})}  # this session's live claims
    mine = set(held)
    ts = at or datetime.now().isoformat()
    # at the session's opening nothing of its own has run: what `git status` shows was changed before it, and
    # is claimed as that. The ledger still holds it (another session sees it); it is not this session's modification.
    # The opening is the session's FIRST footprint read; a later session start (a compaction, a resume) is not one.
    at_open = (fp.source == "git" and (hook.get("hook_event_name") or "") == work.OPEN_EVENT
               and work.first_footprint_read(chain, sid))
    label = work.SOURCE_LABEL["git-open"] if at_open else work.SOURCE_LABEL.get(fp.source, f"auto ({fp.source})")
    for p in sorted(touched - mine):                                          # newly touching ⇒ claim
        chain.append("work-claim", p, work.encode_claim(sid, project, label), ts)
    if fp.source == "git" and not at_open and work.SOURCE_LABEL["git-open"] in held.values():
        wrote = work.written_path(base, hook)       # a file changed before the session and now WRITTEN by it is its work
        if wrote in touched and held.get(wrote) == work.SOURCE_LABEL["git-open"]:
            chain.append("work-claim", wrote, work.encode_claim(sid, project, work.SOURCE_LABEL["git"]), ts)
    if fp.source == "git":
        import subprocess as _sp
        _h = _sp.run(["git", "-C", base, "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if _h.returncode == 0:
            work.record_head(chain, sid, project, base, _h.stdout.strip(), ts)
    released = sorted(mine - touched) if fp.complete else []
    for p in released:                                                        # no longer touching ⇒ release
        chain.append("work-release", p, sid, ts)
    changed = bool(touched - mine) or bool(released)
    as_hook = bool(hook.get("hook_event_name"))
    if changed or not as_hook:
        print(f"work-auto {sid} [{project}] +{len(touched - mine)} -{len(released)} "
              f"(touching {len(touched)} · source {fp.source})")
    return 0


def cmd_work_release(root: Path, sid: str | None, subsystem: str, at: str | None) -> int:
    from datetime import datetime
    if sid is None:
        from engram.advise import adapters as _adapters
        sid = _adapters.get().host_session_id(_hook_stdin())
    sid = session.current(root, sid)              # never the host's id, never `"unknown"`
    if not sid:
        print("work-release: no session — a release with no owner cannot be attributed", flush=True)
        return 1
    Chain(Store(root).chain_path("work")).append(
        "work-release", subsystem, sid, at or datetime.now().isoformat())
    print(f"work-release {sid} {subsystem}")
    return 0


def cmd_work_list(root: Path, project: str | None) -> int:
    """Show live claims across parallel sessions, and FLAG contention (≥2 sessions, one subsystem)."""
    claims = _active_claims(root)
    if project is not None:
        claims = [c for c in claims if c.project == project]
    # through the one function — `work-list` flagged git claims from one shared checkout, which the
    # session-start card (rightly) did not.
    conts = [c for c in work.live_contention(root, claims) if project is None or c[0] == project]
    for c in sorted(claims, key=lambda w: (w.project, w.subsystem, w.session)):
        # a DECLARED verb is promoted, so an overlap can be read as "does this matter?".
        # Two readers do not collide; a reader and a blocker do. Prose renders unchanged.
        _v = work.claim_verb(c.claim)
        _tag = f"[{_v.upper()}] " if _v else ""
        _h = work.head_of(Chain(Store(root).chain_path("work")), c.session)
        _at = f" @{_h[:8]}" if _h else ""
        print(f"  {c.session}{_at} [{c.project}] {c.subsystem} — {_tag}{c.claim}")

    _claimed = {c.session for c in claims}
    _quiet = [(sid, proj) for sid, proj in sorted((_open_sessions(root) or {}).items())
              if sid not in _claimed and (project is None or proj == project)]
    if _quiet:
        print("👀 live, no claims yet (they have not said what they are touching):")
        for sid, proj in _quiet:
            print(f"  {sid} [{proj}]")

    import time as _time
    _dead = {sid: proj for sid, proj in sorted((_presumed_dead_sessions(root) or {}).items())
             if project is None or proj == project}
    if _dead:
        _all = work.active_claims(Chain(Store(root).chain_path("work")), _dead)
        _held = {}
        for c in _all:
            _held.setdefault(c.session, []).append(c.subsystem)
        _window_h = session.presumed_dead_after_s(root) / 3600
        print(f"🪦 presumed dead (no activity for over {_window_h:.0f}h, or {session.OWNER_GONE} — open on the "
              f"chain, not working; the chain is NOT edited, only this view presumes):")
        _sessions = {s.id: s for s in session.sessions_from(Chain(Store(root).chain_path("session")))}
        for sid, proj in _dead.items():
            _s = _sessions.get(sid)
            _seen = session.last_activity(sid, getattr(_s, "alias", "") if _s else "")
            _age = f"{(_time.time() - _seen) / 3600:.0f}h" if _seen else "never seen working"
            _subs = _held.get(sid) or []
            _what = f" — was holding {', '.join(_subs)}" if _subs else ""
            _why = f" — {session.OWNER_GONE}" if _s and session.owner_gone(_s) else ""      # said, not implied
            print(f"  {sid} [{proj}] last activity {_age}{_why}{_what}")

    if conts:
        print("🚨 CONTENTION — two live sessions on one subsystem (coordinate before you touch it):")
        for proj, subsystem, sids in conts:
            print(f"  ⚠️  [{proj}] {subsystem} ← {', '.join(sids)}")
    else:
        print("no contention.")

    chain = Chain(Store(root).chain_path("work"))
    for subsystem in sorted({c.subsystem for c in claims}):
        used = work.used_on(chain, subsystem)
        if not used:
            continue
        top = sorted(used.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        print(f"  📎 [{subsystem}] other sessions used: "
              + " · ".join(f"[[{page}]] ({n} session{'s' if n > 1 else ''})" for page, n in top))
    return 0


def cmd_sessions(root: Path) -> int:
    ch = Chain(Store(root).chain_path("session"))
    ss = session.sessions_from(ch)
    for s in ss:
        dur = session.duration_seconds(s)
        span = f"{dur:.0f}s" if dur is not None else "OPEN"
        print(f"{s.id} [{s.project}] {s.start} → {s.end or 'OPEN'} ({span})")
    print(f"parallel: {session.parallel_pairs(ss)}")
    return 0


def cmd_note(root: Path, chain: str, text: str) -> int:
    """Record a note so it is BOTH sealed and recallable."""
    from engram import secrets as _secrets
    if chain not in CHAINS:
        print(f"unknown chain {chain!r}; valid: {sorted(CHAINS)}")
        return 2
    if chain == "idea":
        # The idea chain ALREADY has a recallable surface — `engram idea` writes a page with the
        # honest `origin:` attribution, never a guessed one. So this stays a plain sealed append:
        # page-ifying it here would give idea pages a SECOND definition with no origin.
        try:
            _secrets.refuse(text)      # this row keeps the note's first words, and no page write stands behind it
        except _secrets.CredentialRefused as exc:
            print(f"engram note: {exc}", file=sys.stderr)
            return 2
        ch = Chain(Store(root).chain_path(chain))
        ch.append("note", text[:80], content_hash(text))
        print(f"noted on {chain} -> {ch.path}\n"
              f"tip: `engram idea \"…\" --origin claude|maker|joint` also writes a recallable page")
        return 0
    from engram import procedural, projects as _projects
    # A PERSON typed this in their project directory, so ambient resolution is correct here — and
    # it has to be said at the call site rather than hidden as a writer fallback.
    try:
        page = procedural.record_note(root, chain, text, project=_projects.resolve_here(root), writer="operator")
    except _secrets.CredentialRefused as exc:          # refused at the page write, before the chain row
        print(f"engram note: {exc}", file=sys.stderr)
        return 2
    from engram import pending as _pending   # sealed on its chain; recallable via pending until the drain
    _pending.owe_index(root, Path(page).stem)
    print(f"noted on {chain} -> {page}")
    return 0


def cmd_command(root: Path, command: str, why: str, project: str | None,
                links: str | None) -> int:
    """Capture a reusable command as a recallable engram."""
    from engram import procedural
    try:
        page = procedural.record_command(
            root, command, why, project or _projects.resolve_here(root),
            [l.strip() for l in links.split(",") if l.strip()] if links else None, writer="operator")
    except ValueError as exc:
        print(f"\u26d4 {exc}")
        print("   Nothing was written. Re-run with the credential replaced by a placeholder "
              "(e.g. $MY_TOKEN) — the command is still useful, the secret never enters the store.")
        return 2
    from engram import pending as _pending   # sealed on the proc chain; its index row is owed
    _pending.owe_index(root, Path(page).stem)
    print(f"command recorded -> {page}")
    return 0


def cmd_bootstrap(root: Path, source: str | None, project: str | None = None) -> int:
    """Seed the store from an existing memory tree."""
    from engram import bootstrap as bootstrap_mod
    base = Path(source).expanduser() if source else Path.home() / ".claude"
    if not base.is_dir():
        print(f"no memory tree at {base} — pass --from <dir>")
        return 2
    try:
        imported = bootstrap_mod.run(root, base, project=project)
    except ValueError as exc:
        # the source's name is an encoded path we cannot resolve. Refusing beats guessing —
        # a wrong `projects:` files the import under a project that does not exist, where the ranking
        # tie-break never finds it, and nothing says so.
        print(str(exc))
        return 2
    if not imported:
        print(f"nothing to import from {base} (looked for {', '.join(bootstrap_mod.ROOTS)})")
        return 0
    sources = {i.source for i in imported}
    print(f"bootstrapped {len(imported)} section(s) from {len(sources)} file(s) -> {Store(root).pages_dir}")
    return 0


def cmd_suggest_links(root: Path, backend: str, threshold: float | None = None) -> int:
    """`--threshold` is exposed because the right value is CORPUS-DEPENDENT, not universal. An operator
    tuning it on their own corpus needs the knob.
    """
    from engram.links import suggest_links
    for a, b, score in suggest_links(Store(root), threshold=threshold, backend=backend):
        print(f"{score:.3f}  [[{a}]] ~ [[{b}]]")
    return 0


def cmd_queue_framing(root: Path, days: int, project: str | None, limit: int | None,
                      dry_run: bool = False) -> int:
    """Queue migrated sessions for framing on the WORK lane."""
    from engram import frames_gate as migrate  # the scheduler half moved

    todo = migrate.framable(root, days, project)
    print(f"{len(todo)} migrated session(s) within {days} days need frames "
          f"({' / '.join(migrate.FRAMABLE_FIDELITIES)} fidelity — prose-only and empty sessions are "
          f"skipped: their tool record is gone)")
    if dry_run:
        for sid, proj in todo[:limit] if limit else todo:
            print(f"  would queue  {proj:16} {sid[:8]}")
        return 0
    done = migrate.enqueue_framing(root, days, project, limit)
    print(f"queued {len(done)} for the work lane (300s, token-bounded) — "
          f"it will spend its budget and stop, then resume next cycle")
    return 0


def cmd_project_assign(root: Path, sid: str, project: str) -> int:
    """`engram project assign <session> <project>` — give a session its project after the fact."""
    from engram import exits as _exits
    sid, project = (sid or "").strip(), (project or "").strip()
    if not any(s.id == sid for s in session.sessions_from(Chain(Store(root).chain_path("session")))):
        print(f"engram project assign: no session {sid!r} on this store — use the id `session-open` printed "
              f"(`engram sessions` lists them)", file=sys.stderr)
        return _exits.BAD_REQUEST
    if project == _projects.UNASSIGNED:
        print(f"engram project assign: {project!r} is reserved — it is what a session with no project IS, "
              f"not a project to assign", file=sys.stderr)
        return _exits.BAD_REQUEST
    project = _projects.canonical(root, project)     # a person who names a merged name means the project
    known = set(_projects.known(root))
    if project not in known:
        print(f"engram project assign: {project!r} is not a known project (known: {sorted(known)}) — a project "
              f"is registered when a session or a command first runs in its folder", file=sys.stderr)
        return _exits.BAD_REQUEST
    was = session.project_for_session(root, sid)
    if was == project:
        print(f"session {sid[:12]} is already in {project!r} — nothing sealed")
        return 0
    session.assign_project(root, sid, project)
    print(f"session {sid[:12]}: project {was or '(none)'!r} -> {project!r} (sealed)")
    if was:
        run = _projects.merge(root, was, project, session=sid)
        print(f"  its pages moved · run {run}")
        print(f"  undo the pages: engram repair-projects --restore {run} --apply")
    return 0


def cmd_repair_projects(root: Path, bad: str | None, dry_run: bool = True, merge: str | None = None,
                        restore: str | None = None, drop: str | None = None) -> int:
    """Re-attribute pages the basename rule mis-filed — or, explicitly, merge one project name into
    another, undo one run, or drop a registry name.
    """
    # `_projects`, the alias this file uses for it everywhere else: `_p` is also `paths` further down, and
    # `check_wiring` keys aliases per FILE, so `_p.restore` was credited to the wrong module.
    from engram import exits as _exits, projects as _projects

    head = "DRY RUN — " if dry_run else ""
    try:
        if merge is not None:
            old, sep, new = merge.partition("=")
            if not sep:
                raise ValueError(f"--merge takes OLD=NEW, got {merge!r}")
            n = len(_projects.misfiled(root, {old.strip()}))
            if dry_run:
                print(f"{head}{n} page(s) carry {old.strip()!r} -> would become {new.strip()!r}")
            else:
                run = _projects.merge(root, old, new)
                print(f"merged {n} page(s) {old.strip()!r} -> {new.strip()!r} · run {run}")
                print(f"  {old.strip()!r} stays known as a name of {new.strip()!r}: sessions, patterns and arcs stored "
                      f"under it are read as {new.strip()!r}, and its folder resolves there")
                print(f"  undo: engram repair-projects --restore {run} --apply")
            if new.strip() not in set(_projects.known(root)) | {_projects.UNASSIGNED}:
                print(f"  note: {new.strip()!r} is not in the registry yet — it is registered when a "
                      f"directory of that repo is next resolved")
            return 0
        if restore is not None:
            out = _projects.restore(root, restore, dry_run=dry_run)
            print(f"{head}restored {out['restored']} page(s) of run {restore}")
            for name in out.get("names") or ():
                print(f"  {name!r} is a project of its own again")
            for name in out["blocked"]:
                # a later run's stamp sits on top: undoing this one first would undo that one too
                print(f"  BLOCKED {name} — a later run rewrote it; restore that run first")
            return 0
        if drop is not None:
            rows = _projects.forget(root, drop, dry_run=dry_run)
            print(f"{head}dropped {drop!r} from the registry with {rows} cached director(ies)")
            return 0
    except ValueError as exc:
        print(f"engram repair-projects: {exc}", file=sys.stderr)
        return _exits.BAD_REQUEST

    names = {x.strip() for x in (bad or Path.home().name).split(",") if x.strip()}
    out = _projects.repair(root, names, dry_run=dry_run)
    print(f"{'DRY RUN — ' if dry_run else ''}{out['scanned']} page(s) filed under {sorted(names)}")
    for proj, n in sorted(out["attributed"].items(), key=lambda kv: -kv[1]):
        print(f"  {n:4} -> {proj}")
    if out.get("kept"):
        print(f"  {out['kept']:4} -> kept an existing valid project (only the bad name removed)")
    print(f"  {out['unassigned']:4} -> {_projects.UNASSIGNED} (no evidence in the page — never guessed)")
    if not dry_run:
        print(f"  previous values kept in `{_projects.WAS_FIELD}:` · run {out['run_id']}")
        print(f"  undo: engram repair-projects --restore {out['run_id']} --apply")
    return 0


def cmd_tick(root: Path, daily: bool = False) -> int:
    """One maintenance cycle. `--daily` (the slow lane's own verb) also runs the once-a-day boundary —
    HERE, in this fresh process on current code, never in the long-lived daemon. A bare `engram tick`
    runs no daily boundary.
    """
    from engram import daemon as _daemon, lanes as _lanes
    status = _daemon.tick(root, daily_follows=daily)
    if daily:
        try:
            _daemon._maybe_daily(root)
        finally:
            _lanes.record_process_end(_lanes.SLOW)     # the cycle ends with its work, never at the stamp
    print(json.dumps(status))
    return 0


def cmd_rename(root: Path, old: str, new: str) -> int:
    """"""
    from engram import rename as _rename
    store = Store(root)
    try:
        _result = _rename.rename_many(store, [(old, new)])
        moved, _read = _result["links_moved"], _result["pages_read"]
    except (FileNotFoundError, FileExistsError) as exc:
        print(f"rename refused: {exc}", file=sys.stderr)
        return 2
    store.build_index()
    # The pass count is REPORTED, not merely returned: it is the one number that distinguishes this
    # from the quadratic it replaced, and a cost nobody can see is a cost that regresses unnoticed.
    print(f"renamed {old} -> {new} ({moved} inbound link(s) moved; "
          f"{_read} page read(s) in one pass; history followed)")
    return 0


def cmd_config_get(root: Path, key: str) -> int:
    """Print ONE resolved config value, for scripts that need it."""
    if config.SECTION_SEP in key:                      # a section's setting, in the form `config-set` takes
        try:
            value = config.section_value(root, key)
        except (config.ConfigKeyError, ValueError) as exc:
            print(f"engram config-get: {exc}", file=sys.stderr)
            return 2
        print(_config_words(value))
        return 0
    known = {f.name for f in dataclasses.fields(config.Config)}
    if key not in known:
        print(f"engram config-get: unknown key {key!r} — known keys: {', '.join(sorted(known))} "
              f"(`engram config` says what each does)", file=sys.stderr)
        return 2
    value = getattr(config.load(root), key)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    print(value)
    return 0


def _config_words(value: object) -> str:
    """A section setting as `config-set` takes it: a list as comma-separated names, a boolean as its word."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(v) for v in value)
    return str(value)


def cmd_config_list(root: Path) -> int:
    """`engram config` — every setting, its current value, its default, and what it does."""
    cfg = config.load(root)
    rows = config.describe()
    sections = config.describe_sections()              # a section's settings are settings like the others
    width = max(len(n) for n, _, _ in rows + sections)
    changed = 0
    print(f"settings for {root}")
    print(f"  (edit with `engram config-set <key> <value>`; the daemon applies it via "
          f"`engram config-reload`)\n")
    for name, default, help_text in rows + sections:
        if config.SECTION_SEP in name:
            try:
                current = config.section_value(root, name)
            except ValueError as exc:                  # a hand-written value its reader refuses: shown, never hidden
                current = f"UNREADABLE — {exc}"
        else:
            current = getattr(cfg, name)
        mark = " "
        if current != default:
            mark, changed = "*", changed + 1
        print(f" {mark} {name:<{width}}  {current!r}")
        if current != default:
            print(f"   {'':<{width}}  (default {default!r})")
        if help_text:
            for line in textwrap.wrap(help_text, 92):
                print(f"   {'':<{width}}  {line}")
        print()
    print(f"{len(rows) + len(sections)} setting(s); {changed} changed from default.")
    return 0


def cmd_config_set(root: Path, key: str, value: str) -> int:
    """`engram config-set <key> <value>` — the supported way to change how a store behaves."""
    try:
        stored = config.set_value(root, key, value)
    except config.ConfigKeyError as exc:
        print(f"engram config-set: {exc}", file=sys.stderr)
        return 2
    print(f"{key} = {_config_words(stored) if config.SECTION_SEP in key else repr(stored)}")
    _this_machine = config.is_machine_local(key)         # this machine's own file, never the store's
    print(f"  written to {config.machine_config_path() if _this_machine else Path(root) / 'config.toml'}")
    if config.SECTION_SEP in key or _this_machine:
        print("  read from the file at its next use: no reload is needed")
    else:
        print("  apply it to the running daemon:  engram config-reload")
    return 0


def cmd_config_unset(root: Path, key: str) -> int:
    """`engram config-unset <key>` — remove one setting's line, so the setting is its default again. It
    also removes a key engram no longer knows: a retired key is named on stderr at every command until
    its line is gone.
    """
    try:
        files = config.unset_value(root, key)
    except (config.ConfigKeyError, config.ConfigEditRefused) as exc:
        print(f"engram config-unset: {exc}", file=sys.stderr)
        return 2
    for path in files:
        print(f"{key} removed from {path}")
    print("  apply it to the running daemon:  engram config-reload")
    return 0


def cmd_title(root: Path, page: str, title: str) -> int:
    """`engram title <page> "<text>"` — the label every surface shows for a page; `""` clears it."""
    from engram import authoring
    try:
        path = authoring.set_title(root, page, title)
    except (ValueError, authoring.PageNotFound) as exc:
        print(f"engram title: {exc}", file=sys.stderr)
        return 2
    print(f"[[{path.stem}]] title → {title or '(cleared: the label is derived again)'}")
    return 0


def cmd_retire(root: Path, page: str, reason: str, by: str, undo: bool) -> int:
    """`engram retire <page> --reason "<why>" [--by <newer>]` — a page that is no longer true leaves
    recall. It is moved to `retired/`, never deleted, and the reason is sealed. `--undo` brings it back.
    """
    from engram import retire as _retire
    try:
        if undo:
            _retire.unretire(root, page)
            print(f"[[{page}]] is back in pages/ and answers again")
            return 0
        done = _retire.retire(root, page, reason, by)
    except (ValueError, OSError) as exc:
        print(f"engram retire: {exc}", file=sys.stderr)
        return 2
    print(f"[[{page}]] is retired: out of recall, its text kept at {done['kept']}")
    if by:
        print(f"  [[{by}]] replaces it: {done['links_moved']} link(s) now lead there, and its history follows")
    print(f"  undo:  engram retire {page} --undo")
    return 0


def cmd_scope(root: Path, page: str, scope: str) -> int:
    """`engram scope <page> <scope>` — where a page applies beyond its projects."""
    from engram import authoring
    try:
        path = authoring.set_scope(root, page, scope)
    except (ValueError, authoring.PageNotFound) as exc:
        print(f"engram scope: {exc}", file=sys.stderr)
        return 2
    print(f"[[{path.stem}]] scope → {scope}")
    return 0


def cmd_release(repo: Path | None, commit: str, install: bool = False, root: Path | None = None) -> int:
    """`engram release` — materialise `main` (or `--commit`) as the release the box runs."""
    import subprocess

    from engram import release as _release
    repo = Path(repo) if repo else Path.cwd()
    try:
        made = _release.make(repo, commit, store=root)
    except _release.MigrationRefused as exc:
        print(f"engram release: NOT released — {exc}. The box still runs the previous release.", file=sys.stderr)
        return 1
    except _release.NotOnMain as exc:
        print(f"engram release: {exc}", file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"engram release: could not materialise {commit} from {repo}: {exc}", file=sys.stderr)
        return 1
    print(f"released {made.name[:12]} → {_release.current()}")
    if install:
        # the command every hook and the MCP server run — with THIS interpreter (it has the dependencies).
        shim = _release.install_shim(Path.home() / ".local" / "bin" / "engram", sys.executable)
        print(f"installed {shim} → runs {_release.releases_dir() / 'current'}")
        hook = _release.install_post_commit(repo, sys.executable)
        print(f"installed {hook} → a commit to main makes the next release")
    return 0


def cmd_config_reload(root: Path) -> int:
    """`engram config-reload` — make the RUNNING daemon apply the config now."""
    from engram import control
    reply = control.call(root, "config-reload", {})
    if reply is None:
        print(f"engram config-reload: no daemon is listening on {control.socket_path(root)}.\n"
              f"  The file is saved and WILL be read at the next start — nothing is lost; only the\n"
              f"  running process was not updated. (`engram stats` shows liveness.)", file=sys.stderr)
        return 1
    applied = (reply.get("result") or {}).get("applied", {})
    print("the running daemon reloaded its config:")
    for k in sorted(applied):
        print(f"  {k} = {applied[k]!r}")
    return 0 if reply.get("ok") else 2


def _sync_is_enabled(root: Path) -> int:
    """`0` if the user has opted into sync; otherwise print why and return the exit code to use."""
    from engram.sync import guard as _guard
    if (conflict := _guard.nested_sync_conflict(root)):
        print(f"engram sync: REFUSED — {conflict}", file=sys.stderr)
        return 3
    if config.load(root).sync_enabled:
        return 0
    print("engram sync: DISABLED — sync is off by default and is not offered in this release.\n"
          "  This is a decision, not a defect: your store stays on this machine.\n"
          "  Turn it on deliberately:  engram config-set sync_enabled true", file=sys.stderr)
    return 3


def _detach(root: Path) -> "list[str]":
    """Undo what `engram init` and the installer set up — and nothing else. One sentence per thing removed."""
    import shutil
    import subprocess
    from engram import persist
    done = list(persist.uninstall(root)) + _stop_engram_processes(root)
    if shutil.which("claude"):
        for args, what in ((["mcp", "remove", "engram", "-s", "user"], "removed the MCP server from Claude Code"),
                           (["plugin", "uninstall", "engram@engram", "-s", "user"], "removed the Claude Code plugin"),
                           (["plugin", "marketplace", "remove", "engram"], "removed the engram plugin marketplace")):
            r = subprocess.run([shutil.which("claude"), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode == 0:
                done.append(what)
    return done


def _stop_engram_processes(root: Path, *, grace_s: float = 20.0) -> "list[str]":
    """Stop this store's background worker, any cycle it has in flight, and the advisor — GRACEFULLY."""
    import signal
    import time as _time
    from engram import advisor_server, control, lanes, procs
    done: list[str] = []

    def _record(path: Path) -> "tuple[int, int] | None":
        try:
            pid, started = (int(f) for f in path.read_text(encoding="utf-8").split()[:2])
            return pid, started
        except (OSError, ValueError):
            return None                                   # silent-ok: no record — nothing of ours is running

    def _alive(pid: int, started: "int | None") -> bool:
        return procs.still_running(pid, started) if started is not None else procs.pid_exists(pid)

    def _gone_within(pid: int, started: "int | None", seconds: float) -> bool:
        end = _time.time() + seconds
        while _time.time() < end:
            if not _alive(pid, started):
                return True
            _time.sleep(0.25)
        return not _alive(pid, started)

    def _stop(pid: int) -> "str | None":
        try:
            os.kill(pid, signal.SIGTERM)
            return None
        except OSError as exc:
            return str(exc)

    rec = _record(Path(root) / "daemon.pid")
    if rec and _alive(*rec):
        asked = control.call(root, "shutdown", timeout=5.0) is not None
        if asked and _gone_within(*rec, grace_s):
            done.append(f"stopped the background worker cleanly (pid {rec[0]})")
        else:
            err = _stop(rec[0])
            done.append(f"could not stop the background worker (pid {rec[0]}): {err}" if err else
                        f"stopped the background worker (pid {rec[0]}) — it did not answer a clean stop in time")
    for lane in lanes.LANES:
        try:
            entry = lanes._read_lane(lane)
        except Exception as exc:                          # silent-ok: said below; one unreadable lane never blocks
            done.append(f"could not read the {lane} lane's state: {exc}")
            continue
        pid, started = entry.get("running_pid"), entry.get("running_started")
        if not (pid and entry.get("running_since") and _alive(int(pid), started)):
            continue
        if _gone_within(int(pid), started, grace_s):
            continue                                      # it finished on its own and recorded itself
        err = _stop(int(pid))
        lanes.record_completion(lane, 0, skipped="stopped for an upgrade")
        done.append(f"could not stop the {lane} cycle in flight (pid {pid}): {err}" if err else
                    f"stopped the {lane} cycle in flight (pid {pid}) — recorded as stopped for an upgrade, not an error")
    rec = _record(advisor_server.pid_path(root))
    if rec and _alive(*rec):                              # the advisor holds no work: stopping it loses nothing
        err = _stop(rec[0])
        done.append(f"could not stop the advisor (pid {rec[0]}): {err}" if err else f"stopped the advisor (pid {rec[0]})")
    return done


def cmd_migrate(root: Path, *, pre_upgrade: bool = False) -> int:
    """`engram migrate`. With `--pre-upgrade` — the installer's call, made with the NEW engine before it
    becomes current — the store's worker and advisor are stopped first, so nothing writes while the
    backup is taken and the steps run.
    """
    from engram import storefmt
    if pre_upgrade:
        for line in _stop_engram_processes(root):
            print(f"  ✓ {line}")
    return storefmt.migrate(root, pre_upgrade=pre_upgrade)


#: Where a new user learns what happens next — printed at the end of every install and by `init` run by hand.
GETTING_STARTED_URL = "https://engram.is/docs/getting-started.html"

#: The public repository's API and raw files. `engram update` reads them only when run — nothing checks in the background.
RELEASES_API = "https://api.github.com/repos/ad-astra26/engram-public/releases/latest"
RAW = "https://raw.githubusercontent.com/ad-astra26/engram-public/{tag}/{path}"


def _semver(v: str) -> tuple[int, ...]:
    import re
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", v.strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _fetch(url: str, attempts: int = 3) -> str:
    """GET `url`, retried: one slow TLS handshake is not "GitHub is unreachable". A 404 is an answer, not a
    failure, and is never retried.
    """
    import time as _time
    import urllib.error
    import urllib.request
    for n in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError:
            raise
        except Exception:                                 # silent-ok: retried; the last attempt's error is raised
            if n == attempts - 1:
                raise
            _time.sleep(2 * (n + 1))
    raise RuntimeError("unreachable")


def _changes_between(changelog: str, here: str, target: str) -> list[str]:
    """The CHANGELOG sections newer than `here`, up to and including `target`, newest first."""
    import re
    out, keep = [], False
    for line in changelog.splitlines():
        m = re.match(r"^## +v?(\d+\.\d+\.\d+)", line)
        if m:
            v = _semver(m.group(1))
            keep = _semver(here) < v <= _semver(target)
        if keep:
            out.append(line)
    return out


def _release_format(tag: str) -> int:
    """The store format a release declares. A release from before stores had a format version has no
    `engram/storefmt.py` (404): format 1.
    """
    import re
    import urllib.error
    try:
        src = _fetch(RAW.format(tag=tag, path="engram/storefmt.py"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return 1
        raise
    m = re.search(r"^STORE_FORMAT\s*=\s*(\d+)", src, re.M)
    return int(m.group(1)) if m else 1


def cmd_update(root: Path, *, check: bool = False, to: str | None = None, yes: bool = False) -> int:
    """`engram update` — re-run the ONE installer for this OS, pinned to a release."""
    import json as _json
    import re
    import subprocess
    from engram import storefmt
    here = _installed_version()
    try:
        target = to or _json.loads(_fetch(RELEASES_API))["tag_name"]
    except Exception as exc:                              # silent-ok: said, and the exit code reports it
        print(f"engram update: could not reach GitHub to find the latest release ({exc}). Check your connection and "
              f"run `engram update` again. Nothing was changed.")
        return 1
    print(f"engram update: installed {here} · {'target' if to else 'latest release'} {target}")
    if check:
        if _semver(target) > _semver(here):
            print(f"  a newer release is available — `engram update` installs it")
        else:
            print("  up to date")
        return 0
    if _semver(target) == _semver(here) and not to:
        print("  up to date — nothing to do")
        return 0
    try:
        notes = _changes_between(_fetch(RAW.format(tag=target, path="CHANGELOG.md")), here, target)
        their_format = _release_format(target)
    except Exception as exc:                              # silent-ok: said, and the choice is the user's
        # The notes are information; the SAFETY is the installer's own (a verified backup, a newer store refused), so
        # an unreadable changelog never blocks an update — it is said, and asked about.
        notes, their_format = [], None
        print(f"  ⚠ could not read {target}'s release notes ({exc}). The update itself is still safe: the installer "
              f"takes a verified backup first and refuses a store it cannot read.")
    if notes:
        print("\n".join(notes))
    elif their_format is not None:
        print(f"  (no changelog entries between {here} and {target})")
    if their_format is not None and their_format > storefmt.STORE_FORMAT:
        print(f"\n  ⚠ {target} MIGRATES YOUR STORE (format {storefmt.STORE_FORMAT} → {their_format}). A verified backup is "
              f"taken first, and the upgrade is undone if anything fails.")
    elif their_format is not None and their_format < storefmt.STORE_FORMAT:
        print(f"\n  ⚠ {target} is OLDER than your store's format and would refuse it. To go back, restore the "
              f"pre-upgrade backup first (`engram restore`), then install it.")
    if not yes:
        if not sys.stdin.isatty():
            print("engram update: not run — confirm with --yes when there is no terminal to ask in.")
            return 2
        if input(f"\nUpdate to {target}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("engram update: nothing was changed.")
            return 0
    for line in _stop_engram_processes(root):
        print(f"  ✓ {line}")
    env = {**os.environ, "ENGRAM_VERSION": target}
    if os.name == "nt":
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                          f"$env:ENGRAM_VERSION = '{target}'; irm https://engram.is/install.ps1 | iex; "
                          f"Read-Host 'Done - press Enter to close'"], env=env,
                         creationflags=0x00000010)        # CREATE_NEW_CONSOLE: the user watches it in its own window
        print("engram update: the installer is running in a new window — follow it there, then restart Claude Code.")
        return 0
    from engram import doctor as _doctor
    return subprocess.run(["sh", "-c", _doctor.INSTALL_COMMAND], env=env).returncode


#: Set by `uninstall.sh` and `uninstall.ps1` when THEY call `engram uninstall`: they remove the engine next, so
#: advice that names a command of the engine cannot be followed.
UNINSTALL_SCRIPT_ENV = "ENGRAM_UNINSTALL_SCRIPT"

#: What a PERSON who typed `engram uninstall` can do next. Both are commands of an engine that is still there, so
#: neither is said to the uninstall script: it removes the engine next, and its own last line says what is left.
#: what a plain uninstall says of a store that is not there (the documented order runs it after `--delete-all`).
UNINSTALL_NO_STORE_SAID = "There is no store at"


def _delete_all_paths(root: Path) -> "list[tuple[Path, str]]":
    """What `--delete-all` deletes ON THIS MACHINE, by path, and only what is there: the store, the private
    home (this machine's keys and settings) and THIS store's own snapshots (`vault.backup_dir`: one
    folder for each store, so another store's snapshots are never in it). Read BEFORE anything is
    removed: the snapshot folder is named by the store's own identity and settings. A store that is gone
    is not asked, or asking would make it.
    """
    from engram.paths import private_home_path
    found = [(Path(root), "your store"), (private_home_path(), "this machine's keys and settings")]
    if Path(root).exists():
        try:
            from engram import vault
            found.append((vault.backup_dir(Path(root)), "the encrypted snapshots of this store"))
        except Exception as exc:        # the two folders above are still named and deleted; the cause goes to the log
            from engram import logs as _logs
            _logs.swallowed("uninstall", "finding this store's snapshot folder", exc)
    return [(path, what) for path, what in found if path.exists()]


_UNINSTALL_ADVICE = (
    "  To remove the engine too, run the uninstall command for your system (see the README).",
    "  To also delete your store, its snapshots and this machine's keys: engram uninstall --delete-all --confirm DELETE",
)


def cmd_uninstall(root: Path, *, delete_all: bool = False, confirm: str = "",
                  to: str | None = None) -> int:
    """`engram uninstall [--delete-all]` — the CLI door out."""
    from engram import config as _config

    if not delete_all:
        # plain uninstall undoes what `engram init` and the installer SET UP, and destroys nothing: the store
        # is the user's data. The engine itself is removed by the uninstall script (a running engram.exe cannot
        # delete itself on Windows).
        for line in _detach(root):
            print(f"  ✓ {line}")
        kept = Path(root).resolve()
        said = f"Your store was kept: {kept}"
        if not kept.exists():           # run after `--delete-all`, as the README's order has it
            said = f"{UNINSTALL_NO_STORE_SAID} {kept}, so this command kept and deleted nothing of yours."
        print(f"engram uninstall: engram is detached from this machine. {said}")
        for advice in (() if os.environ.get(UNINSTALL_SCRIPT_ENV) else _UNINSTALL_ADVICE):
            print(advice)
        return 0

    # read before the confirmation and before anything is removed: whether there IS a server copy (a store
    # that never synced has no server, no phrase and no other machines to speak of), and what goes on this machine.
    cfg = _config.load(root)
    target = to or getattr(cfg, "sync_transport", "")
    doomed = _delete_all_paths(root)
    about_server = True
    if not target:                      # never synced: no server copy, no phrase, no other machines to speak of
        about_server = False

    if confirm != "DELETE":
        print("engram uninstall --delete-all: refusing.")
        print("  This is IRREVERSIBLE. On this machine it deletes:")
        for path, what in doomed:
            print(f"    {path}  ({what})")
        if about_server:
            print("  It also shreds the copy on our servers.")
            print("  We CANNOT reach your OTHER MACHINES — run this on each of them yourself.")
            print("  Your recovery phrase will still work, and will return you to an EMPTY store.")
        print("  Re-run with --confirm DELETE if that is what you want.")
        return 2

    # 1 · the server copy FIRST. If this fails we stop: wiping locally while the server copy stays
    #     readable is the worst of both — the user has lost their data and is still exposed.
    shredded = 0
    if target:
        try:
            from engram.sync import engine, transport
            tp = transport.from_uri(target)

            stale = engine.behind(root, tp)
            if stale:
                print("engram uninstall --delete-all: refusing — this machine is BEHIND.")
                print(f"  {len(stale)} device(s) have published work you have not pulled yet.")
                print("  Destroying the server copy now would lose it for good. Run `engram sync-pull`")
                print("  first, then try again. Nothing was touched.")
                return 3

            shredded = engine.shred(tp)
        except Exception as exc:                  # noqa: BLE001
            print(f"engram uninstall: could NOT shred the server copy — {exc}")
            print("  Nothing local was touched. Your data on our servers is still readable by")
            print("  anyone holding your phrase, so stopping here is the safe outcome.")
            return 1

    # 2 · this machine — detached first (supervisor, processes, Claude Code), then wiped
    for line in _detach(root):
        print(f"  ✓ {line}")
    import shutil
    removed = []
    for path, what in doomed:           # the store, the private home, this store's snapshots; read above
        try:
            if path.exists():
                shutil.rmtree(path)
                removed.append(f"{path}  ({what})")
        except OSError as exc:
            print(f"engram uninstall: could not remove {path} — {exc}")

    print("engram uninstall: deleted from this machine:")
    for line in removed:
        print(f"    {line}")
    if about_server:
        print(f"  Shredded {shredded} keyring object(s) on the server.")
        print("  Your other machines are untouched — run this there too.")
        print("  Your phrase still opens the same account, with an EMPTY store.")
    print("  What is left is the engram program itself: the uninstall command for your system removes it (see the README).")
    return 0


def cmd_sync_push(root: Path, to: str) -> int:
    """`engram sync-push --to <dir>` — seal this store into a transport."""
    if (refused := _sync_is_enabled(root)):
        return refused
    from engram.sync import crypto, engine, transport
    from engram.sync.http_transport import WriteRefused
    try:
        tp = transport.from_uri(to)
        n = engine.push(root, tp)
        present, checked = engine.verify_push(root, tp)
    except crypto.CryptoUnavailable as exc:
        print(f"engram sync-push: {exc}")
        return 2
    except WriteRefused as exc:
        # 🚨 Before this, a suspended account got an uncaught `HTTPError` traceback — the product
        # telling a paying customer their bill lapsed by printing a stack trace. The server's sentence
        # is printed VERBATIM: it knows the state, the amount and the dates, and we do not.
        print(f"engram sync-push: the server refused this write.\n  {exc}")
        print("  Your local store is unaffected — this refuses the upload, not your work.")
        return 2
    print(f"sealed {n} object(s) -> {tp}")
    print(f"  {present} object(s) present; {checked} read back and opened (spot check)")
    print("  verify it yourself:  grep -r '<a phrase from one of your pages>' " + str(to))
    return 0


def cmd_sync_pull(root: Path, frm: str) -> int:
    """`engram sync-pull --from <dir>` — bring a transport's objects into this store."""
    if (refused := _sync_is_enabled(root)):
        return refused
    from engram.sync import crypto, engine, transport
    try:
        tp = transport.from_uri(frm)
        r = engine.pull(root, tp)
    except crypto.CryptoUnavailable as exc:
        print(f"engram sync-pull: {exc}")
        return 2
    print(f"pulled from {tp}")
    print(f"  {r['written']} written · {r.get('merged', 0)} merged · {r['identical']} already current · "
          f"{len(r['conflicts'])} conflict(s) · {len(r['refused'])} refused · {len(r['missing'])} missing")
    if r.get("retired") or r.get("departed"):
        print(f"  {len(r.get('retired', []))} page(s) retired on another device moved out of recall here · "
              f"{len(r.get('departed', []))} retired, merged or renamed page(s) not written back")
    if r.get("tiers"):
        # The ladder's rungs, named. "could not merge" and "genuinely overlapped" are different facts
        # and a single conflict count cannot tell them apart.
        print("  ladder: " + " · ".join(f"{k}={v}" for k, v in sorted(r["tiers"].items())))
    for rel in r["conflicts"]:
        print(f"  ! conflict (kept YOUR copy, nothing discarded): {rel}")
    for rel in r["refused"]:
        print(f"  ⛔ refused as unsafe: {rel}")
    return 0


def cmd_sync_status(root: Path) -> int:
    """`engram sync-status` — what is ACTUALLY true about this store's sync."""
    from engram import control
    from engram.sync import auto

    alive = control.is_listening(root)
    s = auto.status(root, daemon_running=alive)

    print(f"sync: {s['state'].upper()}")
    print(f"  {s['summary']}")
    if s["transport"]:
        print(f"  transport   : {s['transport']}")
    print(f"  daemon      : {'running' if alive else 'NOT RUNNING — nothing is watching for changes'}")
    if s["last_error"]:
        print(f"  last error  : {s['last_error']}")

    # 🔑 The terminal's half of showing a device's name. The same `identity` functions the dashboard calls,
    # so the name and the pattern a user sees here are the ones they see in the browser — identical because both
    # are derived from the account id, not because two surfaces were kept in step by hand.
    account_id = s.get("account_id") or ""
    if account_id:
        print()
        print(f"  account     : {identity.display_name(account_id)}")
        for line in identity.avatar_text(account_id).split("\n"):
            print(f"                {line}")
    return 1 if s["state"] in ("failing", "stalled") else 0


def cmd_sync_init(root: Path, transport_spec: str | None = None, stdin=None) -> int:
    """`engram sync-init` — THE SIGNUP FLOW. Found a vault, and state key loss before it can happen."""
    from engram.sync import keyring, recovery, transport
    from engram import config as _cfg

    stream = stdin if stdin is not None else sys.stdin
    dest = transport_spec or _cfg.load(root).sync_transport
    if not dest:
        print("engram sync-init: no `sync_transport` is configured — nothing to found a vault on.\n"
              "    Set one first:  engram config-set sync_transport <path-or-url>", file=sys.stderr)
        return 3

    tp = transport.from_uri(dest)
    try:
        keyring.load(tp)
    except keyring.KeyringError:
        pass
    else:
        print("engram sync-init: a vault already exists on that transport — nothing to do.\n"
              "    (Founding a second one would orphan everything in the first.)")
        return 0

    seed, phrase = recovery.new_phrase()
    # ONE confirmation, shared with `signup`. Nothing has been written at this point:
    # no vault, no keys, no half-made state. Aborting costs one retry; aborting AFTER publishing
    # would cost the user the vault.
    if not _show_and_confirm_phrase(phrase, seed, stream, what="engram sync-init"):
        return 1

    ring, _ = keyring.found(tp, phrase_confirmed=True, seed=seed)   # the seed we DISPLAYED
    print(f"\n✅ vault founded — epoch {ring.current}, {len(ring.devices)} member(s) "
          f"(this device + your recovery phrase).")
    print("   `engram sync-push` will now use it.")
    return 0


PHRASE_HIDDEN_MARKER = "  ── your recovery phrase is no longer on screen ──"


def _clear_the_screen() -> None:
    """Clear the screen AND the scrollback, when we are talking to a real terminal."""
    if sys.stdout.isatty():
        sys.stdout.write("\033[3J\033[H\033[2J")
        sys.stdout.flush()


def _show_and_confirm_phrase(phrase: str, seed: bytes, stream, *, what: str) -> bool:
    """Show the phrase, then confirm it by POSITION, in ONE implementation."""
    from engram.sync import recovery

    print("\n  ╭─ YOUR RECOVERY PHRASE ─────────────────────────────────────────────╮")
    print(f"\n      {phrase}\n")
    print("  ╰────────────────────────────────────────────────────────────────────╯\n")
    print("  Write it down, on paper, now.\n")
    # ONE source — six copies of this warning meant six that could each be
    # softened independently, and the softened one is what gets quoted back to us.
    for line in textwrap.wrap(notices.UNRECOVERABLE, 72):
        print(f"  {line}")
    print()

    print("  When you have written it down, press Enter — the phrase will be hidden and you will")
    print("  be asked for three of the words.")
    stream.readline()
    _clear_the_screen()
    print(PHRASE_HIDDEN_MARKER)

    positions = recovery.confirm_positions(len(phrase.split()))
    ordinals = ", ".join(str(i) for i in positions[:-1]) + f" and {positions[-1]}"
    print("\n  ╭─ CONFIRM YOUR RECOVERY PHRASE ─────────────────────────────────────╮\n")
    print("      The phrase is no longer on screen. Read it from your paper.\n")
    print(f"      Type word {ordinals} — just those {len(positions)}, separated by spaces:")
    print("\n  ╰────────────────────────────────────────────────────────────────────╯")

    if recovery.check_positions(phrase, positions, stream.readline() or ""):
        return True
    print(f"\n{what}: those words did not match — nothing was created and nothing was written.\n"
          f"    Run it again with the phrase in front of you.", file=sys.stderr)
    return False


def _grouped(code: str, size: int = 4) -> str:
    """`WXYZ-ABCD`. Grouping is for the human retyping it — 8 unbroken characters are misread."""
    return "-".join(code[i:i + size] for i in range(0, len(code), size))


#: The label the fingerprint is printed under. Named so a test can assert the ceremony REACHED the
#: user without hardcoding the wording.
FINGERPRINT_LABEL = "This device's fingerprint:"


def _announce_the_device(grant: dict, *, lead: str, note: str = "") -> "callable":
    """The pre-browser terminal block: FINGERPRINT, then where to go and what to type. ONE home."""
    from engram.sync import keyring

    fingerprint = keyring.device_fingerprint()
    print(f"\n  {FINGERPRINT_LABEL}   {fingerprint}")
    print("  (The browser will show you the same value. If they differ, STOP — something is")
    print("   between you and us.)")
    print(f"\n  {lead}\n")
    print(f"      {grant['verification_uri']}\n")
    print(f"      and enter this code:   {_grouped(grant['user_code'])}\n")
    if note:
        print(f"  {note}")
    print("  Waiting — this window stays open until you are done.")

    def on_wait(msg: str) -> None:
        """The LAST thing on screen for the whole wait — so it carries the value being compared."""
        print(f"  {msg}")
        print(f"  When the browser asks, the value to compare is:   {fingerprint}")

    return on_wait


def _mint_and_confirm_phrase(stream) -> str | None:
    """Mint a recovery phrase, show it, confirm it BY POSITION. Returns the account id, or `None`."""
    from engram import identity
    from engram.sync import recovery

    seed, phrase = recovery.new_phrase()
    if not _show_and_confirm_phrase(phrase, seed, stream, what="engram signup"):
        return None
    return identity.account_id(seed)


def _endpoint_is_reachable(tp) -> bool:
    """Can we talk to this transport at all? A cheap read, so an unreachable endpoint is reported BEFORE
    the user is asked to paste 24 words that cannot be used.
    """
    try:
        tp.get("probe" + "0" * 27)     # a well-formed oid that will simply not exist
        return True
    except Exception as exc:           # silent-ok: the exception IS the return value — this
        return not isinstance(exc, OSError)


def _found_the_vault(root: Path, dest: str, account_id: str, stream) -> bool:
    """Found a RECOVERABLE vault for a freshly signed-up account. Returns success."""
    from engram import identity
    from engram.sync import keyring, recovery, transport

    try:
        tp = transport.from_uri(dest)
    except Exception as exc:           # noqa: BLE001 — a refused or unknown endpoint, not a vault
        # A plaintext remote is refused and lands here, and that refusal is CORRECT —
        # report it rather than asking for a phrase we could not use anyway.
        print(f"\nengram signup: no vault was created — {exc}", file=sys.stderr)
        return False

    try:
        keyring.load(tp)
        return True                    # already founded — a retry must not mint a second vault
    except Exception as exc:           # noqa: BLE001
        if not _endpoint_is_reachable(tp):
            print(f"\nengram signup: the object server at {dest} is not reachable, so your vault "
                  f"was not created — {exc}", file=sys.stderr)
            return False

    print("\n  One last step — paste your recovery phrase to create your vault.")
    print("  (We never write it to disk, so this is the only way to use it. Same 24 words.)")
    phrase = (stream.readline() or "").strip()
    try:
        seed = recovery.decode(phrase)
    except recovery.BadPhrase as exc:
        print(f"\nengram signup: {exc}\n  Your account exists. Re-run `engram signup` to finish "
              f"creating the vault.", file=sys.stderr)
        return False
    if identity.account_id(seed) != account_id:
        print("\nengram signup: that phrase is valid but belongs to a DIFFERENT account.\n"
              "  Founding a vault with it would leave this account unreadable forever.\n"
              "  Re-run `engram signup` and paste the phrase this machine just showed you.",
              file=sys.stderr)
        return False

    try:
        ring, _ = keyring.found(tp, phrase_confirmed=True, seed=seed)
    except Exception as exc:            # noqa: BLE001 — every publish failure is the same answer
        # SAYS SOMETHING: a transport that dies mid-publish must not read as a bad phrase.
        print(f"\nengram signup: the vault could not be published to {dest} — {exc}",
              file=sys.stderr)
        return False
    print(f"\n  🔐 vault created — epoch {ring.current}, {len(ring.devices)} member(s) "
          f"(this device + your recovery phrase).")
    return True


def _store_sync_credentials(out: dict) -> None:
    """Persist the sync token and its endpoint from a device-grant answer."""
    from engram import config as _cfg
    if token := str(out.get("sync_token") or ""):
        _cfg.set_machine_secret("sync", "token", token)
    if endpoint := str(out.get("sync_endpoint") or ""):
        _cfg.set_machine_value("sync_transport", endpoint)


def cmd_signup(root: Path, account_service: str | None = None, stdin=None,
               restart: bool = False) -> int:
    """`engram signup` — ONE DOOR IN."""
    from engram import config as _cfg
    from engram.sync import account_client, internal_store, keyring

    stream = stdin if stdin is not None else sys.stdin
    cfg = _cfg.load(root)
    origin = (account_service or cfg.account_service_origin or "").strip()
    if not origin:
        print("engram signup: no account service is configured — nothing to sign up to.\n"
              "    Pass --account-service <origin>, or:  engram config-set account_service_origin "
              "<origin>\n"
              "    (Refusing HERE, before a recovery phrase exists: a phrase minted for an account "
              "that was never created is a secret you must keep for nothing.)", file=sys.stderr)
        return 3

    record = internal_store.read(root, "signup")
    if restart:
        if record.get("account_id"):
            print(f"\nengram signup --restart: abandoning the signup in progress for account "
                  f"{record['account_id']}.")
            print("  That account may already exist on the server — this forgets it HERE only.\n")
        internal_store.clear(root, "signup")
        record = {}

    if record.get("account_id"):
        account_id = record["account_id"]
        print(f"\n  Resuming your signup for account  {account_id}")
        print("  Your recovery phrase has not changed. To start over: engram signup --restart")
    else:
        account_id = _mint_and_confirm_phrase(stream)
        if account_id is None:
            return 1
        internal_store.write(root, "signup",
                             {"account_id": account_id, "stage": "phrase_confirmed"})
    ed_pub, _ed_sec = keyring.device_signing_keys()
    x_pub = keyring.device_public_key()

    try:
        grant = account_client.open_grant(origin, account_id=account_id,
                                          ed25519_public=ed_pub, x25519_public=x_pub,
                                          purpose="signup")
    except account_client.AccountServiceError as exc:
        print(f"\nengram signup: {exc}", file=sys.stderr)
        return 1

    internal_store.write(root, "signup", {"account_id": account_id, "stage": "grant",
                                          "device_code": grant["device_code"]})

    on_wait = _announce_the_device(
        grant,
        lead="Now finish in your browser — name, email and card:",
        note="(The card is entered there, by Stripe, and never passes through this terminal.)")

    try:
        out = account_client.await_grant(
            origin, device_code=grant["device_code"],
            interval=float(grant.get("interval") or 5),
            expires_in=float(grant.get("expires_in") or 600),
            on_wait=on_wait)
    except account_client.AccountServiceError as exc:
        print(f"\nengram signup: {exc}", file=sys.stderr)
        return 1

    _cfg.set_machine_value("account_id", account_id)
    _cfg.set_machine_value("account_service_origin", origin)

    _store_sync_credentials(out)

    # 🔑 FOUND THE VAULT, with the phrase this machine minted. Until this runs, the
    # recovery phrase opens nothing: the first push would found a vault through `ensure()`/`create()`
    # with no recovery member, and `engram login` on a second machine could never work.
    dest = _cfg.load(root).sync_transport
    vault_ok = _found_the_vault(root, dest, account_id, stream) if dest else False

    if vault_ok:
        internal_store.clear(root, "signup")
    else:
        internal_store.write(root, "signup",
                             {"account_id": account_id, "stage": "vault_pending"})

    state = str(out.get("state") or "")
    print(f"\n✅ account created — {state}")
    if out.get("trial_ends"):
        print(f"   trial ends {out['trial_ends']}")
    if not out.get("provisioned", True):
        # 🚨 Stated, never silent. A healthy-looking finish over an account that cannot
        # sync is the false green this whole codebase is built to refuse.
        print("   ⚠️ setup is INCOMPLETE — your account exists but cannot sync yet. "
              "Re-run `engram signup` to finish it; it will not charge you again.")
    if not vault_ok:
        print("\n   ⚠️ your vault was NOT created, so syncing is not enabled yet. "
              "Re-run `engram signup` to finish it — it will not charge you again.")
    else:
        print("\n   To add another machine, run `engram login` on it.")
    return 0


def cmd_dashboard(root: Path, account_service: str | None = None, open_browser=None) -> int:
    """`engram dashboard` — open the account dashboard, signed in."""
    from engram import config as _cfg
    from engram.sync import account_client, keyring

    cfg = _cfg.load(root)
    origin = (account_service or cfg.account_service_origin or "").strip()
    if not origin:
        print("engram dashboard: no account service is configured — there is no dashboard to open.\n"
              "    Pass --account-service <origin>, or:  engram config-set account_service_origin "
              "<origin>", file=sys.stderr)
        return 3
    account_id = (cfg.account_id or "").strip()
    if not account_id:
        print("engram dashboard: this machine does not know which account it belongs to.\n"
              "    Run `engram login` (or `engram signup`) first, or:  engram config-set account_id "
              "<id>", file=sys.stderr)
        return 3

    ed_pub, _ed_sec = keyring.device_signing_keys()
    try:
        link = account_client.request_login_link(origin, account_id=account_id,
                                                 ed25519_public=ed_pub)
    except account_client.AccountServiceError as exc:
        print(f"engram dashboard: {exc}", file=sys.stderr)
        return 1

    url = str(link.get("url") or "")
    if not url:
        # A success with no URL is a silent failure with extra steps.
        print("engram dashboard: the account service answered without a link.", file=sys.stderr)
        return 1

    opener = open_browser if open_browser is not None else _open_in_browser
    opened = opener(url)
    ttl = int(link.get("expires_in") or 120)
    print(f"\n  Opening your dashboard{'' if opened else ' — copy this into a browser'}:\n")
    print(f"      {url}\n")
    print(f"  The link is single-use and expires in {ttl} seconds. Your browser will ask for your "
          f"passkey,\n  and then stays signed in on this device.")
    return 0


def _open_in_browser(url: str) -> bool:
    """Best-effort. A headless box has no browser, and that is not an error worth failing on."""
    import webbrowser
    try:
        return bool(webbrowser.open(url))
    except Exception as exc:                # noqa: BLE001 — reported, never swallowed
        print(f"  (could not open a browser: {type(exc).__name__}: {exc})", file=sys.stderr)
        return False


def cmd_login(root: Path, account_service: str | None = None, stdin=None,
              password: bool = False) -> int:
    """`engram login` — a SECOND machine joins the account and can sync."""
    from engram import config as _cfg
    from engram import identity
    from engram.sync import account_client, keyring, recovery, transport

    stream = stdin if stdin is not None else sys.stdin
    cfg = _cfg.load(root)
    origin = (account_service or cfg.account_service_origin or "").strip()
    if not origin:
        print("engram login: no account service is configured — nothing to log in to.\n"
              "    Pass --account-service <origin>, or:  engram config-set account_service_origin "
              "<origin>\n"
              "    (Refusing HERE, before asking for your recovery phrase: there is no point handling "
              "the one secret we cannot reissue for an operation that cannot finish.)", file=sys.stderr)
        return 3

    print("\n  This machine is not part of an engram account yet.")
    if password:
        print("  Enter your account id (shown by `engram stats` on a machine you are signed in on):")
        account_id = (stream.readline() or "").strip()
        if not account_id:
            print("\nengram login: no account id given — the password opens your vault, but the "
                  "account id is what names it.", file=sys.stderr)
            return 1
        print("  Enter your account password:")
        secret = (stream.readline() or "").strip()
        if not secret:
            print("\nengram login: no password given.", file=sys.stderr)
            return 1
        phrase, seed = "", None
    else:
        print("  Enter your recovery phrase (the 24 words from when you signed up):")
        phrase = (stream.readline() or "").strip()
        try:
            seed = recovery.decode(phrase)      # 🔑 the checksum runs BEFORE any grant exists
        except recovery.BadPhrase as exc:
            print(f"\nengram login: {exc}", file=sys.stderr)
            return 1
        account_id = identity.account_id(seed)
        secret = ""

    ed_pub, _ed_sec = keyring.device_signing_keys()
    x_pub = keyring.device_public_key()

    try:
        grant = account_client.open_grant(origin, account_id=account_id,
                                          ed25519_public=ed_pub, x25519_public=x_pub,
                                          purpose="login")
    except account_client.AccountServiceError as exc:
        print(f"\nengram login: {exc}", file=sys.stderr)
        return 1

    # the URI carries nothing identifying, and the code is typed rather than clicked.
    # The fingerprint is rendered by the shared block, so signup cannot lose it again.
    on_wait = _announce_the_device(grant, lead="Now approve this machine in your browser:")

    try:
        out = account_client.await_grant(
            origin, device_code=grant["device_code"],
            interval=float(grant.get("interval") or 5),
            expires_in=float(grant.get("expires_in") or 600),
            on_wait=on_wait)
    except account_client.AccountServiceError as exc:
        print(f"\nengram login: {exc}", file=sys.stderr)
        return 1

    # the account id is RECORDED at `sync-init` OR LOGIN, because it derives from a
    # seed we deliberately never persist. A machine that does not know its account cannot fetch its
    # notices, show its own name, or be told it has been suspended.
    _cfg.set_machine_value("account_id", account_id)
    _cfg.set_machine_value("account_service_origin", origin)
    _store_sync_credentials(out)                       # both halves, one home

    dest = _cfg.load(root).sync_transport
    if not dest:
        print("\nengram login: this machine is approved but the service advertised no sync endpoint, "
              "so it cannot sync yet.\n"
              "    Set one:  engram config-set sync_transport <url>", file=sys.stderr)
        return 1

    # 🔑 THE DOOR ONTO RECOVERY. Not a copy of it — the same two calls `sync-recover` makes.
    tp = transport.from_uri(dest)
    try:
        # ONE enrolment path, two doors onto it: the phrase or the account
        # password. Both return a ring; everything after this is identical, which is what
        # keeps the second door from becoming a second implementation.
        ring = keyring.open_with_password(tp, secret) if password else keyring.recover(tp, phrase)
    except keyring.KeyringError as exc:
        print(f"\nengram login: approved, but this phrase opens no vault here — {exc}",
              file=sys.stderr)
        return 1
    keyring.enroll(tp, keyring.device_public_key(), ring=ring)

    state = str(out.get("state") or "")
    print(f"\n✅ logged in — account {account_id}, {state}" if state
          else f"\n✅ logged in — account {account_id}")
    print(f"   this device is enrolled as a member; epoch {ring.current}.")
    print("   `engram sync-pull` will bring your memory down.")
    return 0


def cmd_sync_recover(root: Path, transport_spec: str | None = None, stdin=None) -> int:
    """`engram sync-recover` — the lost-laptop path. Re-enrol THIS device using the phrase."""
    from engram.sync import keyring, recovery, transport
    from engram import config as _cfg

    stream = stdin if stdin is not None else sys.stdin
    dest = transport_spec or _cfg.load(root).sync_transport
    if not dest:
        print("engram sync-recover: no `sync_transport` is configured — nothing to recover from.",
              file=sys.stderr)
        return 3

    print("Enter your recovery phrase:")
    phrase = (stream.readline() or "").strip()
    tp = transport.from_uri(dest)
    try:
        ring = keyring.recover(tp, phrase)
    except recovery.BadPhrase as exc:
        print(f"\nengram sync-recover: {exc}", file=sys.stderr)
        return 1
    except keyring.KeyringError as exc:
        print(f"\nengram sync-recover: {exc}", file=sys.stderr)
        return 1

    keyring.enroll(tp, keyring.device_public_key(), ring=ring)   # we are not a member YET
    print(f"\n✅ recovered — epoch {ring.current}, this device is now enrolled as a member.")
    print("   `engram sync-pull` will bring your memory down.")
    return 0


def cmd_sync_device(root: Path, action: str, pubkey: str | None) -> int:
    """`engram sync-device show|enroll|revoke|rotate|password` — who may read this vault."""
    if (refused := _sync_is_enabled(root)):
        return refused
    from engram.sync import crypto, keyring, transport
    from engram import config as _cfg
    dest = _cfg.load(root).sync_transport
    try:
        if action == "show":
            print(keyring.device_public_key().hex())
            return 0
        if not dest:
            print("engram sync-device: no `sync_transport` is configured — nothing to join.")
            return 3
        tp = transport.from_uri(dest)
        if action == "password":
            import getpass as _gp
            secret = _gp.getpass("account password (min "
                                 f"{keyring.MIN_PASSWORD_LENGTH} chars): ")
            if len(secret) < keyring.MIN_PASSWORD_LENGTH:
                print(f"engram sync-device password: at least {keyring.MIN_PASSWORD_LENGTH} "
                      f"characters — a floor, not a composition rule.",
                      file=sys.stderr)
                return 2
            if secret != _gp.getpass("again: "):
                print("engram sync-device password: the two entries differ — nothing was changed.",
                      file=sys.stderr)
                return 2
            rec = keyring.recommend_kdf()
            avail = keyring.available_memory_bytes() // (1024 * 1024)
            print(f"\n  This machine reports {avail} MiB free. How hard should your password be to "
                  f"crack if someone steals the encrypted vault?\n")
            order = ["high", "moderate", "low"]
            for i, name in enumerate(order, 1):
                prof = keyring.KDF_PROFILES[name]
                mark = "  ← recommended for this machine" if name == rec["name"] else ""
                print(f"    {i}) {prof['name']:<9} {prof['why']}{mark}")
            print("\n  A stronger setting costs memory and a moment of waiting, once per machine "
                  "you add.\n  It is recorded with your vault, so every machine uses the same one.")
            choice = input(f"  Choose 1-3 [{order.index(rec['name']) + 1}]: ").strip()
            profile = rec
            if choice in ("1", "2", "3"):
                profile = keyring.KDF_PROFILES[order[int(choice) - 1]]
            if profile["memlimit"] > rec["memlimit"]:
                print(f"  ⚠️ {profile['name']} needs about "
                      f"{profile['memlimit'] // (1024 * 1024)} MiB and this machine reports "
                      f"{avail} MiB free — it may fail. Continuing because you chose it.")
            ring = keyring.set_password(tp, secret, profile=profile)
            print(f"\n  cost: {profile['name']} "
                  f"({profile['memlimit'] // (1024 * 1024)} MiB, {profile['opslimit']} rounds) — "
                  f"recorded with the vault, so every machine derives the same key.")
            print(f"account password set — it is a ring MEMBER, so a breach yields the current "
                  f"vault key only and `sync-device revoke --device {ring.password_pub.hex()[:16]}…`"
                  f" plus a rotate answers it. Epoch {ring.current}, "
                  f"{len(ring.devices)} member(s).")
            print("   On a new machine:  engram login --password")
            return 0
        if action == "rotate":
            ring = keyring.rotate(tp)
            print(f"rotated to epoch {ring.current}; {len(ring.devices)} device(s) re-wrapped")
            return 0
        if pubkey is None:
            print(f"engram sync-device {action}: --device <hex public key> is required "
                  f"(get it with `engram sync-device show` on that machine)")
            return 2
        pub = bytes.fromhex(pubkey)
        if action == "enroll":
            ring = keyring.enroll(tp, pub)
            print(f"enrolled {pubkey[:16]}… — it can read every epoch, including history "
                  f"written before it joined ({len(ring.epochs)} epoch(s))")
            return 0
        ring = keyring.revoke(tp, pub)
        print(f"revoked {pubkey[:16]}… — minted epoch {ring.current}, re-wrapped to "
              f"{len(ring.devices)} surviving device(s)")
        print("  NOTE: this is forward-only. That device keeps anything it already downloaded.")
        return 0
    except (keyring.KeyringError, crypto.CryptoUnavailable, ValueError) as exc:
        print(f"engram sync-device {action}: {exc}")
        return 1


def cmd_stats(root: Path, as_json: bool = False) -> int:
    """`engram stats` — the live answer to "is this actually doing anything for me?"."""
    from engram import stats
    data = stats.collect(root)
    print(json.dumps(data, indent=2) if as_json else stats.render(data))
    stalled = data.get("lanes_stalled") or []
    if stalled:
        # ⚠️ NAME the state per lane. `stalled` and `wedged` need different actions — one lane has
        # stopped running, the other is running and getting nowhere — and an alarm that calls both
        # "STALLED" sends the operator to look at the cadence when the queue is the problem.
        blocks = (data.get("lanes") or {})
        named = ", ".join(f"{ln} ({(blocks.get(ln) or {}).get('state', 'stalled').upper()})"
                          for ln in stalled)
        print(f"engram: lane(s) not making progress: {named} — the daemon is alive and the work is "
              f"not happening. See `daemon_status.json`.", file=sys.stderr)
        return 1
    # a full disk is a failing state. `stats` is the probe scripts and the card
    # rely on ("exits non-zero if any lane is stalled"), and a disk that cannot take a write is the
    # cause of a stalled lane, not a footnote to it.
    if data.get("disk_ok") is False:
        print(f"engram: the store's disk is below the floor — writes are failing or about to (ENOSPC). "
              f"See `engram doctor`.", file=sys.stderr)
        return 1
    return 0


def cmd_daemon_call(root: Path, op: str) -> int:
    """Ask the running daemon to do something NOW. `engram daemon-call ops` lists the surface."""
    from engram import control
    reply = control.call(root, op, {})
    if reply is None:
        print(f"engram: no daemon is listening on {control.socket_path(root)} "
              f"(is it running? `engram stats` shows liveness)", file=sys.stderr)
        return 1
    print(json.dumps(reply, indent=2))
    return 0 if reply.get("ok") else 2


def _migrate_default_days() -> int:
    """The framing window, read from its ONE home (`migrate.DEFAULT_DAYS`)."""
    from engram import frames_gate as migrate  # the scheduler half moved
    return int(migrate.DEFAULT_DAYS)


def _write_arc(root: Path, project: str | None, did: str | None, next_: str | None,
            priority: str | None, priority_source: str | None, tripwire: str | None,
            closes: str | None, session_id: str | None,
            also: str | None = None, avoid: str | None = None,
            confirm: str | None = None) -> int:
    """`engram arc` — write THIS session's arc: authored judgement + derived facts."""
    from engram import arc as _arc, projects as _projects
    if not session_id:
        # a guessed id wrote one session's work into another's page. Refuse and SAY HOW.
        # ⚖️ The cwd here only NARROWS which open session is meant (a person at a CLI); once the session is
        # known, its project is the session's own, below.
        try:
            session_id = _resolve_session_id(root, project or _projects.resolve_here(root))
        except AmbiguousSession as exc:
            print(f"engram arc: {len(exc.ids)} live sessions for "
                  f"{exc.project or 'this project'}, so the session cannot be inferred:",
                  file=sys.stderr)
            for _sid in exc.ids:
                print(f"    --session {_sid}", file=sys.stderr)
            print("  Name yours explicitly. Guessing here once overwrote a session's arc"
                  ", silently, and the losing session was left with no page at all.",
                  file=sys.stderr)
            return 2
    # 🚨 the arc is NAMED by the SESSION's project, the one the `Stop` gate looks it up
    # under. From the cwd, an `arc-so-far` sent from another directory filed the arc where no gate would ever find it.
    # A session no open sealed a project for (pre-door) is `unassigned` — the one reserved name for "no project".
    project = project or session.project_for_session(root, session_id) or _projects.UNASSIGNED
    # 🔑 a PARTIAL update needs something to update. Where no arc exists yet, the required
    # slots are still required; from the second call on, naming only what changed is the whole point.
    # This lives here and not in argparse because the answer depends on whether the page exists.
    if _arc.page_of(root, project, session_id) is None:
        _need = {"did": did, "next": next_, "priority": priority, "priority_source": priority_source}
        _missing = sorted(f"--{k.replace('_', '-')}" for k, v in _need.items() if not (v or "").strip())
        if _missing:
            print(f"engram arc: this session has no arc yet, so {', '.join(_missing)} "
                  f"{'is' if len(_missing) == 1 else 'are'} required. Once it exists, name only the "
                  f"slot you are changing — everything else is carried.", file=sys.stderr)
            return 2
    from engram import exits as _exits, secrets as _secrets
    try:
        _existing = _arc.page_of(root, project, session_id)
        derived = (_arc.carried(_existing, project) if _existing is not None
                   else _arc.derive(root, session_id, project=project))
        _confirmed = ",".join(s.strip() for s in (confirm or "").split(",") if s.strip()) or None
        _named = ",".join(k for k, v in (("did", did), ("next", next_)) if (v or "").strip())
        if _named or _confirmed:
            try:
                from engram.chain import Chain as _CC
                from engram.store import Store as _SS
                _CC(_SS(root).chain_path("work")).append(
                    "arc-confirm", session_id or "",
                    f"{project or ''}\x1f{_named}\x1f{_confirmed or ''}")
            except Exception as exc:       # a provenance stamp may never fail the write it describes
                from engram import logs as _logs
                _logs.swallowed("arc", "sealing an arc confirmation", exc, advisory=True)
        path = _arc.write(root, session_id, project=project, did=did, next_=next_,
                          priority=priority, priority_source=priority_source,
                          tripwire=tripwire, closes=closes, derived=derived,
                          also=also, avoid=avoid, confirmed=_confirmed)
    except _secrets.CredentialRefused as exc:
        # THE ENGINE DECLINED THE SAVE, and answers with a refusal's exit code like every other deliberate door.
        # It is a `ValueError`, so the handler below took it and answered 1: the tool server counted its own refusal
        # as a failed call, and every session on the machine was warned of it for seven days.
        print(f"engram arc: {exc}", file=sys.stderr)
        return _exits.BAD_REQUEST
    except KeyError as exc:
        print(f"engram arc: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"engram arc: {exc}", file=sys.stderr)
        return 1
    if "_carried" in derived:
        # an update — the authored slots are WRITTEN and SEALED now; the factual half is re-derived in the
        # background (`arc.refresh` through the queue). The receipt says exactly that.
        from engram import pending as _pending
        _pending.enqueue(root, path.stem, ["arc-derive"], session=session_id, project=project)
        _pending.kick(root)
        print(f"arc → {path.name} · saved and sealed · facts re-derived in the background")
    else:
        shape = derived["shape"]
        print(f"arc → {path.name}")
        print(f"  session {session_id} · ended {derived['ended']} "
              f"({_arc.elapsed_phrase(derived['ended'])})")
        print(f"  {shape['instructions']} instructions · {shape['commands']} commands · "
              f"{shape['events']} events")
        if derived["touched"]:
            print(f"  touched: {', '.join(derived['touched'][:5])}")
    from engram import superarc as _superarc
    _sa = Path(root) / "pages" / f"{_superarc.page_name(project)}.md"
    if _sa.exists():
        print(f"  superarc → {_sa.name}")
    return 0


def cmd_guard(root: Path) -> int:
    """`engram guard --stdin` — the `PreToolUse` gate on Bash. Exit 2 REFUSES the command."""
    import json as _json
    from engram import guard as _guard
    try:
        payload = _hook_stdin()
    except Exception:                    # silent-ok: no payload ⇒ nothing to judge ⇒ allow
        return 0
    # THIS BASH CALL STARTS NOW. The after-command hook (`cmd_observe`) reads the stamp to know which commits
    # the call created: sessions share a repository, and the call's own window is what says whose commit it is.
    try:
        from engram import work as _work_stamp
        _work_stamp.stamp_call(str(payload.get("tool_use_id") or ""))
    except Exception as exc:             # noqa: BLE001 — a stamp may never stop the gate;
        # without one a commit is told from the command's words
        from engram import logs as _logs
        _logs.swallowed("work", "stamping the start of a Bash call", exc, advisory=True)
    verdict = _guard.decide(payload)
    if not verdict.blocked:
        return 0
    print(_json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": verdict.reason}}))
    print(f"🛑 engram guard: {verdict.reason}", file=sys.stderr)
    return 2


def cmd_work_done(root: Path, sid: str | None, subsystem: str, note: str, at: str | None,
                  problem: str = "", ruled_out: str = "") -> int:
    """`engram work-done` — mark a claimed subsystem FINISHED. The arc gate's only trigger."""
    from datetime import datetime
    if sid is None:
        from engram.advise import adapters as _adapters
        sid = _adapters.get().host_session_id(_hook_stdin())
    sid = session.current(root, sid)              # the ledger joins on the canonical id (no fallback)
    if not sid:
        print("work-done: no session — a completion with no owner cannot be attributed", flush=True)
        return 1
    from engram import work as _work
    Chain(Store(root).chain_path("work")).append(
        _work.DONE_KIND, _work.normalize_subsystem(subsystem),
        _work.encode_done(sid, note, problem=problem, ruled_out=ruled_out),
        at or datetime.now().isoformat())
    print(f"work-done {sid} {subsystem}" + (f" — {note}" if note else ""))
    return 0


def cmd_dedupe(root: Path, apply: bool, page: str | None = None, into: str | None = None,
               unmerge: str | None = None) -> int:
    """`engram dedupe` — absorb near-identical pages into their twin. DRY-RUN by default."""
    from engram import dedupe as _dedupe
    if unmerge:
        _dedupe.unmerge(root, unmerge)
        print(f"dedupe: {unmerge} is back in pages/ and answers to its own name again")
        return 0
    if page or into:
        if not (page and into):
            print("dedupe: a named merge needs both PAGE and --into SURVIVOR", file=sys.stderr)
            return 2
        r = _dedupe.merge(root, page, into, apply=apply)
        if r["verdict"] == "lossy":
            print(f"dedupe: REFUSED — {page} holds {len(r['missing'])} unit(s) {into} does not, e.g.:", file=sys.stderr)
            for u in r["missing"][:5]:
                print(f"   {u[:160]}", file=sys.stderr)
            if r["advice"]:
                print(f"   {r['advice']}", file=sys.stderr)
            return 1
        print(f"dedupe: {'merged' if apply else 'would merge'} {page} -> {into}"
              + ("" if apply else "  — re-run with --apply to act"))
        return 0
    plan = _dedupe.reconcile(root, apply=False)
    if not plan:
        print("dedupe: no near-duplicate pages — nothing to absorb")
        return 0
    freed = 0
    for absorbed, _keeper in plan:
        path = Path(root) / "pages" / f"{absorbed}.md"
        if path.exists():
            freed += path.stat().st_size
    if apply:
        _dedupe.reconcile(root, apply=True)
    verb = "absorbed" if apply else "would absorb"
    # ⚠️ ADAPTIVE UNIT. `{:.0f} MB` renders every sub-megabyte removal as "0 MB" — a destructive
    # command reporting zero for real work is the same lie as the post-deletion sizing above, one
    # order of magnitude down, and it is the form a small run would always take.
    size = (f"{freed / 1e6:.1f} MB" if freed >= 1e6 else f"{freed / 1e3:.1f} KB")
    print(f"dedupe: {verb} {len(plan)} page(s), {size}"
          + ("" if apply else "  — re-run with --apply to act"))
    for absorbed, keeper in plan[:20]:
        print(f"   {absorbed}  ->  {keeper}")
    if len(plan) > 20:
        print(f"   … and {len(plan) - 20} more")
    if apply:
        print("every absorbed name still resolves through the rename chain — no citation is lost")
    lossy = _dedupe.lossy_pairs(root)
    if lossy:
        print(f"dedupe: {len(lossy)} near-identical pair(s) LEFT ALONE — each holds something its twin lacks:")
        for dup, keeper, n in lossy[:20]:
            print(f"   {dup}  ({n} unit(s) not on {keeper})")
    return 0


def cmd_retract_continuation(root: Path, predecessor: str, successor: str, reason: str) -> int:
    """`engram retract-continuation PRED SUCC --reason …` — the link stays sealed, and no longer joins
    them.
    """
    chain = Chain(Store(root).chain_path("session"))
    ids = [s.id for s in session.sessions_from(chain)]

    def _full(prefix: str) -> str:
        hits = [i for i in ids if i.startswith(prefix)] if len(prefix) >= 8 else []
        if len(hits) != 1:
            raise ValueError(f"{prefix!r} names {len(hits)} sessions — give the full id or a unique ≥8-char prefix")
        return hits[0]
    try:
        pred, succ = _full(predecessor), _full(successor)
        session.retract_continuation(chain, pred, succ, reason)
    except ValueError as exc:
        print(f"retract-continuation: {exc}", file=sys.stderr)
        return 1
    print(f"retract-continuation: {pred[:8]} → {succ[:8]} is retracted; the two are separate conversations again")
    return 0


def cmd_arc_refresh(root: Path, sid: str, project: str) -> int:
    """`engram arc-refresh` — the detached half of a `Stop` that asks nothing. Never raises, always 0."""
    try:
        from engram import arc as _arc_mod
        _arc_mod.refresh(root, sid, project)
    except Exception as exc:                        # noqa: BLE001 — a detached refresh may never surface anywhere
        from engram import logs as _logs
        _logs.swallowed("arc", "refreshing the arc detached from its Stop", exc)
    return 0


def cmd_turn_end(root: Path, emit=print) -> int:
    """`engram turn-end` — at the `Stop` hook: a costly or repeated failure this turn is offered a
    PREFILLED save, once and with no reminder. It goes out as `additionalContext`, which Claude Code
    2.1.295 returns with the turn's blocking errors: the turn goes on with the offer in front of the
    agent. Never raises, always 0.
    """
    try:
        hook = _hook_stdin()
        if hook.get("stop_hook_active"):
            return 0                                # the vendor's anti-loop contract, as `arc-gate` honours it
        from engram.advise import adapters as _adapters, failure as _failure
        adapter = _adapters.get(None)
        sid = _hook_session(root, hook)               # the door, first
        if not sid:
            return 0                                  # the door counted it; nothing session-keyed is written
        # The save it prefills is THIS SESSION's, so its scope is the session's project, never the directory the
        # `Stop` happened to fire from. `""` (a pre-door session) matches no project-scoped page.
        project = session.project_for_session(root, sid) or None
        steps = adapter.turn_steps(adapter.transcript_tail(hook.get("transcript_path")))
        text = _failure.turn_end(Store(root), steps, sid, project)
        if text:
            emit(adapter.emit_text(text, "Stop"))
    except Exception as exc:                        # noqa: BLE001 — a memory system may never stop a session ending
        from engram import logs as _logs
        _logs.swallowed("turn-end", "offering the turn-end save", exc, advisory=False)
    return 0


def cmd_arc_gate(root: Path, project: str | None, emit=print) -> int:
    """`engram arc-gate` — the `Stop` hook: keep THIS session's arc current, without being asked."""
    try:
        hook = _hook_stdin()
        # The vendor's own anti-loop contract: while it is handling a block, a hook must stand down.
        # Ignoring it burns `CLAUDE_CODE_STOP_HOOK_BLOCK_CAP` and the terminal stops listening.
        if hook.get("stop_hook_active"):
            return 0
        from engram import arc as _arc_mod
        sid = _hook_session(root, hook)           # the door, first
        if not sid:
            return 0                              # unattributable: silent beats misattributed
        _arc_mod.turn_ended(root, sid)
        project = project or session.project_for_session(root, sid)
        if not project:
            return 0
        why = _arc_mod.owes_an_arc(root, sid)
        if not why:
            return 0                              # read some files, changed nothing: nothing to hand on
        finished = _arc_mod.boundary(root, sid, project)
        floor = finished is None and not _arc_mod.asked_once_of(root, project, sid)
        # THE FLOOR STANDS DOWN FOR AN ARC ALREADY WRITTEN AND CURRENT. *Has anything asked yet* is set only
        # by an ask, so an agent who wrote the arc unprompted was still asked, and told it had marked nothing finished.
        # Nothing is stamped here: an arc that falls behind later is still asked, once.
        if floor and _arc_mod.written_and_current(root, sid):
            floor = False
        if finished is None and not floor:
            from engram import release as _release
            _release.spawn_engram(root, "arc-refresh", "--session", sid, "--project", project)
            return 0
        import threading as _threading
        _refreshed: list[bool] = []

        def _refresh() -> None:
            try:
                _arc_mod.ensure(root, sid, project,
                                nudged_after=finished.seq if finished else 0,
                                asked=(finished is not None or floor))
            except Exception as exc:               # noqa: BLE001 — a hook may never break the session
                from engram import logs as _logs
                _logs.swallowed("arc", "refreshing the arc at a Stop boundary", exc)
            _refreshed.append(True)                # FAILED is not TIMED OUT: both are "done waiting"

        _worker = _threading.Thread(target=_refresh, daemon=True, name="engram-arc-gate")
        _worker.start()
        _worker.join(_arc_mod.ARC_GATE_BUDGET_S)
        if not _refreshed:
            from engram import telemetry as _telemetry
            from engram.store import Store as _Store
            _telemetry.record_degraded(_Store(root), _arc_mod.DEGRADED_EVENT, session=sid,
                                       budget_s=_arc_mod.ARC_GATE_BUDGET_S, why=why)
            return 0
        if finished is not None or floor:
            from engram.advise import adapters as _adapters
            reason = _arc_mod.draft(root, sid, project, finished,
                                    short=_arc_mod.told(root, sid, _arc_mod.TOLD_BLOCK))
            _arc_mod.block_asked(root, sid)          # the block is its own ask
            emit(_adapters.get().emit_text(reason, "Stop"))
            return 0
    except Exception as exc:                      # noqa: BLE001 — a hook may never break the session
        from engram import logs as _logs
        _logs.swallowed("arc", "refreshing the arc at a Stop boundary", exc)
    return 0


def _checkpoint_at_compaction(root: Path, project: str | None) -> str:
    """The terminal is about to compact: record the boundary in engram's OWN trace and enqueue ONE
    `session-checkpoint`. Nothing is rendered or framed here — a 40 MB render inside a terminal hook
    would stall the compaction; the daemon's work lane does it (`miners`). Idempotent: the queue id is
    `hash(type, subject)`.
    """
    from engram import logs as _logs
    answer = ""
    try:
        from engram import frames_gate as _gate, trace as _trace
        hook = _hook_stdin()
        sid = _hook_session(root, hook)            # the door, never the host's id
        if not sid:
            _logs.get("frames").warning("pre-compact: no session id from the door (the payload named none, or the "
                                        "session chain was busy) — no checkpoint recorded")
            return project or ""
        answer = project or session.project_for_session(root, sid)
        _trace.append(sid, "compact", {"trigger": hook.get("trigger", "")})
        _gate.enqueue_checkpoint(sid, answer, problem=f"session {sid[:8]} compacted; frame what it has finished")
        _gate.record_checkpoint(sid)
    except Exception as exc:                    # noqa: BLE001 — a hook may never break the compaction
        _logs.swallowed("frames", "recording a checkpoint at a compaction", exc, advisory=False)
    return answer


def cmd_pre_compact(root: Path, project: str | None) -> int:
    """`engram pre-compact` — REFRESH the frame while the context that explains it still exists."""
    import time as _time
    from engram import superarc as _superarc, telemetry as _telemetry
    from engram.store import Store as _Store
    # THE HOOK SAYS HOW LONG EACH HALF TOOK. It has a 30-second limit and nothing else records its
    # time: the terminal keeps no hook record for this moment. The first half says its time BEFORE the second starts,
    # so a run cut in the second half leaves one row and no second, and a reader of the rows can count those.
    _run, _t0 = f"{_time.time_ns()}-{os.getpid()}", _time.perf_counter()
    project = _checkpoint_at_compaction(root, project)  # first: it is the cheap, load-bearing half
    _telemetry.record(_Store(root), PRE_COMPACT_EVENT,
                      {"run": _run, "phase": "checkpoint", "ms": int((_time.perf_counter() - _t0) * 1000)})
    if not project:
        # No session (the door counted it), or one no open sealed a project for — there is no
        # project this compaction belongs to, and refreshing the cwd's would be the defect itself: the directory's
        # project in place of the session's.
        print("engram pre-compact: no session project — frame NOT refreshed")
        return 0
    _t1, _frame = _time.perf_counter(), "refreshed"
    try:
        _superarc.build(root, project)
        path = Path(root) / "pages" / f"{_superarc.page_name(project)}.md"
        # ⚠️ One line, and it goes to the DEBUG LOG by contract — never a payload. Enough to tell a
        # refresh that ran from one that failed, which is the only question this event can answer.
        print(f"engram pre-compact: frame refreshed for `{project}`"
              f"{' — ' + path.name if path.exists() else ' — NOT WRITTEN'}")
    except Exception as exc:      # noqa: BLE001 — a failed refresh must not block the compaction
        from engram import logs as _logs
        _logs.swallowed("arc", "refreshing the superarc before a compaction", exc)
        print("engram pre-compact: frame refresh FAILED — see ~/.engram/engram.log")
        _frame = "failed"
    _telemetry.record(_Store(root), PRE_COMPACT_EVENT,
                      {"run": _run, "phase": "frame", "ms": int((_time.perf_counter() - _t1) * 1000), "frame": _frame})
    return 0


def cmd_arc_so_far(root: Path, project: str | None, did: str | None, next_: str | None,
                   priority: str | None, priority_source: str | None, tripwire: str | None,
                   closes: str | None, session_id: str | None,
                   also: str | None = None, avoid: str | None = None,
                   confirm: str | None = None) -> int:
    """`engram arc-so-far` — save THIS session's arc mid-flight."""
    return _write_arc(root, project, did, next_, priority, priority_source, tripwire,
                      closes, session_id, also=also, avoid=avoid, confirm=confirm)


class AmbiguousSession(Exception):
    """More than one live session could be meant, so NONE is chosen."""

    def __init__(self, project: str, ids: list[str]):
        self.project, self.ids = project, ids
        super().__init__(f"{len(ids)} live sessions for {project or 'this project'}")


def _resolve_session_id(root: Path, project: str) -> str:
    """This device's OPEN session for `project` — engram's own minted id."""
    from engram.chain import Chain
    from engram.store import Store
    from engram import session as _session
    records = [s for s in _session.sessions_from(Chain(Store(root).chain_path("session")))
               if not s.end and (not project or s.project == project)]
    if len(records) <= 1:
        return records[-1].id if records else ""
    # More than one is open. Only LIVE ones are real contenders.
    live = _open_sessions(root)
    contenders = [s.id for s in records if s.id in live]
    if len(contenders) == 1:
        return contenders[0]
    if not contenders:
        return ""                    # all of them are presumed dead: nothing to write for
    raise AmbiguousSession(project, sorted(contenders))


def cmd_save(root: Path, kind: str, values: dict, project: str | None, force: bool,
             context: str = "") -> int:
    """`engram save <kind> --slot …` — the fast capture path."""
    from engram import authoring
    try:
        _receipt: dict = {}
        path = authoring.save_typed(root, kind, values, project=project, force=force,
                                    context=context, writer=schema.WRITER_OPERATOR, receipt=_receipt)
    except authoring.MissingSlots as exc:
        print(f"engram save {kind}: missing {', '.join(exc.slots)}", file=sys.stderr)
        return 2
    except authoring.DuplicatePage as exc:
        # The exception's message is the whole refusal: what happened, the one command, the way out. It is said
        # for the door this command was run through: the tool server marks its children, and a caller there
        # is told that door's forms.
        print(f"engram save {kind}: {exc.said(tool_door=bool(os.environ.get(authoring.TOOL_DOOR_ENV)))}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"engram save: {exc}", file=sys.stderr)
        return 2
    _lessons_mod.note_saved(root, path)
    # the receipt says exactly what is DURABLE (written + sealed) and what is only queued.
    print(f"saved [[{path.stem}]] ({kind}, provisional) · sealed seq {_receipt.get('seq')} · "
          f"queued: {', '.join(_receipt.get('queued') or []) or 'nothing'}")
    return 0


def cmd_observe(root: Path, command: str | None = None, exit_code: int | None = None) -> int:
    """`PostToolUse[Bash]` — a `command` engram CONFIRMS ITSELF by running successfully."""
    from engram import schema
    hook: dict = {}
    hooked = command is None or exit_code is None
    if hooked:
        hook = _hook_stdin()
        tool_input = hook.get("tool_input") or {}
        command = command if command is not None else str(tool_input.get("command") or "")
        if exit_code is None:
            response = hook.get("tool_response") or {}
            # Claude Code has used several shapes here across versions; absence must mean "unknown",
            # never "success" — confirming on an unknown exit status would manufacture evidence.
            for key in ("exit_code", "exitCode", "returncode", "status"):
                if isinstance(response, dict) and isinstance(response.get(key), int):
                    exit_code = response[key]
                    break
    _sid_obs = _hook_session(root, hook) if hooked else session.current(root)
    if hooked and not _sid_obs:
        return 0                                   # the door counted it; nothing session-keyed is written
    if command:
        from engram import trace as _trace
        _trace.append(_sid_obs, "PostToolUse[Bash]",
                      {"command": command, "exit_code": exit_code})
    # ── A COMMIT THIS SESSION MADE IS A COMPLETION — sealed here, where it happens ─────────────
    # Above the exit gate on purpose: the harness never carries an exit status, so `seal_commit` proves the
    # commit from the repo itself (a fresh HEAD nobody has sealed), not from a status this hook does not get.
    if command and _sid_obs:
        try:
            from engram import work as _work
            # the completion is THIS SESSION's, so it carries the session's project; the repo the
            # commit landed in is `base`, a different fact.
            _work.seal_commit(root, _sid_obs, session.project_for_session(root, _sid_obs),
                              str(hook.get("cwd") or Path.cwd()), command,
                              started=_work.take_call(str(hook.get("tool_use_id") or "")) if hooked else None)
        except Exception as exc:                   # noqa: BLE001 — a hook may never interrupt the work
            from engram import logs as _logs
            _logs.swallowed("work", "sealing a commit as a completion", exc, advisory=False)
    # a terminal whose payload STATES success keeps this door. Claude Code's does not: its verdict
    # is in the transcript, and the `Stop` capture confirms from there (`_harvest_tool_outcomes`) through the same function.
    if command and exit_code == 0:
        matched = _confirm_observed(root, _sid_obs, command)
        if matched:
            print(f"engram: confirmed {matched} command engram(s) by observation")
    return 0


def _confirm_observed(root: Path, _sid_obs: str, command: str) -> int:
    """A command SUCCEEDED in this session — confirm what it confirms, where the verdict is known."""
    store = Store(root)
    matched = 0
    from engram import commands as _commands
    from engram.store import parse_page as _parse_page

    # the ONE door. This read `_open_sessions`, the LIVENESS gate, which drops closed
    # sessions and answers 21% of the time — plausibly, which is why nothing caught it.
    _project = session.project_for_session(root, _sid_obs)
    _candidate = _commands.lookup(root, command.strip(), _project)
    from engram.advise import ledger as _ledger0

    _sid0 = _sid_obs
    from engram import pending as _pending_obs
    # a page saved moments ago is not in the command tree until the drain; it is still checked, by the SAME
    # exact-match rules below, so running a command right after saving its page confirms it.
    _names = sorted({n for n in ({_candidate} if _candidate else set()) if n}
                    | _ledger0.offered(store, _sid0) | set(_pending_obs.pending_pages(root)))
    # the KIND declares how its claim is observed; this no longer knows any kind
    # by name. Naming one kind inline is why six of seven primitives had no outcome and
    # nothing reported it: a default standing in for a decision.
    for _name in _names:
        _path = store.pages_dir / f"{_name}.md"
        if not _path.exists():
            continue
        page = _parse_page(_path)
        _spec = schema.OUTCOMES_BY.get(page.kind)
        if _spec is None:
            continue                               # declared as having no observable outcome
        _watched = schema.parse_slots(page.kind, page.body).get(_spec.slot, "").strip()
        if not _watched:
            continue
        # EXACT for a `command`, because its attestation asserts *this invocation happened* and a
        # substring would assert one that did not. CONTAINS for an `infra` answer, which is embedded
        # in a larger command — the OFFER GATE below carries the precision there.
        if _spec.match == "exact" and _watched != command.strip():
            continue
        if _spec.match == "backticked":
            # the card's own command, EXACT: a backticked span of the action slot equal to what ran.
            import re as _re_b
            if command.strip() not in {c.strip() for c in _re_b.findall(r"`([^`\n]+)`", _watched)}:
                continue
        if _spec.match == "value":
            # STRUCTURAL, not a threshold: a token that is not a plain word is a value. An answer
            # with none is unmeasurable and records nothing, rather than guessing.
            import re as _re

            _vals = {v for v in _re.findall(r"[A-Za-z0-9_./:-]{3,}", _watched) if not v.isalpha()}
            if not _vals or not any(v in command for v in _vals):
                continue
        run = _watched
        from engram.advise import ledger as _ledger

        _sid = _sid_obs
        if page.name in _ledger.offered(store, _sid) and page.name not in _ledger.acted(store, _sid):
            _ledger.record_acted(store, page.name, _sid,
                                 _ledger.offer_attribution(store, page.name, _sid))
        if not _spec.attests:
            continue                               # acted on, never attested (`schema.Outcome.attests`)

        h = page_hash(page)
        chain = Chain(store.chain_path("attest"))
        # the method comes from `schema.confirms_by`, so the declaration and the behaviour
        # cannot disagree. Hardcoding the literal here is what let the table claim `tested` (weight 6)
        # for evidence the product correctly sealed at `observed` (3) for weeks.
        _method, _evidence = schema.confirms_by("command")
        from engram import attest as _attest
        payload = _attest.encode(_method, _evidence, h)
        if chain.sealed(page.name, payload):       # idempotent: running it twice is one attestation
            continue
        chain.append("attest", page.name, payload)
        matched += 1
    return matched


def cmd_reframe(root: Path, session_id: "str | None", reason: str, given_up: bool = False) -> int:
    """`engram reframe --session <id> --reason <text>` re-opens one session for framing; `engram reframe
    --given-up --reason <text>` gives everything that used all its attempts another round.
    """
    from engram import exits as _exits, frames as _frames
    if given_up == bool(session_id):
        print("reframe: name ONE of `--session <id>` and `--given-up`", file=sys.stderr)
        return _exits.BAD_REQUEST
    if given_up:
        done = _frames.reopen_given_up(root, reason)
        print(f"reframe: {done['sessions']} session(s) re-opened ({done['queued']} framing job(s) queued) · "
              f"{done['frames']} frame(s) offered to the distillation again")
        return 0
    queued = _frames.reopen(root, session_id, reason)
    print(f"reframe {session_id[:8]}: earlier verdicts cleared; framing job {'queued' if queued else 'NOT queued (framing is off)'}")
    return 0


def cmd_used(root: Path, page: str, session_id: str | None) -> int:
    """`engram used <page>` — declare that a surfaced card was USED without needing the page."""
    from engram.advise import ledger
    ledger.record_use(Store(root), page, session_id or session.current(root))
    # for a kind whose outcome is ACTING ON THE CARD (`schema.Outcome.attests` False), the agent saying
    # the card changed what it did IS that act — counted once, and only for a card this session was offered.
    try:
        from engram.store import parse_page as _pp
        _s = Store(root)
        _sid_u = session_id or session.current(root)
        _p = _s.pages_dir / f"{page}.md"
        _spec_u = schema.OUTCOMES_BY.get(_pp(_p).kind) if _p.exists() else None
        if (_spec_u is not None and not _spec_u.attests and page in ledger.offered(_s, _sid_u)
                and page not in ledger.acted(_s, _sid_u)):
            ledger.record_acted(_s, page, _sid_u, ledger.offer_attribution(_s, page, _sid_u))
    except Exception as exc:                       # noqa: BLE001 — a declaration may never fail the command
        from engram import logs as _logs
        _logs.swallowed("advise", f"recording `used` on {page} as acted", exc, advisory=True)
    print(f"noted: {page} was useful (declared, not observed)")
    return 0


def cmd_store_path(root: Path) -> int:
    """Print the store root this invocation resolved to — the ONE resolver, reachable from a shell."""
    print(root)
    return 0


def cmd_daemon(root: Path, interval: float | None, max_ticks: int | None) -> int:
    """Run the maintenance daemon. `--interval` PINS the cadence; without it the daemon follows the store's
    `daemon_interval` and re-reads it every cycle.
    """
    from engram.daemon import AlreadyHeld, run
    try:
        n = run(root, interval=interval, max_ticks=max_ticks)
    except AlreadyHeld as refused:
        print(refused, file=sys.stderr)
        return 2
    print(f"daemon ran {n} ticks")
    return 0


def cmd_watchdog(root: Path) -> int:
    """Start this store's daemon if it is not running; silent when it is. What the crontab line runs."""
    from engram import persist
    persist.watchdog(root)
    return 0


#: what a command returns when the optional part it needs is not installed: neither a fault it found (1)
#: nor a wrong argument (2).
EXTRA_MISSING_EXIT = 3


def _extra_missing(extra: str, what: str) -> bool:
    """Is the optional part `extra` absent? Then SAY so, with the command that adds it: the caller returns
    `EXTRA_MISSING_EXIT`, where it used to end in a traceback.
    """
    from engram import extras as _extras
    if _extras.installed(extra):
        return False
    print(f"{what} needs the optional part `{extra}`, and it is not installed. Add it: `{_extras.hint(extra)}`")
    return True


def cmd_extras(root: Path, action: "str | None", names: "list[str] | None" = None) -> int:
    """`engram extras`: the optional parts of this install. Bare: which are installed. `add <name>…`:
    install them into the Python this engram runs on, and remember the choice. `restore`: add back what
    this machine chose (the installer calls it on a new version, so an update keeps them).
    """
    from engram import extras as _extras
    if action == "add":
        code = _extras.add(list(names or []))
        if code == 0 and not config.load(root).enables("embeddings") and {"embeddings", "anchor"} & set(names or []):
            print("  `embeddings` and `anchor` are used under `profile = full`, and this store's profile is "
                  f"`{config.load(root).profile}`. `engram config-set profile full` turns them on, and the model with them.")
        return code
    if action == "restore":
        return _extras.restore()
    print("The optional parts of engram on this machine:")
    for line in _extras.status():
        print(line)
    return 0


def cmd_anchor(root: Path, stamp: bool) -> int:
    from engram import anchor as anc
    from engram.preflight import have_module
    if stamp and not have_module("opentimestamps"):
        # an optional prereq missing must be EXPLAINED, not a silent None. The genesis block
        # still seals LOCALLY (that never needed opentimestamps) — only the Bitcoin stamp is skipped.
        from engram import extras as _extras
        print("note: the `opentimestamps` package is not installed — sealing the genesis block "
              f"LOCALLY only, without the Bitcoin stamp. Add the client: `{_extras.hint('anchor')}`")
        stamp = False
    result = anc.anchor(Store(root), stamp=stamp)
    print(f"root: {result['root']}")
    print(f"chains: {result['chains']}")
    print(f"ots: {result['ots'] or '(not stamped)'}")
    return 0


def cmd_anchor_status(root: Path, given: "str | None") -> int:
    """What the proofs HOLD. With a root: that root's verdict. With none: every sealed root, counted, and
    the ones that are not confirmed listed. Exit 1 on a fault (a proof gone, unreadable, or pending past
    its window), 2 for an argument that is no root on record, 3 when there are roots and the timestamp
    client is not installed.
    """
    from engram import anchor as anc
    store = Store(root)
    if anc.sealed_roots(store) and _extra_missing("anchor", "Reading a Bitcoin proof"):
        return EXTRA_MISSING_EXIT

    def _row(v: dict) -> str:
        mark = {"CONFIRMED": "✓", "PENDING": "·"}.get(v["verdict"], "🚨")
        return f"  {mark} {v['root']} {v['verdict']:9} {v['detail']}"

    if given is not None:
        root_hex = anc.resolve_root(store, given)
        if root_hex is None:
            print(f"{given!r} is not a root this store has anchored ({len(anc.sealed_roots(store))} on record). "
                  "`engram anchor-status` with no root lists what is.")
            return 2
        v = anc.attestation_verdict(store, root_hex)
        print(_row(v))
        return 1 if v["fault"] else 0
    s = anc.summary(store)
    if not s["roots"]:
        print("nothing anchored yet — `engram anchor` seals the first root")
        return 0
    parts = [f"{s['roots']} anchored root{'s' if s['roots'] != 1 else ''}",
             f"{s['confirmed']} confirmed in Bitcoin" + (f" (blocks {s['blocks'][0]} … {s['blocks'][1]})" if s["blocks"] else "")]
    if s["pending"]:
        parts.append(f"{s['pending']} pending")
    if s["faults"]:
        parts.append(f"{s['faults']} at fault")
    print(" · ".join(parts))
    for v in s["rows"]:
        print(_row(v))
    return 1 if s["faults"] else 0


def _typed_value(name: str) -> str:
    """The value of a secret: from a hidden prompt when a person is there, else from stdin, without its
    last line end.
    """
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass(f"value of {name}, one line (what you type stays hidden): ")
    return sys.stdin.read().removesuffix("\n").removesuffix("\r")


def _yes(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def cmd_secret(root: Path, args) -> int:
    """`engram secret add | list | run | copy | remove`. No path here prints a value."""
    from engram import secret_use, secrets_at_rest as sar
    op = args.secret_cmd
    try:
        if op == "add":
            if args.value:
                raise ValueError(sar.DOOR)
            stored = any(s.name == args.name for s in sar.stored(root))
            replace = args.replace or (stored and sys.stdin.isatty() and _yes(f"{args.name} is stored. Replace its value?"))
            if stored and not replace and sys.stdin.isatty():
                print("nothing changed")
                return 0
            value = _typed_value(args.name)
            sar.add(root, args.name, value, about=args.about, project=args.project, replace=replace)
            print(f"stored {args.name}, encrypted. A program gets it as ${sar.variable(args.name)}:\n"
                  f"    engram secret run {args.name} -- <command>\n"
                  f"Only {sar.key_path()} opens it, and no backup holds that file: keep a copy of it.")
            print("Engram takes this value out of what it records from now on. Was it typed into a conversation before? "
                  "`engram redact-keys` finds it there." if sar.recognisable(value) else
                  "It is short or a plain word, so engram does not recognise it in a text and cannot take it out there.")
        elif op == "list":
            held, shut = sar.stored(root), sar.unopened(root)
            for s in held:
                print(f"{s.name} · ${sar.variable(s.name)} · {s.project} · {s.changed}" + (f" · {s.about}" if s.about != s.name else "")
                      + (f" · ⚠ does not open: {shut[s.name]}" if s.name in shut else ""))
            print(f"{len(held)} secret(s). Values are never shown." if held else
                  "no secret is stored. A person stores one with: engram secret add <name>")
        elif op == "run":
            names, dashes, command = args.what, "", []
            if "--" in args.what:
                at = args.what.index("--")
                names, dashes, command = args.what[:at], "--", args.what[at + 1:]
            if not (names and dashes and command):
                print("engram secret run <name> [<name> …] -- <command>   (VAR=<name> chooses the variable)", file=sys.stderr)
                return 2
            env = {}
            for what in names:
                var, eq, name = what.partition("=")
                env[var if eq else sar.variable(what)] = sar.value_of(root, name if eq else what)
            return secret_use.run(command, env)
        elif op == "copy":
            secret_use.copy(sar.value_of(root, args.name))
            print(f"{args.name} is on your clipboard, if your terminal allows it. Copy something else when you are done.")
        elif op == "remove":
            sar.find(root, args.name)
            if not (args.yes or (sys.stdin.isatty() and _yes(f"Delete the stored value of {args.name}? It cannot be brought back."))):
                print("nothing removed" + ("" if sys.stdin.isatty() else ": without a person at the terminal it needs --yes"), file=sys.stderr)
                return 2
            sar.remove(root, args.name)
            print(f"removed {args.name}")
    except sar.NoSuchSecret as exc:
        print(f"engram secret: no secret is named {exc.args[0]!r}; `engram secret list` names them", file=sys.stderr)
        return 2
    except sar.SecretUnavailable as exc:
        print(f"engram secret: {exc}", file=sys.stderr)
        return 3
    except (ValueError, secret_use.NotAPerson) as exc:
        print(f"engram secret: {exc}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):        # silent-ok: said below; the person left the question
        print("\nengram secret: nothing changed", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"engram secret: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_backup(root: Path, out: str | None, verify: bool = True) -> int:
    """Snapshot the store, then PROVE the snapshot restores."""
    from engram import vault
    path = vault.backup(Store(root).root, Path(out) if out else None)
    print(f"encrypted backup -> {path} (key: {vault.key_path()})")
    if not verify:
        return 0
    report = vault.verify(path)
    if not report["ok"]:
        print(f"🚨 the snapshot does NOT restore: {report['error']}")
        return 1
    print(f"  ✓ verified: restores {report['pages']} pages ({report['bytes']:,} B)")
    # the escrow warning belongs where someone actually sees it — a doc nobody opens does not
    # protect anyone. The key lives on the same machine as the store, i.e. the machine the backups
    # exist to survive; without it a snapshot is unreadable ciphertext, not merely hard to recover.
    print(f"  🔑 this snapshot is WORTHLESS without {vault.key_path()} — copy that key off this "
          f"machine, once, out of band.")
    # A backup archives the store only. The key that opens a `secret` page's value is this machine's, in no snapshot:
    # a stolen snapshot with its key opens no secret. The price is said here, where the person making a backup reads it.
    from engram import secrets_at_rest
    held = secrets_at_rest.held(Store(root).root)
    if held:
        print(f"  🔑 this store holds {held} secret page{'' if held == 1 else 's'}, and a secret opens only with "
              f"{secrets_at_rest.key_path()}, which is NOT in this snapshot: keep a copy of that key too.")
    return 0


def cmd_ideas(root: Path, search: str | None, limit: int, synth: bool = False) -> int:
    """Surface ideas WITH their neighbours."""
    from engram import links, router
    store = Store(root)
    ideas = [p for p in store.pages() if p.namespace == "ideas"]
    if search:
        idx = store.index_path_for("ideas")
        if not idx.exists():
            store.build_index()
        names = set(router.select(idx.read_text(encoding="utf-8"), search, k=limit, authority={}))
        ideas = [p for p in ideas if p.name in names]
        if not ideas:
            print(f"no idea matches {search!r}")
            return 0
    else:
        ideas = ideas[:limit]

    from engram import ideation
    candidates = ideation.synthesize(root, limit=3) if synth else []
    print(f"{len(ideas)} idea(s)" + (f" matching {search!r}" if search else "") + ":")
    for p in ideas:
        print(f"\n▸ [[{p.name}]] — {p.summary}")
        for other, score in links.related(store, p.name):
            print(f"    ↳ related: [[{other}]] ({score:.2f})")

    if candidates:
        # Visibly marked, never blended in: neither of us had these thoughts.
        print(f"\n🔀 {len(candidates)} SYNTHESISED candidate(s) — origin: synthesized, not recorded "
              f"anywhere until you promote one:")
        for cand in candidates:
            print(f"  [{cand.id}] {cand.text}")
            print(f"        from: {', '.join(cand.sources)}")
        print("  `engram idea-promote <id>` turns one into a real idea (origin: joint).")
    return 0


def cmd_idea_promote(root: Path, candidate_id: str, project: str | None) -> int:
    """Promote a synthesised candidate to a real idea — a PERSON chose it (`origin: joint`)."""
    from engram import ideation
    for cand in ideation.synthesize(root, limit=20):
        if cand.id == candidate_id:
            page = ideation.promote_candidate(root, cand, project or _projects.resolve_here(root))
            print(f"promoted -> {page}")
            return 0
    print(f"no candidate {candidate_id!r} — candidates are DERIVED, so regenerate with "
          f"`engram ideas --synthesize` and use a current id")
    return 1


def cmd_redact_keys(root: Path, apply: bool) -> int:
    """The vendors' keys that stand in saved pages: listed, and with `--apply` taken out. Never prints one."""
    from engram import redact_keys as _rk, secrets_at_rest as _sar
    found = _rk.find(root)
    left = 0
    for f in found:
        if f.secret:
            left += 1
            print(f"  {f.path.relative_to(root)} · a value in plain text beside the stored secret {f.secret!r}, kept because it "
                  f"may be the one in use: store the right one with `engram secret add {f.secret} --replace`")
            continue
        print(f"  {f.path.relative_to(root) if root in f.path.parents else f.path} · " + ", ".join(f"{n} {who}" for who, n in sorted(f.whose.items())))
        if apply:
            try:
                _rk.clean(root, f.path)
            except (_rk.ChangedMeanwhile, FileNotFoundError):
                left += 1
                print("    ⚠ written by another process meanwhile, so left as it is: run this again")
    shut, busy = _sar.unopened(root), _rk.left_alone(root)
    for name, why in shut.items():
        print(f"  ⚠ the stored secret {name!r} does not open, so its value was not looked for: {why}")
    for p, why in busy:
        print(f"  ⚠ {p} holds one and was left: {why}")
    if not found:
        print("redact-keys: no other saved file holds one" if shut or busy else
              "redact-keys: nothing saved here holds a key with a vendor's own shape, or a stored secret")
        return 1 if shut or busy else 0
    print(f"redact-keys: {len(found) - left} file(s) " + ("cleaned, each key replaced by its category"
          if apply else "hold a key (DRY RUN — nothing written; --apply to take the keys out)"))
    print("  This cleans the store, not the key: a backup made before and the terminal's own transcript still hold it. "
          "Make each key invalid where it was issued.")
    return 1 if shut or busy or (apply and left) else 0


def cmd_repair_capture(root: Path, session_id: str | None, apply: bool) -> int:
    """The ONE door for repairing what the per-session capture cursor corrupted."""
    from collections import Counter
    from engram import digest as _digest
    from engram import frames as _frames
    sessions = [session_id] if session_id else _live_page_sessions(root)
    verdicts: Counter = Counter()
    late = 0
    for sid in sessions:
        r = _digest.repair_capture(root, sid, apply=apply)
        verdicts[r["verdict"]] += 1
        late += r.get("reappended", 0)
        if r["verdict"] == "repaired":
            print(f"  repaired {sid[:8]}: {r['reappended']} re-appended; assistant turns {r['before']} -> {r['after']}")
    retired = [] if session_id else _frames.retire_over_bound(root, apply=apply)
    for name in retired:
        print(f"  retired {name}")
    mode = "applied" if apply else "DRY RUN — nothing written; --apply to write"
    print(f"repair-capture ({mode}): {dict(verdicts)} · {late} re-appended turns · {len(retired)} over-bound frame(s) retired")
    return 0


def _live_page_sessions(root: Path) -> list[str]:
    """Every live `discussion` page's session — the scope of both capture repairs."""
    out = []
    for p in sorted(Store(root).pages_dir.glob("discussion-*.md")):
        head = _paths.read_head(p, 600).split("\n---", 1)[0]
        if "\nfidelity: live" in head and (m := re.search(r"^session:\s*(\S+)", head, re.M)):
            out.append(m.group(1))
    return out


def cmd_rebuild_capture(root: Path, session_id: str | None, apply: bool, also_from: str | None = None) -> int:
    """Rebuild every live page whose transcript-derived half DIVERGES from its source, tool turns included."""
    from collections import Counter
    from engram import digest as _digest
    verdicts: Counter = Counter()
    added = removed = 0
    graft = None
    if also_from:                                  # one page's hook turns grafted from ANOTHER page
        if not session_id:
            print("repair-capture: --also-from grafts onto ONE page — name it with --session", file=sys.stderr)
            return 2
        graft = Path(root) / "pages" / f"{also_from.removesuffix('.md')}.md"
        if not graft.exists():
            print(f"repair-capture: no page named {also_from!r}", file=sys.stderr)
            return 2
    for sid in ([session_id] if session_id else _live_page_sessions(root)):
        r = _digest.rebuild_capture(root, sid, apply=apply, also_from=graft)
        verdicts[r["verdict"]] += 1
        added += r.get("added", 0)
        removed += r.get("removed", 0)
        if r["verdict"] in ("rebuilt", "refused"):
            print(f"  {sid[:8]}: {r['verdict']} · +{r.get('added', 0)} −{r.get('removed', 0)}"
                  + (f" · would still read {r['after']}" if r["verdict"] == "refused" else ""))
    mode = "applied" if apply else "DRY RUN — nothing written; --apply to write"
    what = "turns (grafted user/tool + rebuilt assistant)" if graft else "assistant turns"   # say what moved
    print(f"repair-capture --rebuild ({mode}): {dict(verdicts)} · +{added} −{removed} {what}")
    return 1 if verdicts.get("refused") else 0


def cmd_dedupe_capture(root: Path, session_id: str | None, apply: bool) -> int:
    """Remove EXACTLY the copied assistant turns from live pages, applied only once PROVEN FAITHFUL."""
    from collections import Counter
    from engram import digest as _digest
    from engram import session as _session
    starts = {r.id: r.start for r in _session.sessions_from(Chain(Store(root).chain_path("session")))}
    every = _live_page_sessions(root)
    measured = {sid: _digest.dedupe_capture(root, sid) for sid in every}
    control = {sid: r for sid, r in measured.items() if r["verdict"] in ("clean", "deduplicated")
               and (starts.get(sid) or "9999") < _digest.VENDOR_COPIES_FROM}
    control_div = sum(r["page_only"] + r["source_only"] for r in control.values())
    targets = [session_id] if session_id else every
    verdicts: Counter = Counter()
    copies = divergence = 0
    for sid in targets:
        r = measured.get(sid) or _digest.dedupe_capture(root, sid)
        verdicts[r["verdict"]] += 1
        copies += r.get("copies", 0)
        div = r.get("page_only", 0) + r.get("source_only", 0)
        divergence += div
        if r.get("copies") or div:
            print(f"  {sid[:8]}: {r['verdict']} · {r.get('copies', 0)} copies · divergence {div} "
                  f"(page-only {r.get('page_only', 0)}, source-only {r.get('source_only', 0)})")
    faithful = bool(control) and control_div == 0
    print(f"control: {len(control)} page(s) opened before {_digest.VENDOR_COPIES_FROM} · divergence {control_div} · "
          + ("FAITHFUL" if faithful else "NOT PROVEN — nothing may be applied"))
    if apply and not faithful:
        print("repair-capture --duplicates: REFUSED — the comparator is not proven faithful; nothing written")
        return 3          # a refusal is 3 — 1 means it broke, and a caller would retry what can never succeed
    if apply:
        for sid in targets:
            _digest.dedupe_capture(root, sid, apply=True)
    mode = "applied" if apply else "DRY RUN — nothing written; --apply to write"
    print(f"repair-capture --duplicates ({mode}): {dict(verdicts)} · {copies} copies · divergence {divergence}")
    return 0


def cmd_transcript(root: Path, name: str | None, search: str | None) -> int:
    """Retrieve EPISODIC memory deliberately."""
    from engram import router
    store = Store(root)
    if search:
        idx = store.index_path_for("episodes")
        if not idx.exists():
            store.build_index()
        names = router.select(idx.read_text(encoding="utf-8"), search, k=5, authority={})
        kw = store.keyword_index_path_for("episodes")
        if not names and kw.exists():
            names = router.select(kw.read_text(encoding="utf-8"), search, k=5, authority={})
        if not names:
            if not kw.exists():
                print(f"no session matches {search!r} in the lede index — and the transcript KEYWORD "
                      f"index is PENDING (not yet built), so this is an INCOMPLETE answer, not an "
                      f"absence. The daemon builds it on the slow lane; `engram reindex` builds it "
                      f"now.", file=sys.stderr)
                return 2
            print(f"no session matches {search!r}")
            return 1
        print(f"{len(names)} session(s) matching {search!r}:")
        for n in names:
            print(f"  [[{n}]]")
        print("\n`engram transcript <name>` to read one in full.")
        return 0

    if not name:
        print("give a session name, or --search <text> to find one")
        return 1
    path = store.page_path(name)
    if path is None:
        print(f"no such session: {name}")
        return 1
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_anchor_upgrade(root: Path) -> int:
    """Collect completed Bitcoin proofs, and REPORT every root's verdict."""
    from engram import anchor as anchor_mod
    if _extra_missing("anchor", "Collecting Bitcoin proofs"):
        return EXTRA_MISSING_EXIT
    store = Store(root)
    report = anchor_mod.upgrade_pending(store)
    print(f"checked {report['checked']} · upgraded {report['upgraded']} · already confirmed "
          f"{report['confirmed']}")
    for err in report["errors"][:5]:
        print(f"  ⚠ {err}")
    faults = 0
    for root_hex, _heads in anchor_mod.sealed_roots(store):
        v = anchor_mod.attestation_verdict(store, root_hex)
        mark = {"CONFIRMED": "✓", "PENDING": "·"}.get(v["verdict"], "🚨")
        faults += bool(v["fault"])
        print(f"  {mark} {v['root']} {v['verdict']:9} {v['detail']}")
    return 1 if faults else 0


def cmd_backup_verify(root: Path, enc: str | None) -> int:
    """Round-trip an existing snapshot: before this, nothing verified one."""
    from engram import vault
    target = Path(enc) if enc else vault.latest_path(Store(root).root)
    if not target.exists():
        print(f"no snapshot at {target}")
        return 1
    report = vault.verify(target)
    print(f"{'✓' if report['ok'] else '🚨'} {target}")
    print(f"  pages: {report['pages']} · bytes: {report.get('bytes', 0):,} · key: {report['key']}")
    if not report["ok"]:
        print(f"  error: {report['error']}")
    return 0 if report["ok"] else 1


def cmd_restore(enc: str, dest: str) -> int:
    from engram import vault
    print(f"restored -> {vault.restore(Path(enc), Path(dest))}")
    return 0


def cmd_daily(root: Path, stamp: bool) -> int:
    from engram.daemon import daily_boundary
    print(json.dumps(daily_boundary(root, stamp=stamp)))
    return 0


def cmd_atomize(root: Path, page: str) -> int:
    from engram import telemetry
    from engram.atomize import atomize
    store = Store(root)
    atoms = atomize(store, page)
    telemetry.record(store, "atomize", {"page": page, "atoms": len(atoms)})
    print(f"atomized {page} -> {len(atoms)} atoms: {', '.join(atoms) or '(too small to split)'}")
    return 0


def cmd_export_okf(root: Path, dest: str) -> int:
    from engram.okf import export_okf
    result = export_okf(Store(root), Path(dest))
    print(f"OKF bundle: {result['pages']} concepts -> {result['dest']}")
    return 0


def cmd_idea(root: Path, text: str, origin: str, project: str, status: str, implements: str | None) -> int:
    from engram import secrets as _secrets
    from engram.ideation import record_idea
    try:
        page = record_idea(root, text, origin, project, status, implements, writer="operator")
    except _secrets.CredentialRefused as exc:          # a deliberate save: refused whole, said once, nothing written
        print(f"engram idea: {exc}", file=sys.stderr)
        return 2
    print(f"idea recorded (origin={origin}, status={status}) -> {page}")
    from engram import telemetry
    telemetry.record(Store(root), "idea", {"origin": origin, "status": status, "project": project})
    return 0


def _default_store() -> Path:
    """Where the store lives when `--store` is not given — delegated to `config`."""
    from engram.config import default_store
    return default_store()


def _reach_the_user() -> None:
    """Line-buffer stdout, so output a human must ACT ON is never trapped in a buffer."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True)


def _survive_a_dead_pipe() -> None:
    """Make this process's EXIT STATUS independent of whether anyone is reading its output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (BrokenPipeError, OSError):
            try:
                os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
            except OSError:
                pass          # silent-ok: nothing left to do — the alternative is dying on exit


class _HookOutput:
    """A hook's stdout/stderr, where a reader that went away is SILENCE — never a raise mid-command."""

    def __init__(self, stream, label: str) -> None:
        self._stream = stream
        self._label = label
        self._gone = False

    def _reader_gone(self, exc: BrokenPipeError) -> None:
        if not self._gone:
            self._gone = True
            from engram import logs as _logs
            _logs.swallowed("cli", f"writing hook {self._label} — the reader closed it; the rest is dropped", exc)
        try:
            null = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null, self._stream.fileno())
            finally:
                os.close(null)                      # dup2 made the copy; the original descriptor is not needed
            self._stream.flush()                    # the stranded bytes drain into /dev/null
        except (OSError, ValueError) as again:      # no real FD (a test's capture object)
            from engram import logs as _logs
            _logs.swallowed("cli", f"silencing hook {self._label}", again)

    def write(self, text: str) -> int:
        try:
            return self._stream.write(text)
        except BrokenPipeError as exc:
            self._reader_gone(exc)
            return len(text)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except BrokenPipeError as exc:
            self._reader_gone(exc)

    def __getattr__(self, name: str):
        return getattr(self._stream, name)


HOOK_SPAWNED: frozenset[str] = frozenset({"digest-session"})
#: `session-end` left the contract (the hook only signals now), but a plugin copy installed before 0.1.30 still
#: wires it at SessionEnd, so it keeps the hook's output sink and failure log until those copies are gone.
HOOK_LEGACY: frozenset[str] = frozenset({"session-end"})

HOOK_SUBCOMMANDS: frozenset[str] = frozenset(
    sub.split()[0]                                  # `advise --stdin` is declared with its flag
    for _table in (_hooks_contract.REQUIRED, _hooks_contract.ADVISED)
    for _entries in _table.values() for sub, _why in _entries) | HOOK_SPAWNED | HOOK_LEGACY


def _hook_subcommand(argv: list[str] | None) -> str:
    """Which hook subcommand this invocation is, or `""`. Global flags and their values are skipped."""
    import sys as _sys
    argv = list(argv if argv is not None else _sys.argv[1:])
    skip = False
    for tok in argv:
        if skip:
            skip = False
            continue
        if tok.startswith("-"):
            skip = tok in ("--store",)          # the only global flag that takes a VALUE
            continue
        return tok if tok in HOOK_SUBCOMMANDS else ""
    return ""


def _log_hook_failure(subcommand: str, exc: BaseException) -> None:
    """Append `<ISO> <subcommand>: <traceback>` to `~/.engram/hooks.log`."""
    import datetime
    import traceback
    try:
        from engram import paths as _p
        from engram import quality as _q
        path = _q.hooks_log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip()
        with _p.open_private_append(path) as fh:
            fh.write(f"{stamp} {subcommand}: {detail}\n")
    except Exception:                          # silent-ok: see the docstring — never mask the real one
        pass


def main(argv: list[str] | None = None) -> int:
    """The console entrypoint. Thin on purpose: it exists so `_survive_a_dead_pipe` runs on EVERY exit
    path, including the early returns and the exception handlers, rather than on the ones somebody
    remembered. A guard you have to opt into is the guard that is missing when it matters.
    """
    from engram import portable as _portable_io
    _portable_io.utf8_stdio()       # a legacy (cp1252) console degrades a character, never crashes the command
    from engram.store import declare_product_run
    declare_product_run()           # this IS the product; the guard stands down
    _reach_the_user()               # before ANY command prints: a blocked ceremony is not silent
    sub = _hook_subcommand(argv)
    streams = (sys.stdout, sys.stderr)
    if sub:
        sys.stdout, sys.stderr = _HookOutput(sys.stdout, "stdout"), _HookOutput(sys.stderr, "stderr")
    try:
        return _run(argv)
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):            # silent-ok: nothing left to write to; the exit below is the answer
            pass
        return 0
    except BaseException as exc:
        # ⚖️ RE-RAISED, always. This records; it does not change what the host sees, because whether a
        # crashing hook should exit 0 is a separate decision from whether it should be visible.
        # A CLEAN exit (`--help`, `--version`: SystemExit 0) is not a failure and is not recorded.
        if sub and not (isinstance(exc, SystemExit) and exc.code in (0, None)):
            _log_hook_failure(sub, exc)
        raise
    finally:
        if sub:
            sys.stdout, sys.stderr = streams    # an in-process caller gets its own streams back
        _survive_a_dead_pipe()


UNPUBLISHED: frozenset[str] = frozenset({
    "signup", "login", "dashboard", "sync-init", "sync-push", "sync-pull", "sync-status",
    "sync-device", "sync-recover",
})

HELP_SHORT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("while you work", ("ask", "save", "extend", "note", "used", "missed", "arc-so-far",
                        "work-list", "work-claim", "work-done", "work-release", "transcript")),
    ("setup and health", ("init", "doctor", "stats", "config", "update", "backup")),
)
#: The ONE grouping of the command surface: `engram help --all` and the site's generated reference both read it
#: (`command_groups`). The hook-run commands are not named here — their group is derived (`HOOK_SUBCOMMANDS`).
COMMAND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Recall and writing", ("ask", "save", "note", "idea", "ideas", "idea-promote", "command", "extend", "atomize",
                            "rename", "retire", "title", "scope", "suggest-links", "arc-so-far", "used", "missed",
                            "judge")),
    ("Setup and health", ("init", "doctor", "stats", "help", "update", "extras", "store-path", "config", "config-get",
                          "config-set", "config-unset", "config-reload", "reindex", "lint", "oracle", "bootstrap", "migrate", "repair",
                          "repair-capture", "repair-projects", "redact-keys", "dedupe", "project", "dedupe-hooks",
                          "uninstall")),
    ("Backups and export", ("backup", "backup-verify", "restore", "export")),
    ("Integrity and trust", ("seal", "attest", "verify-chain", "anchor", "anchor-status", "anchor-upgrade",
                             "secret")),
    ("Sessions and capture", ("sessions", "transcript", "signature", "queue-framing", "reframe", "backfill-prompts",
                              "retract-continuation")),
    ("Parallel sessions", ("work-list", "work-claim", "work-done", "work-release")),
    ("Running it", ("mcp", "daemon", "watchdog", "daemon-call", "tick", "lane-run", "daily", "advisor-serve",
                    "arc-refresh", "derive-pending", "release", "telemetry")),
)
HOOK_GROUP = "Run by hooks, not by hand"
LEFTOVER_GROUP = "Everything else"


def _subcommands(ap: argparse.ArgumentParser):
    return next(a for a in ap._actions if a.dest == "cmd" and getattr(a, "choices", None))


def _offered(ap: argparse.ArgumentParser) -> dict[str, str]:
    """Every command the listing offers, in the order declared → its one-line help, whole."""
    return {a.dest: " ".join((a.help or "").split()) for a in _subcommands(ap)._choices_actions}


def command_groups(ap: argparse.ArgumentParser | None = None) -> list[tuple[str, list[str]]]:
    """Every offered command under one group title. A command no group names is never dropped: it is listed
    under `LEFTOVER_GROUP`, and a test fails while that group exists.
    """
    offered = _offered(ap or build_parser())
    hooks = [n for n in offered if n in HOOK_SUBCOMMANDS]     # derived from the hooks' one declaration
    seen, out = set(hooks), []
    for title, names in COMMAND_GROUPS:
        rows = [n for n in names if n in offered and n not in seen]
        seen.update(rows)
        if rows:
            out.append((title, rows))
    if hooks:
        out.append((HOOK_GROUP, hooks))
    leftover = [n for n in offered if n not in seen]
    if leftover:
        out.append((LEFTOVER_GROUP, leftover))
    return out


def _help_width() -> int:
    import shutil
    return min(max(shutil.get_terminal_size((100, 24)).columns, 70), 110) - 2


def _help_rows(names, helps: dict[str, str]) -> list[str]:
    import textwrap
    pad = max(len(n) for n in names) + 2
    out: list[str] = []
    for n in names:
        out.extend(textwrap.wrap(helps.get(n) or "", width=_help_width(), initial_indent=f"  {n:<{pad}}",
                                 subsequent_indent=" " * (pad + 2), break_long_words=False,
                                 break_on_hyphens=False) or [f"  {n}"])
    return out


def short_help(ap: argparse.ArgumentParser) -> str:
    """`engram --help` — the commands typed by hand, and where the rest is."""
    helps = _offered(ap)
    out = [ap.format_usage().rstrip(), "", ap.description or "", ""]
    for title, names in HELP_SHORT:
        out += [f"{title}:", *_help_rows([n for n in names if n in helps], helps), ""]
    fmt = ap._get_formatter()
    fmt.start_section("options")
    fmt.add_arguments(ap._optionals._group_actions)
    fmt.end_section()
    out += [f"every command ({len(helps)}), grouped:   engram help --all",
            "one command's options:         engram <command> -h",
            "", fmt.format_help().rstrip(), "",
            "getting started:",
            '  New here?  engram init  ->  engram ask "<your question>"']
    return "\n".join(out) + "\n"


def full_help(ap: argparse.ArgumentParser) -> str:
    """`engram help --all` — every offered command, under its group."""
    helps = _offered(ap)
    out = [f"engram — every command ({len(helps)}), grouped. One command's options: engram <command> -h", ""]
    for title, names in command_groups(ap):
        out += [f"{title}:", *_help_rows(names, helps), ""]
    return "\n".join(out)


class _TopParser(argparse.ArgumentParser):
    """The top-level parser: its help is the short one. Subcommands keep argparse's own."""

    def format_help(self) -> str:
        return short_help(self)


def cmd_help(ap: argparse.ArgumentParser, topic: str | None, everything: bool) -> int:
    if topic:
        choices = _subcommands(ap).choices
        if topic not in choices:
            print(f"engram: no command named {topic!r} — `engram help --all` lists every command", file=sys.stderr)
            return 2
        choices[topic].print_help()
        return 0
    print(full_help(ap) if everything else short_help(ap), end="")
    return 0


def _installed_version() -> str:
    """The version of the code this process runs: `engram.__version__`, its one home."""
    import engram
    return engram.__version__


def build_parser() -> argparse.ArgumentParser:
    """The `engram` command surface, as ONE object."""
    # `engram --help` is `short_help`: the commands typed by hand, the start-here line, and where the whole
    # list is. The list of every command is `engram help --all`.
    ap = _TopParser(
        prog="engram", description="A private, cross-project knowledge base for AI coding agents.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"engram {_installed_version()}")
    ap.add_argument("--store", type=Path, default=None,
                    help="the page store root. Default resolution order: $ENGRAM_STORE, "
                         "then `store` in ~/.engram/config.toml, then ~/.engram/store. "
                         "`engram store-path` prints the answer.")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=argparse.ArgumentParser)
    p_help = sub.add_parser("help", help="this list; `--all` for every command, grouped; or one command's options")
    p_help.add_argument("topic", nargs="?", default=None, metavar="command", help="show this command's options")
    p_help.add_argument("--all", action="store_true", help="list every command, grouped")
    p_init = sub.add_parser("init", help="one-command setup + self-test: create/harden the store, write config")
    p_init.add_argument("--projects", choices=["folder", "repo", "declared"], default=None,
                        help="how to tell projects apart. Omit to be asked, or to get "
                             "`repo` when running non-interactively")
    p_init.add_argument("--profile", choices=["minimal", "full"], default=None,
                        help="feature set: minimal = recall+lint+daemon, zero extra deps (a new store's default); "
                             "full = also LLM/embeddings/anchor where installed. Omitted on a store that exists, "
                             "the profile it has is kept")
    sub.add_parser("reindex", help="build index.md from the page store")
    from engram import opened as _opened
    p_ask = sub.add_parser("ask", help="recall: a question finds pages; a page's name or address opens it",
                           description=_opened.asking(router.ASK_TEXT_BUDGET_CHARS),   # built from the reader's one list
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    p_ask.add_argument("query", help="a question in your own words, or an address (above)")
    p_ask.add_argument("--project", default=None, metavar="PROJECT",
                       help="narrow to ONE project's pages: its name (or `owner/repo`), `here` for the "
                            "project of this folder, `box` for the pages scoped to this machine. `all` "
                            "(the default) is every project. With --kind, both apply. A name that is "
                            "no known project is refused with the names there are")
    p_ask.add_argument("--kind", action="append", metavar="KIND",
                       help="narrow to a KIND — repeatable. `--kind decision` answers *what did we "
                            "decide about X* with decisions instead of a mix. SCOPE, not ranking: it "
                            "changes what COMPETES, so the freed slots fill with the requested kind "
                            "rather than shrinking the answer. A scope nothing matches returns "
                            "NOTHING, never the whole store.")
    p_ask.add_argument("--threads", action="store_true",
                       help="TIER 3: also search `thread`s — CROSS-SESSION units, the "
                            "highest-level askable thing. Self-contained, so a thread answers without "
                            "pulling the frames underneath it. Excluded from the default path because "
                            "`ask` reads whole bodies.")
    p_ask.add_argument("--frames", action="store_true",
                       help="TIER 3: also search `session-frame`s — closed subarcs of past sessions"
                            ". Frames are raw session material and are excluded from the "
                            "default answer path, so this verb is how you reach them. An EXPLICIT "
                            "flag rather than a heuristic: any 'the answer looked weak' rule would be "
                            "a fitted constant. Fires automatically only when nothing else answered.")
    p_ask.add_argument("--session", metavar="ID",
                       help="return the pages of THAT CONVERSATION — its frames, "
                            "threads, discussion, arc and small engrams — instead of searching. Takes a session "
                            "id or a prefix of at least 8 characters, and FOLLOWS A RESUME: a conversation that "
                            "spans two sessions answers whole from either half. `query` is ignored with it, an "
                            "ambiguous prefix is refused rather than guessed, and an unknown session returns "
                            "nothing — never the whole store.")
    p_ask.add_argument("--from-advisor", action="store_true", dest="from_advisor",
                       help="attribute this read to an advisor card (its `pulled` stage) — the card's "
                            "own pull command sets it, so the attribution is observed, not claimed. A "
                            "BARE flag on purpose: the session is read from the environment rather than "
                            "embedded in the card, which would spend the card's token budget on a uuid")
    p_ask.add_argument("--text", action="store_true",
                       help="also print each cited page's own text, bounded "
                            "(`ask` is a PULL, under an explicit verb)")
    p_ask.add_argument("-k", type=int, default=None,
                       help="how many pages to return; defaults to config `ask_default_k`. "
                            "Exposed so the CLI can express what the MCP tool can: two "
                            "surfaces that cannot state the same request are not the same surface.")
    sub.add_parser("lint", help="health check the store")
    p_tel = sub.add_parser("telemetry", help="summarize Engram's own logged metrics")
    p_tel.add_argument("--report", action="store_true", help="markdown report instead of JSON")
    p_ss = sub.add_parser("session-start", help="autosearch context for a session (hook entrypoint)")
    p_ss.add_argument("--project", default=None, help="defaults to the current directory's name")
    sub.add_parser("seal", help="seal every page's current content into the hash chain ")
    p_rep = sub.add_parser("repair", help="quarantine torn chain tails and unreadable pages into `.torn` "
                                          "sidecars, sealing the fact on the chain; never deletes")
    p_rep.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    p_vc = sub.add_parser("verify-chain", help="check the hash chain is untampered ")
    p_vc.add_argument("--against-anchor", action="store_true",
                      help="also check against the Bitcoin-anchored roots — catches a full rewrite")
    p_at = sub.add_parser("attest", help="attest a page (--method) or CHECK for unbacked verified-claims")
    p_at.add_argument("page", nargs="?", default=None, help="page to attest; omit to check all pages")
    p_at.add_argument("--method", default=None, help="tested|traced|maker-confirmed|cross-ref|inferred-self")
    p_at.add_argument("--evidence", default=None, help="resolving evidence (file:line / registry claim-id)")
    p_so = sub.add_parser("session-open", help="record a session start on the session chain ")
    p_so.add_argument("--id", default=None)
    p_so.add_argument("--project", default=None)
    p_so.add_argument("--at", default=None, help="ISO timestamp; defaults to now")
    sub.add_parser("session-ending", help="SessionEnd hook: record the end as a request; the daemon closes the "
                   "session (answered on the fast path, before this parser loads)")
    p_se = sub.add_parser("session-end", help="SessionEnd hook: seal close AND auto-digest the transcript")
    p_se.add_argument("--id", default=None)
    p_se.add_argument("--transcript", default=None, help="defaults to the stdin hook's transcript_path")
    p_se.add_argument("--project", default=None, help="defaults to the stdin hook's cwd name")
    p_se.add_argument("--at", default=None)
    p_cu = sub.add_parser("session-catchup", help="SessionStart: digest sessions a crashed SessionEnd missed")
    p_cu.add_argument("--transcript", default=None, help="defaults to the stdin hook's transcript_path")
    p_cu.add_argument("--cap", type=int, default=3, help="max missed sessions to digest per start")
    sub.add_parser("sessions", help="report session durations, parallelism, and gaps ")
    p_wc = sub.add_parser("work-claim", help="claim a subsystem this session is touching (shared work ledger)")
    p_wc.add_argument("--id", default=None, help="session id; defaults to the stdin hook's session_id")
    p_wc.add_argument("--project", default=None, help="defaults to the stdin hook's cwd name")
    p_wc.add_argument("--subsystem", required=True, help="the file/module/arc being touched — the coordination key")
    p_wc.add_argument("--claim", default="", help="one line: what you are doing to it")
    p_wc.add_argument("--at", default=None, help="ISO timestamp; defaults to now")
    p_wd = sub.add_parser("work-done",
                          help="mark a claimed subsystem FINISHED — the boundary at which the arc "
                               "gate asks you for `did` and `next`")
    p_wd.add_argument("--id", default=None, help="session id; defaults to the stdin hook's session_id")
    p_wd.add_argument("--subsystem", required=True, help="the subsystem you claimed and have finished")
    p_wd.add_argument("--note", default="", help="one line: what was actually finished")
    p_wd.add_argument("--problem", default="", help="what was being solved — becomes the frame's problem")
    p_wd.add_argument("--ruled-out", dest="ruled_out", default="",
                      help="what was tried and ruled out on the way, ';;'-separated")
    p_wd.add_argument("--at", default=None, help="ISO timestamp; defaults to now")
    p_wr = sub.add_parser("work-release", help="release a subsystem this session no longer holds")
    p_wr.add_argument("--id", default=None)
    p_wr.add_argument("--subsystem", required=True)
    p_wr.add_argument("--at", default=None)
    p_wl = sub.add_parser("work-list", help="show live work claims across parallel sessions + flag CONTENTION")
    p_wl.add_argument("--project", default=None, help="scope to one project; default = all")
    p_wa = sub.add_parser("work-auto", help="auto-claim the worktree's uncommitted changes (git status)")
    p_wa.add_argument("--id", default=None, help="session id; defaults to the stdin hook's session_id")
    p_wa.add_argument("--project", default=None, help="defaults to the stdin hook's cwd name")
    p_wa.add_argument("--cwd", default=None, help="worktree to inspect; defaults to the hook cwd / current dir")
    p_wa.add_argument("--at", default=None, help="ISO timestamp; defaults to now")
    p_okf = sub.add_parser("export", help="export the store as an OKF v0.1 bundle")
    p_okf.add_argument("--okf", required=True, metavar="DIR", help="destination bundle directory")
    p_atom = sub.add_parser("atomize", help="split a coarse page into focused atoms")
    p_atom.add_argument("page")
    p_bs = sub.add_parser("bootstrap", help="seed the store from an existing CLAUDE.md/MEMORY.md tree")
    p_bs.add_argument("--from", dest="source", default=None,
                      help="the memory tree to import; defaults to ~/.claude")
    p_bs.add_argument("--project", default=None,
                      help="which project the imported knowledge belongs to. Derived from the source "
                           "when it is an encoded path that resolves; REQUIRED when it is not")
    p_cmd = sub.add_parser("command", help="capture a reusable command as a recallable engram")
    p_cmd.add_argument("command", help="the command line itself; credentials are REFUSED, not stored")
    p_cmd.add_argument("--why", default="", help="what it is for — this is what recall matches on")
    p_cmd.add_argument("--project", default=None, help="defaults to the current directory's name")
    p_cmd.add_argument("--links", default=None, help="comma-separated page names this command serves")
    p_note = sub.add_parser("note", help="write a sealed, dated note — proc (how to do something; a question finds it), epi "
                                        "(what happened) or mile (a milestone), both opened by name; `idea` notes are "
                                        "sealed only")
    p_note.add_argument("chain")
    p_note.add_argument("text")
    p_sl = sub.add_parser("suggest-links", help="propose latent links between similar unlinked pages ")
    p_sl.add_argument("--threshold", type=float, default=None,
                      help="similarity floor (default is calibrated on your store)")
    p_sl.add_argument("--backend", choices=["auto", "embed", "lexical"], default="auto")
    p_rn = sub.add_parser("rename", help="rename a page, keeping its sealed history and inbound links")
    p_rn.add_argument("old")
    p_rn.add_argument("new")
    p_cg = sub.add_parser("config-get", help="print one resolved config value (for scripts/units)")
    p_cg.add_argument("key", help="a key `engram config` lists, e.g. daemon_interval")
    sub.add_parser("config", help="show EVERY setting: value, default, and what it does")
    p_cu = sub.add_parser("config-unset", help="remove one setting's line: its default again, or a retired key gone")
    p_cu.add_argument("key", help="the setting name as the file spells it")
    p_cs = sub.add_parser("config-set", help="change one setting: in the store's config.toml, or in ~/.engram/config.toml for a setting that belongs to this machine")
    p_cs.add_argument("key", help="the setting name (`engram config` lists them all); a section's setting is "
                                  "<section>.<key>, e.g. llm.heavy_max_output_tokens")
    p_cs.add_argument("value", help="the new value; booleans accept true/false/on/off/yes/no; a list of models is "
                                    "comma-separated")
    sub.add_parser("config-reload", help="make the RUNNING daemon apply the config now (no restart)")
    p_title = sub.add_parser("title", help="write the label every surface shows for a page; \"\" clears it")
    p_title.add_argument("page", help="the exact page name")
    p_title.add_argument("title", help="one line, at most 160 characters — never cut; \"\" clears it")
    p_scope = sub.add_parser("scope", help="set where a page applies beyond its projects: project, box or host:NAME")
    p_scope.add_argument("page", help="the exact page name")
    p_scope.add_argument("scope", help="project (default), box (this machine's environment), or host:<name>")
    p_rel = sub.add_parser("release", help="materialise main (or --commit) as the release this machine runs")
    p_rel.add_argument("--commit", default="main", help="a commit on main's history (default: main)")
    p_rel.add_argument("--repo", type=Path, default=None, help="the engram repository (default: the current directory)")
    p_rel.add_argument("--install", action="store_true",
                       help="also write the `engram` command (~/.local/bin/engram) that runs the release")
    from engram import schema as _schema

    p_adv = sub.add_parser("advisor-serve",
                           help="run the advisor in its OWN supervised process")
    p_extend = sub.add_parser("extend", help="refine an existing page in place — append to one of its slots")
    p_extend.add_argument("page", help="the page name, or a fragment of it")
    # 🔑 The flags are the UNION of every authorable kind's slots, DERIVED from the schema. The page's
    # own kind decides which are legal and `extend_page` refuses the rest BY NAME, so a slot declared
    # tomorrow is extendable the same day with no second list to remember.
    for _slot in sorted({_s for _k in _schema.authorable() for _s in _schema.get(_k).slot_names}):
        p_extend.add_argument(f"--{_slot.replace('_', '-')}", dest=f"ext_{_slot}", default=None,
                              metavar="TEXT", help=f"append to the `{_slot}` slot")

    p_bp = sub.add_parser("backfill-prompts",
                          help="page every session no page holds from your own prompts in the terminal's log")
    p_bp.add_argument("--apply", action="store_true", help="write the pages (default: a dry run that writes nothing)")
    p_ds = sub.add_parser("digest-session",
                          help="render one session's discussion page from our own trace")
    p_ds.add_argument("--id", dest="sid", required=True, help="engram's minted session id")
    p_ds.add_argument("--project", default=None)
    _t_arc = _schema.get("arc")
    p_guard = sub.add_parser("guard", help="PreToolUse gate on Bash — refuse a command that would "
                                           "silently destroy uncommitted work")
    p_guard.add_argument("--stdin", action="store_true", help="read the hook payload from stdin")
    p_dedupe = sub.add_parser("dedupe",
                              help="absorb near-identical pages into their twin (dry-run by "
                                   "default; every absorbed name still resolves)")
    p_dedupe.add_argument("--apply", action="store_true",
                          help="actually absorb — without this it only reports")
    p_dedupe.add_argument("page", nargs="?", default=None,
                          help="merge THIS page (with --into) — lossless or refused")
    p_dedupe.add_argument("--into", default=None, metavar="SURVIVOR", help="the page PAGE is merged into")
    p_dedupe.add_argument("--unmerge", default=None, metavar="PAGE", help="move a merged page back from retired/")
    p_ret = sub.add_parser("retire", help="take a page that is no longer true out of recall: moved, never deleted")
    p_ret.add_argument("page", help="the exact name of the page")
    p_ret.add_argument("--reason", default="", help="why it is no longer true; sealed with the retirement")
    p_ret.add_argument("--by", default="", metavar="NEWER", help="the page that replaces it: links and history follow")
    p_ret.add_argument("--undo", action="store_true", help="bring a retired page back")
    p_rc = sub.add_parser("retract-continuation",
                          help="seal that a session continuation is FALSE (the link stays as history)")
    p_rc.add_argument("predecessor", help="the session the false link continues FROM (full id or ≥8-char prefix)")
    p_rc.add_argument("successor", help="the session it was sealed as continuing INTO")
    p_rc.add_argument("--reason", required=True, help="why the link is false — sealed with the retraction")
    p_gate = sub.add_parser("arc-gate",
                            help="the Stop hook: keep this session's arc current (derived half "
                                 "only — it never authors `did`/`next`)")
    p_gate.add_argument("--project", help="override the project (default: inferred from cwd)")
    sub.add_parser("derive-pending", help="do the derived work saves queued (index, links, context) — the background drain")
    p_arf = sub.add_parser("arc-refresh", help="refresh one session's arc, detached from the Stop that started it")
    p_arf.add_argument("--session", required=True)
    p_arf.add_argument("--project", required=True)
    sub.add_parser("turn-end", help="Stop hook: offer a prefilled save for a costly or repeated failure")
    p_pre = sub.add_parser("pre-compact",
                           help="inject the frame before a context compaction — derived, and "
                                "asks for the authored half while you still hold it")
    p_pre.add_argument("--project", help="override the project (default: inferred from cwd)")
    p_sofar = sub.add_parser("arc-so-far",
                             help="write or UPDATE this session's arc — at any moment, including at "
                                  "close. Repeated calls land on ONE page.",
                             description=f"{_t_arc.purpose}. {_t_arc.authoring}".strip())
    for _f, _r, _h in _schema.cli_flags("arc"):
        p_sofar.add_argument(_f, required=False, default=None, help=_h)
    p_sofar.add_argument("--confirm", default=None,
                         help="comma-separated slots you CHECKED and are leaving unchanged, e.g. "
                              "`--confirm did,next`. Omission alone cannot tell 'I read it and it "
                              "still holds' from 'I forgot'; this records which it was.")
    p_sofar.add_argument("--project", default=None,
                         help="override the project (default: inferred from cwd)")
    p_sofar.add_argument("--session", dest="session_id", default=None,
                         help="engram's minted session id; defaults to this device's open session")
    p_save = sub.add_parser("save", help="capture a typed engram from its judgement slots")
    save_kinds = p_save.add_subparsers(dest="save_kind", required=True)
    for _kind in _schema.authorable():
        _t = _schema.get(_kind)
        _sp = save_kinds.add_parser(_kind, help=_t.purpose,
                                    description=f"{_t.purpose}. {_t.authoring}".strip())
        for _flag, _req, _help in _schema.cli_flags(_kind):
            _sp.add_argument(_flag, required=_req, help=_help)
        _sp.add_argument("--project", default=None)
        _sp.add_argument("--force", action="store_true",
                         help="write even if a near-duplicate exists (default: refuse and name it)")
        # what you were DOING when you decided to write this: the prompt, the error, the command.
        # Scrubbed at the write path. It is the only non-invented source of question-side vocabulary,
        # so it is offered at EVERY authoring entrypoint or it will be missing from the one that matters.
        _sp.add_argument("--context", default="",
                         help="the prompt/error/command in flight when this was learned ")
    p_obs = sub.add_parser("observe", help="PostToolUse: confirm a `command` engram that just ran")
    p_obs.add_argument("--command", default=None, help="defaults to the stdin hook's tool_input.command")
    p_obs.add_argument("--exit-code", type=int, default=None, dest="exit_code")
    sub.add_parser("capture", help="hook: record ONE turn of the session into the trace")
    p_used = sub.add_parser("used", help="say that a card you were shown answered the question — its page then counts as "
                                        "used although you never opened it")
    p_used.add_argument("page")
    p_used.add_argument("--session", default=None)
    p_reframe = sub.add_parser("reframe", help="re-open one session for framing, or everything that used all its attempts, with the reason logged")
    p_reframe.add_argument("--session", default=None)
    p_reframe.add_argument("--given-up", action="store_true",
                           help="everything that used all its attempts gets another round")
    p_reframe.add_argument("--reason", required=True,
                           help="why the earlier attempts or verdicts are not trusted; it is logged")
    sub.add_parser("store-path", help="print the resolved store root (for scripts and service units)")
    p_sig = sub.add_parser("signature", help="stage 0+1 of the frame producer: segment a "
                                             "session and cost its signature")
    p_sig.add_argument("page", help="page name or a fragment of it")
    p_missed = sub.add_parser("missed", help="declare that recall found nothing useful — the "
                                            "signal is DECLARED, never inferred")
    p_missed.add_argument("query", help="the question that found nothing")
    p_judge = sub.add_parser("judge", help="render a verdict on a disputed link — one edge, or a "
                                           "whole edited context_disputes.txt")
    p_judge.add_argument("node", nargs="?", help="context node id")
    p_judge.add_argument("engram", nargs="?", help="the disputed engram")
    p_judge.add_argument("verdict", nargs="?", choices=["confirmed", "denied"])
    p_judge.add_argument("--why", default="", help="one line: why (recorded on the link)")

    p_judge.add_argument("--by", choices=["human", "agent"], default="human",

                         help="who rendered this verdict. The MCP tool passes `agent`; a person at the terminal is the default. Never inferred.")
    p_judge.add_argument("--apply", dest="apply_file", metavar="FILE",
                         help="apply every `verdict:` marked row in an edited disputes report")
    sub.add_parser("dedupe-hooks", help="remove settings.json engram hooks when the PLUGIN already "
                                        "declares them (both layers fire — the advisor runs twice)")
    p_doctor = sub.add_parser("doctor", help="is Engram actually installed and reachable? (engine · "
                                             "store · daemon · MCP name + tool prefix · hooks)")
    p_doctor.add_argument("fault", nargs="?", default=None, metavar="FAULT",
                          help="one fault by its name, e.g. `disk`: the steps to take by hand where Engram cannot "
                               "repair it, else the fault's own row. Says so when the fault does not stand.")
    # A SUBSET, not a second command: it answers *"is Engram live in THIS
    # conversation?"* and skips the box-level probes that make the full report too slow to inject
    # (`hooks()` 439 ms; `mcp_registration()` shells to `claude mcp list` with a 60 s timeout).
    p_doctor.add_argument("--session", action="store_true",
                          help="only what is true of THIS session — identity, owed, work ledger. "
                               "Sub-second, so a skill can inject it on every fire.")
    p_doctor.add_argument("--recall", action="store_true",
                          help="measure the recall gauge NOW (25 live queries) instead of reading the slow lane's "
                               "last figure")
    p_oracle = sub.add_parser("oracle", help="which pages CANNOT be recalled by the question they "
                                             "claim to answer? (accuses only — never certifies)")
    p_oracle.add_argument("--kind", default="", help="probe only this kind")
    p_oracle.add_argument("--limit", type=int, default=0, help="stop after N pages (says what it skipped)")
    p_stats = sub.add_parser("stats", help="live health + what Engram has saved you")
    p_stats.add_argument("--json", action="store_true", dest="as_json",
                         help="machine-readable, for scripts and dashboards")
    # the CLI door out. `--delete-all` is the destructive flag and `--confirm`
    # is the deliberation; neither alone does anything.
    p_mg = sub.add_parser("migrate", help="bring the store to this engram's format — a verified backup first, then "
                                          "each registered step, sealed")
    p_mg.add_argument("--pre-upgrade", action="store_true",
                      help="what the installer runs: always take the verified backup, stop the worker first, then migrate")
    p_up = sub.add_parser("update", help="update engram: re-run the installer for this system (--check only compares "
                                         "versions)")
    p_up.add_argument("--check", action="store_true", help="only say whether a newer version is published")
    p_up.add_argument("--to", default=None, help="install this release (vX.Y.Z) — also how to roll back")
    p_up.add_argument("--yes", action="store_true", help="do not ask (for scripts); the changes are still shown")
    p_un = sub.add_parser("uninstall", help="detach engram from this machine (background task, Claude Code "
                                            "registration and plugin); your store is kept")
    p_un.add_argument("--delete-all", action="store_true",
                      help="ALSO delete your store, its encrypted snapshots and this machine's engram keys. "
                           "IRREVERSIBLE.")
    p_un.add_argument("--confirm", default="",
                      help="type DELETE to confirm --delete-all")

    p_sp = sub.add_parser("sync-push", help="seal this store into a transport ")
    p_sp.add_argument("--to", required=True, help="destination directory for opaque objects")
    p_pl = sub.add_parser("sync-pull", help="bring a transport's objects into this store ")
    p_pl.add_argument("--from", required=True, dest="frm", help="source directory of opaque objects")
    sub.add_parser("sync-status", help="is this store actually synced?")
    p_lo = sub.add_parser("login", help="join this machine to an existing account")
    p_lo.add_argument("--account-service", dest="account_service", default=None,
                      help="origin of the account service; defaults to `account_service_origin`")
    # the second door. Opt-in rather than a prompt-time choice: the phrase is the
    # path that always works, and a machine with neither should be told about the one that needs no
    # account id typed.
    p_lo.add_argument("--password", action="store_true",
                      help="enrol with your account password instead of the recovery phrase")

    p_db = sub.add_parser("dashboard", help="open your account dashboard, signed in")
    p_db.add_argument("--account-service", dest="account_service", default=None,
                      help="origin of the account service; defaults to `account_service_origin`")

    p_su = sub.add_parser("signup", help="create your account and enrol this machine")
    p_su.add_argument("--account-service", dest="account_service", default=None,
                      help="origin of the account service; defaults to `account_service_origin`")
    # signup RESUMES by default; abandoning is explicit, because a fresh start mints a new
    # phrase and therefore a new account, and the old one may already be paying.
    p_su.add_argument("--restart", action="store_true",
                      help="abandon a signup in progress and mint a NEW recovery phrase")
    p_si = sub.add_parser("sync-init", help="found a vault and show your RECOVERY PHRASE")
    p_si.add_argument("--to", dest="to", default=None, help="transport; defaults to `sync_transport`")
    p_sr = sub.add_parser("sync-recover", help="re-enrol this device with your RECOVERY PHRASE")
    p_sr.add_argument("--from", dest="frm", default=None, help="transport; defaults to `sync_transport`")
    p_sd = sub.add_parser("sync-device", help="who may read this vault")
    p_sd.add_argument("action", choices=["show", "enroll", "revoke", "rotate", "password"])
    p_sd.add_argument("--device", dest="device", default=None, help="hex public key")
    p_dc = sub.add_parser("daemon-call", help="ask the running daemon to act NOW")
    p_dc.add_argument("op", help="an op name; `daemon-call ops` lists them with help")
    p_tick = sub.add_parser("tick", help="run one daemon maintenance cycle ")
    p_tick.add_argument("--daily", action="store_true",
                        help="also run the once-a-day boundary (anchor, backup, recall set) in this process — the slow lane's own verb")
    p_lane = sub.add_parser("lane-run", help="run ONE cycle of one lane, in this process")
    p_lane.add_argument("lane", choices=["fast", "work"])
    p_dae = sub.add_parser("daemon", help="run the maintenance daemon on a cadence ")
    p_dae.add_argument("--interval", type=float, default=None,
                       help="seconds between ticks; defaults to config `daemon_interval`")
    p_dae.add_argument("--max-ticks", type=int, default=None)
    sub.add_parser("watchdog", help="start the daemon if it is not running — what the crontab line runs")
    p_anc = sub.add_parser("anchor", help="seal a genesis block over all chains + Bitcoin-anchor it ")
    p_anc.add_argument("--no-stamp", dest="stamp", action="store_false", help="skip the OTS network call")
    p_ex = sub.add_parser("extras", help="the optional parts of this install (the local encoder, the Bitcoin "
                                         "stamp): which are installed, and `add <name>` to add one")
    _ex_sub = p_ex.add_subparsers(dest="extras_cmd")
    _ex_add = _ex_sub.add_parser("add", help="install optional parts into the Python engram runs on, and remember them")
    _ex_add.add_argument("names", nargs="+", metavar="name", help="embeddings, anchor, sync or secrets")
    _ex_sub.add_parser("restore", help="add back what this machine chose (the installer calls this on a new version)")
    p_as = sub.add_parser("anchor-status", help="what the Bitcoin proofs hold: every sealed root, or one")
    p_as.add_argument("root", nargs="?", default=None,
                      help="a sealed root, whole or as its first 16 characters; none: every root on record")
    p_daily = sub.add_parser("daily", help="run the once-a-day work: seal and anchor the day, collect anchor proofs, back up, measure paraphrase recall")
    p_daily.add_argument("--no-stamp", dest="stamp", action="store_false")
    p_se = sub.add_parser("secret", help="store a password or a key, encrypted, and use it without showing it")
    _se = p_se.add_subparsers(dest="secret_cmd", required=True)
    p_sa = _se.add_parser("add", help="store a value: it is asked for and hidden, or read from stdin")
    p_sa.add_argument("name", help="for example shop-mail")
    p_sa.add_argument("value", nargs="*", help=argparse.SUPPRESS)      # caught to be refused: argparse would print it back
    p_sa.add_argument("--about", default="", help="what it is for; readable, so never the value")
    p_sa.add_argument("--project", default="")
    p_sa.add_argument("--replace", action="store_true", help="put the new value in the place of a stored one")
    _se.add_parser("list", help="the names, never the values")
    p_sn = _se.add_parser("run", help="run a command with secrets in its environment: run <name> [VAR=<name>] -- <command>")
    p_sn.add_argument("what", nargs=argparse.REMAINDER, metavar="<name> … -- <command>")
    p_sc = _se.add_parser("copy", help="put a value on your clipboard, never on the screen")
    p_sc.add_argument("name")
    p_sx = _se.add_parser("remove", help="delete a stored value")
    p_sx.add_argument("name")
    p_sx.add_argument("--yes", action="store_true", help="do not ask")
    p_bk = sub.add_parser("backup", help="write an encrypted snapshot of the store")
    p_bk.add_argument("--out", default=None)
    p_bk.add_argument("--no-verify", dest="verify", action="store_false",
                      help="skip the restore round-trip (verification is on by default)")
    p_id = sub.add_parser("ideas", help="surface ideas with their neighbours")
    p_id.add_argument("--search", default=None, help="find the ideas bearing on this")
    p_id.add_argument("--limit", type=int, default=10)
    p_id.add_argument("--synthesize", dest="synth", action="store_true",
                      help="propose juxtapositions across related ideas (needs profile=full + "
                           "idea_synthesis=true; spends LLM tokens)")
    p_ip = sub.add_parser("idea-promote", help="turn a synthesised candidate into a real idea")
    p_ip.add_argument("candidate_id")
    p_ip.add_argument("--project", default=None)
    p_rc = sub.add_parser("repair-capture",
                          help="check live pages against their transcripts; repair the ones the old capture corrupted")
    p_rc.add_argument("--session", default=None, help="one session; default: every live page, then over-bound frames")
    p_rc.add_argument("--apply", action="store_true", help="write the repairs; without it, report only")
    p_rc.add_argument("--rebuild", action="store_true",
                      help="rebuild a diverging page's transcript-derived half from its source, tool turns included")
    p_rc.add_argument("--also-from", dest="also_from", default=None, metavar="PAGE",
                      help="with --rebuild --session: also graft the user/tool turns only PAGE holds")
    p_rc.add_argument("--duplicates", action="store_true",
                      help="remove EXACTLY the copied assistant turns: vendor copies and re-run capture passes")
    p_rk = sub.add_parser("redact-keys",
                          help="list saved pages that hold a vendor's key or a stored secret; --apply takes them out")
    p_rk.add_argument("--apply", action="store_true", help="write; without it, list only")
    p_tr = sub.add_parser("transcript",
                          help="read a session transcript, or --search to find one (episodic memory)")
    p_tr.add_argument("name", nargs="?", default=None)
    p_tr.add_argument("--search", default=None, help="find WHICH session by its content")
    p_rp = sub.add_parser("repair-projects",
                          help="re-attribute pages the folder-basename rule mis-filed")
    _rp_what = p_rp.add_mutually_exclusive_group()
    _rp_what.add_argument("--bad", default=None,
                          help="comma-separated names that are NOT projects (default: this machine's home dir)")
    _rp_what.add_argument("--merge", default=None, metavar="OLD=NEW",
                          help="rename project OLD to NEW on every page, as one undoable run")
    _rp_what.add_argument("--restore", default=None, metavar="RUN_ID",
                          help="undo ONE merge or repair run, by the id it printed")
    _rp_what.add_argument("--drop", default=None, metavar="NAME",
                          help="remove NAME from the project registry, with its cached directories")
    p_rp.add_argument("--apply", dest="apply", action="store_true", help="write (default is a dry run)")
    # `engram project assign <session> <project>`, the fix `session-open`'s alert names.
    p_proj = sub.add_parser("project", help="a session's project: `assign` moves a session (and its pages) to one "
                                            " — reversible")
    _proj_sub = p_proj.add_subparsers(dest="project_cmd", required=True)
    p_pa = _proj_sub.add_parser("assign", help="seal SESSION's project as PROJECT; its pages move with a run id")
    p_pa.add_argument("assign_session", metavar="SESSION", help="engram's session id (session-open prints it)")
    p_pa.add_argument("assign_project", metavar="PROJECT", help="a registered project name (not `unassigned`)")

    p_qf = sub.add_parser("queue-framing",
                          help="queue migrated sessions for framing on the work lane")
    p_qf.add_argument("--days", type=int, default=None,
                      help=f"how far back (default {_migrate_default_days()}, where framable "
                           f"sessions plateau)")
    p_qf.add_argument("--project", default=None)
    p_qf.add_argument("--limit", type=int, default=None)
    p_qf.add_argument("--dry-run", dest="dry_run", action="store_true")
    p_au = sub.add_parser("anchor-upgrade",
                          help="fetch completed Bitcoin proofs back from the calendars")
    p_bv = sub.add_parser("backup-verify", help="prove a snapshot restores")
    p_bv.add_argument("enc", nargs="?", default=None)
    p_rs = sub.add_parser("restore", help="decrypt+extract an encrypted snapshot")
    p_rs.add_argument("enc")
    p_rs.add_argument("dest")
    p_adv = sub.add_parser("advise", help="offer ONE lean card for the current context, or stay silent")
    p_adv.add_argument("--stdin", dest="from_stdin", action="store_true",
                       help="read the terminal's hook payload from stdin (the hook invocation)")
    p_adv.add_argument("--terminal", default=None,
                       help=f"which coding terminal's wire format (default: {advise_adapters.DEFAULT_TERMINAL})")
    p_adv.add_argument("--context", default=None, help="score this text directly (testing / non-hook use)")
    p_adv.add_argument("--checkpoint", default=None,
                       help="which moment this is (the advisor's SCOPE stage) — one of "
                            f"{list(schema.CHECKPOINTS)}. Only meaningful with --context; with "
                            "--stdin the adapter reports it from the payload, because which hook "
                            "fired is a fact the terminal owns")
    p_adv.add_argument("--project", default=None,
                       help="which project the caller is working in — the FILTER: only pages of this "
                            "project, and pages whose scope applies on this machine (`engram scope`), are "
                            "candidates; without it only the scoped pages are. DECLARED, never inferred "
                            "from the process's cwd (the same query answered differently depending on the "
                            "NAME of the directory it ran in). Only meaningful with --context; with "
                            "--stdin the terminal reports its own cwd in the payload")
    p_adv.add_argument("--measure", action="store_true",
                       help="score and report as JSON but seal NOTHING — measuring the "
                            "advisor must not write to the chain it is measured by. `scored` says which "
                            "query the verdict belongs to: at a tool checkpoint, run from inside a session, "
                            "that session's own last question is asked first (`question`) and the context "
                            "given is scored only when the question offers nothing")
    p_mcp = sub.add_parser("mcp", help="run the MCP stdio server — the universal adapter for any AI coding CLI")
    p_mcp.add_argument("--print-tools", action="store_true",
                       help="print the tool roster as JSON and exit (how a live server reads its own "
                            "roster from installed code rather than from what it imported)")
    p_idea = sub.add_parser("idea", help="record an idea/optimization with honest attribution")
    p_idea.add_argument("text")
    p_idea.add_argument("--origin", choices=["claude", "maker", "joint"], required=True)
    p_idea.add_argument("--project", default=None, help="defaults to the current directory's name")
    p_idea.add_argument("--status", choices=["proposed", "implemented"], default="proposed")
    p_idea.add_argument("--implements", default=None, help="commit/claim it shipped as")
    # Unpublished commands still parse and run; they are only left out of the listing.
    sub._choices_actions = [a for a in sub._choices_actions if a.dest not in UNPUBLISHED]
    sub.metavar = "<command>"
    return ap


STORE_OPTIONAL: dict[str, str] = {
    "init": "creates the store — the ONE command that may",
    "restore": "rebuilds a store from a backup into a path that may not exist yet",
    "sync-recover": "recovers a store from sync onto a machine that has none",
    "sync-init": "sets up sync, which a store-less machine does before its first pull",
    "signup": "creates an account; a machine may sign up before it has a store",
    "login": "signs in; independent of whether a store exists",
    "doctor": "diagnoses — it must be able to say there is no store",
    "uninstall": "removes engram; a missing store must not block it",
    "store-path": "prints where the store is — the question a missing store raises",
    "config": "machine configuration — `store = …` is how a store's location is set at all",
    "config-get": "reads machine configuration",
    "config-set": "writes machine configuration (the store's location among it)",
    "config-reload": "reloads configuration; no store content is read",
    "dedupe-hooks": "edits the terminal's hook settings, not the store",
    "release": "materialises a release from the repo; a store that exists is only migrated, by the new release",
    "backup-verify": "verifies a backup file on its own",
}


def _is_the_declared_store(store: Path) -> bool:
    """Is `store` the store this machine DECLARES — `ENGRAM_STORE`, or `store = …` in the machine config?
    The guard that refuses an ABSENT store instead of creating it covers exactly that one: it is what
    every hook, the daemon and the MCP children target. A path given ad hoc (a test's, an experiment's)
    is not declared, and a never-configured machine declares none — both keep creating their store as
    before.
    """
    import os as _os
    from engram import config as _config
    declared = _os.environ.get("ENGRAM_STORE") or _config.configured_store()
    if not declared:
        return False
    return Path(declared).expanduser().resolve(strict=False) == Path(store).expanduser().resolve(strict=False)


def _refuse_an_absent_store(cmd: str | None, store: Path) -> int | None:
    """`3` (and why, on stderr) when `cmd` needs a store, `store` is the DECLARED one, and it does not
    exist — refused, never created. `None` when the command may go on.
    """
    if not cmd or cmd in STORE_OPTIONAL or Path(store).exists() or not _is_the_declared_store(store):
        return None
    near = Path(store)
    while not near.exists() and near != near.parent:
        near = near.parent
    print(f"engram: the store {store} does not exist — refusing `{cmd}` and writing NOTHING (an absent store "
          f"is refused, never created). If the store lives on an attached volume, the volume is probably not mounted "
          f"(the nearest existing path is {near}); on a new machine, run `engram init`.", file=sys.stderr)
    return 3


#: what `hooks.log` says when a hook calls this engine with a command or an option it does not have.
HOOK_NEWER_THAN_ENGINE = ("this engine does not have what its hook called, so the hook did nothing: the plugin is "
                          "newer than the engine, and `engram update` brings the engine up to it")


def _a_hook_called_what_this_engine_lacks(argv: list[str] | None) -> bool:
    """Was the call the argument parser just refused made by a HOOK? Then it is said in `hooks.log`."""
    hook = _hook_stdin()
    event = hook.get("hook_event_name") if isinstance(hook, dict) else None
    if not event:
        return False
    called = " ".join(argv if argv is not None else sys.argv[1:])
    _log_hook_failure(str(event), RuntimeError(f"{HOOK_NEWER_THAN_ENGINE} (called: engram {called})"))
    return True


def _asked_of_a_gone_secret_door(argv: list[str] | None) -> str:
    """What to type instead of `secret-reveal` and `save secret`, or "". Both moved a value through the
    screen or the command line, so neither has an alias: a person or an agent that learned them is told
    the way that does not.
    """
    words = [w for w in (argv if argv is not None else sys.argv[1:])]
    if words[:1] == ["--store"]:
        words = words[2:]
    from engram import secrets_at_rest
    if words[:2] == ["save", "secret"]:
        return f"engram save: {secrets_at_rest.DOOR}"
    if words[:1] == ["secret-reveal"]:
        return ("engram secret-reveal is gone: it printed the value. `engram secret copy <name>` puts it on your clipboard, "
                "`engram secret run <name> -- <command>` gives it to a program, `engram secret list` shows the names")
    return ""


def _run(argv: list[str] | None = None) -> int:
    os.umask(0o077)   # every file/dir this process creates is owner-only (the store is private)
    gone = _asked_of_a_gone_secret_door(argv)
    if gone:
        print(gone, file=sys.stderr)
        return 2
    ap = build_parser()
    try:
        args, rest = ap.parse_known_args(argv)
        if rest and args.cmd == "secret":      # never printed back: one of these words is the value somebody typed
            from engram import secrets_at_rest
            print(f"engram secret: {secrets_at_rest.DOOR}", file=sys.stderr)
            return 2
        if rest:
            ap.error("unrecognized arguments: " + " ".join(rest))
    except SystemExit as exc:
        if exc.code == 2 and _a_hook_called_what_this_engine_lacks(argv):   # never blocks the agent
            return 0
        raise
    if args.cmd == "help":                 # answered before any store gate, exactly as `--help` is
        return cmd_help(ap, args.topic, args.all)
    if args.store is None:                 # resolve the default store at call time (reads env now)
        args.store = _default_store()
    refused = _refuse_an_absent_store(getattr(args, "cmd", None), args.store)   # before ANY command runs
    if refused is not None:
        return refused
    from engram import storefmt as _storefmt
    why = _storefmt.refusal(args.store, getattr(args, "cmd", None))   # the store's FORMAT, before ANY command
    if why:
        if args.cmd in HOOK_SUBCOMMANDS:          # a hook says it in hooks.log and never blocks the session
            _log_hook_failure(args.cmd, RuntimeError(why))
            return 0
        print(why, file=sys.stderr)
        return 3
    # a store THIS command creates is THIS engine's format — a fact the creator knows, recorded
    # on every exit. The content rule (`storefmt.read`) is for a store no stamp names; it must never be asked to infer
    # what the engine that made the store could simply have written down.
    _created_here = not Path(args.store).exists()
    from engram import secrets_at_rest
    try:
        with secrets_at_rest.of_store(args.store):       # the stored values kept out of what this command records
            return _dispatch(args, ap)
    finally:
        if _created_here:
            _storefmt.stamp_created(args.store)


def _dispatch(args, ap) -> int:
    """Run the parsed command — every gate has already passed in `_run`. `ap` names an unknown command."""

    try:
        if args.cmd == "init":
            return cmd_init(args.store, args.profile, args.projects)
        if args.cmd == "reindex":
            return cmd_reindex(args.store)
        if args.cmd == "ask":
            return cmd_ask(args.store, args.query, args.k, args.from_advisor, args.frames,
                           args.threads, args.kind, text=args.text,
                           session=getattr(args, "session", None), project=getattr(args, "project", None))
        if args.cmd == "advise":
            return cmd_advise(args.store, args.terminal, args.from_stdin, args.context, args.measure,
                              args.checkpoint, args.project)
        if args.cmd == "mcp":
            return cmd_mcp(args.store, args.print_tools)
        if args.cmd == "lint":
            return cmd_lint(args.store)
        if args.cmd == "telemetry":
            return cmd_telemetry(args.store, args.report)
        if args.cmd == "session-start":
            project = args.project or _projects.resolve_here(args.store)
            return cmd_session_start(args.store, project)
        if args.cmd == "seal":
            return cmd_seal(args.store)
        if args.cmd == "repair":
            return cmd_repair(args.store, args.dry_run)
        if args.cmd == "verify-chain":
            return cmd_verify_chain(args.store, args.against_anchor)
        if args.cmd == "attest":
            return cmd_attest(args.store, args.page, args.method, args.evidence)
        if args.cmd == "backfill-prompts":
            return cmd_backfill_prompts(args.store, apply=args.apply)
        if args.cmd == "digest-session":
            return cmd_digest_session(args.store, args.sid, args.project)
        if args.cmd == "guard":
            return cmd_guard(args.store)
        if args.cmd == "dedupe":
            return cmd_dedupe(args.store, args.apply, args.page, args.into, args.unmerge)
        if args.cmd == "retire":
            return cmd_retire(args.store, args.page, args.reason, args.by, args.undo)
        if args.cmd == "retract-continuation":
            return cmd_retract_continuation(args.store, args.predecessor, args.successor, args.reason)
        if args.cmd == "arc-gate":
            return cmd_arc_gate(args.store, args.project)
        if args.cmd == "turn-end":
            return cmd_turn_end(args.store)
        if args.cmd == "derive-pending":
            from engram import pending as _pending
            print(json.dumps(_pending.drain(args.store)))
            return 0
        if args.cmd == "arc-refresh":
            return cmd_arc_refresh(args.store, args.session, args.project)
        if args.cmd == "pre-compact":
            return cmd_pre_compact(args.store, args.project)
        if args.cmd == "arc-so-far":
            return cmd_arc_so_far(args.store, args.project, args.did, args.next, args.priority,
                                  args.priority_source, args.tripwire, args.closes, args.session_id,
                                  also=getattr(args, "also", None),
                                  avoid=getattr(args, "avoid", None),
                                  confirm=getattr(args, "confirm", None))
        if args.cmd == "session-open":
            return cmd_session_open(args.store, args.id, args.project, args.at)
        if args.cmd == "session-ending":
            from engram import endings as _endings                     # the same signal, off the fast path
            _endings.write_request(sys.stdin.read() if not sys.stdin.isatty() else "{}")
            return 0
        if args.cmd == "session-end":
            return cmd_session_end(args.store, args.id, args.transcript, args.project, args.at)
        if args.cmd == "session-catchup":
            return cmd_session_catchup(args.store, args.transcript, args.cap)
        if args.cmd == "sessions":
            return cmd_sessions(args.store)
        if args.cmd == "work-claim":
            return cmd_work_claim(args.store, args.id, args.project, args.subsystem, args.claim, args.at)
        if args.cmd == "work-done":
            return cmd_work_done(args.store, args.id, args.subsystem, args.note, args.at,
                                 args.problem, args.ruled_out)
        if args.cmd == "work-release":
            return cmd_work_release(args.store, args.id, args.subsystem, args.at)
        if args.cmd == "work-list":
            return cmd_work_list(args.store, args.project)
        if args.cmd == "work-auto":
            return cmd_work_auto(args.store, args.id, args.project, args.at, args.cwd)
        if args.cmd == "export":
            return cmd_export_okf(args.store, args.okf)
        if args.cmd == "atomize":
            return cmd_atomize(args.store, args.page)
        if args.cmd == "bootstrap":
            return cmd_bootstrap(args.store, args.source, args.project)
        if args.cmd == "command":
            return cmd_command(args.store, args.command, args.why, args.project, args.links)
        if args.cmd == "note":
            return cmd_note(args.store, args.chain, args.text)
        if args.cmd == "suggest-links":
            return cmd_suggest_links(args.store, args.backend, args.threshold)
        if args.cmd == "advisor-serve":
            from engram import advisor_server as _adv
            return _adv.serve(args.store)
        if args.cmd == "extend":
            # Only the slots actually given; `None` means "not passed", which is different
            # from an empty string (a no-op the writer refuses out loud).
            adds = {k[4:]: v for k, v in vars(args).items()
                    if k.startswith("ext_") and v is not None}
            return cmd_extend(args.store, args.page, adds)
        if args.cmd == "rename":
            return cmd_rename(args.store, args.old, args.new)
        if args.cmd == "config-get":
            return cmd_config_get(args.store, args.key)
        if args.cmd == "config":
            return cmd_config_list(args.store)
        if args.cmd == "config-set":
            return cmd_config_set(args.store, args.key, args.value)
        if args.cmd == "config-unset":
            return cmd_config_unset(args.store, args.key)
        if args.cmd == "config-reload":
            return cmd_config_reload(args.store)
        if args.cmd == "title":
            return cmd_title(args.store, args.page, args.title)
        if args.cmd == "scope":
            return cmd_scope(args.store, args.page, args.scope)
        if args.cmd == "release":
            return cmd_release(args.repo, args.commit, install=args.install, root=args.store)
        if args.cmd == "save":
            from engram import schema as _schema
            slots = _schema.get(args.save_kind).slot_names
            return cmd_save(args.store, args.save_kind,
                            {s: getattr(args, s, None) for s in slots},
                            args.project, args.force, context=getattr(args, "context", ""))
        if args.cmd == "observe":
            return cmd_observe(args.store, args.command, args.exit_code)
        if args.cmd == "capture":
            return cmd_capture(args.store)
        if args.cmd == "used":
            return cmd_used(args.store, args.page, args.session)
        if args.cmd == "reframe":
            return cmd_reframe(args.store, args.session, args.reason, args.given_up)
        if args.cmd == "store-path":
            return cmd_store_path(args.store)
        if args.cmd == "signature":
            return cmd_signature(args.store, args.page)
        if args.cmd == "missed":
            return cmd_missed(args.store, args.query)
        if args.cmd == "judge":
            from engram import context as _ctx
            if args.apply_file:
                r = _ctx.apply_verdicts(args.store, Path(args.apply_file), by=args.by)
                print(f"applied {r['applied']} verdict(s), skipped {r['skipped']} unmarked row(s)")
                return 0
            if not (args.node and args.engram and args.verdict):
                print("usage: engram judge <node> <engram> confirmed|denied   |   "
                      "engram judge --apply <file>")
                return 2
            ok = _ctx.judge(args.store, args.node, args.engram, args.verdict, args.why,
                            by=args.by)
            print(f"{args.verdict} recorded on {args.engram}" if ok
                  else f"no disputed link {args.engram!r} on node {args.node!r}")
            return 0 if ok else 1
        if args.cmd == "dedupe-hooks":
            from engram import doctor as _doctor
            n = _doctor.dedupe_hooks()
            print(f"removed {n} duplicate engram hook entr{'y' if n==1 else 'ies'} from settings.json"
                  if n else "no duplicate hook layer found")
            return 0
        if args.cmd == "doctor":
            from engram import doctor as _doctor
            if getattr(args, "fault", None):
                return _doctor.fault_report(args.store, args.fault)
            if getattr(args, "session", False):
                return _doctor.session_report(args.store)
            return _doctor.report(args.store, recall_live=getattr(args, "recall", False))
        if args.cmd == "oracle":
            return cmd_oracle(args.store, args.kind, args.limit)
        if args.cmd == "stats":
            return cmd_stats(args.store, args.as_json)
        if args.cmd == "migrate":
            return cmd_migrate(args.store, pre_upgrade=args.pre_upgrade)
        if args.cmd == "update":
            return cmd_update(args.store, check=args.check, to=args.to, yes=args.yes)
        if args.cmd == "uninstall":
            return cmd_uninstall(args.store, delete_all=args.delete_all, confirm=args.confirm)
        if args.cmd == "sync-push":
            return cmd_sync_push(args.store, args.to)
        if args.cmd == "sync-pull":
            return cmd_sync_pull(args.store, args.frm)
        if args.cmd == "sync-status":
            return cmd_sync_status(args.store)
        if args.cmd == "dashboard":
            return cmd_dashboard(args.store, account_service=args.account_service)
        if args.cmd == "login":
            return cmd_login(args.store, args.account_service, password=args.password)
        if args.cmd == "signup":
            return cmd_signup(args.store, args.account_service, restart=args.restart)
        if args.cmd == "sync-init":
            return cmd_sync_init(args.store, args.to)
        if args.cmd == "sync-recover":
            return cmd_sync_recover(args.store, args.frm)
        if args.cmd == "sync-device":
            return cmd_sync_device(args.store, args.action, args.device)
        if args.cmd == "daemon-call":
            return cmd_daemon_call(args.store, args.op)
        if args.cmd == "lane-run":
            return cmd_lane_run(args.store, args.lane)
        if args.cmd == "tick":
            return cmd_tick(args.store, daily=getattr(args, "daily", False))
        if args.cmd == "daemon":
            return cmd_daemon(args.store, args.interval, args.max_ticks)
        if args.cmd == "watchdog":
            return cmd_watchdog(args.store)
        if args.cmd == "anchor":
            return cmd_anchor(args.store, args.stamp)
        if args.cmd == "anchor-status":
            return cmd_anchor_status(args.store, args.root)
        if args.cmd == "extras":
            return cmd_extras(args.store, args.extras_cmd, getattr(args, "names", None))
        if args.cmd == "secret":
            return cmd_secret(args.store, args)
        if args.cmd == "backup":
            return cmd_backup(args.store, args.out, verify=args.verify)
        if args.cmd == "ideas":
            return cmd_ideas(args.store, args.search, args.limit, args.synth)
        if args.cmd == "idea-promote":
            return cmd_idea_promote(args.store, args.candidate_id, args.project)
        if args.cmd == "repair-capture":
            if args.rebuild:
                return cmd_rebuild_capture(args.store, args.session, args.apply, args.also_from)
            if args.duplicates:
                return cmd_dedupe_capture(args.store, args.session, args.apply)
            return cmd_repair_capture(args.store, args.session, args.apply)
        if args.cmd == "redact-keys":
            return cmd_redact_keys(args.store, args.apply)
        if args.cmd == "transcript":
            return cmd_transcript(args.store, args.name, args.search)
        if args.cmd == "project":
            return cmd_project_assign(args.store, args.assign_session, args.assign_project)
        if args.cmd == "repair-projects":
            return cmd_repair_projects(args.store, args.bad, dry_run=not args.apply, merge=args.merge,
                                       restore=args.restore, drop=args.drop)
        if args.cmd == "queue-framing":
            from engram import frames_gate as _mig  # scheduler moved out of migrate
            return cmd_queue_framing(args.store, args.days or _mig.DEFAULT_DAYS,
                                     args.project, args.limit, args.dry_run)
        if args.cmd == "anchor-upgrade":
            return cmd_anchor_upgrade(args.store)
        if args.cmd == "backup-verify":
            return cmd_backup_verify(args.store, args.enc)
        if args.cmd == "restore":
            return cmd_restore(args.enc, args.dest)
        if args.cmd == "daily":
            return cmd_daily(args.store, args.stamp)
        if args.cmd == "idea":
            return cmd_idea(args.store, args.text, args.origin,
                            args.project or _projects.resolve_here(args.store),
                            args.status, args.implements)
        ap.error(f"unknown command {args.cmd!r}")
        return 2
    except MissingPrereq as exc:
        # a missing external prerequisite exits with ONE actionable line, never a traceback.
        print(f"engram: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
