"""`engram doctor` — the honest answer to *"is Engram actually installed and reachable?"*"""
from __future__ import annotations

from engram import portable as _portable
import json
import re
import os
import shutil
import subprocess
import time
from pathlib import Path

OK, BAD, UNKNOWN = "✅", "❌", "⚠️"
#: the mark of a loss nothing repaired within `quality.LOSS_WARNED_DAYS`: shown by the doctor, told to no session.
PAST = "🕰️"
#: Information, never a pass and never a warning: what a NEW store cannot have yet. A miss is still
#: declared: an empty measurement is said, and on an established store it warns.
INFO = "ℹ️"
#: Below this many pages a store is new, and "nothing to measure yet" is the expected state, not a fault.
FRESH_STORE_PAGES = 25


def _run(*cmd: str, timeout: float = 20.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def engine() -> tuple[str, str]:
    """Is `engram` on PATH? This is what the HOOKS need — they spawn the bare binary by name."""
    found = shutil.which("engram")
    if found:
        return OK, f"`engram` on PATH → {found}"
    return BAD, ("`engram` is NOT on PATH — session hooks will fail every session with "
                 "`Executable not found in $PATH: \"engram\"`. Fix: run the installer (https://engram.is/install.sh), or pipx install engram-ai-memory")


def _engram_package_dir() -> Path:
    """Where the running `engram` package lives."""
    import engram
    return Path(engram.__file__).resolve().parent


def _is_source_checkout(pkg: Path) -> bool:
    """A developer's working tree: the package sits next to `pyproject.toml` inside a git checkout."""
    root = pkg.parent
    return (root / "pyproject.toml").is_file() and (root / ".git").exists()


def release_state() -> tuple[str, str]:
    """Which commit the box runs, and whether `main` has moved past it. An INSTALLED package (pip / pipx)
    has no repo and no release to make: it reports the version it is.
    """
    import json
    from engram import release as _release
    cur = _release.current()
    if cur is None:
        if not _is_source_checkout(_engram_package_dir()):
            from engram.cli import _installed_version
            return OK, f"installed package, version {_installed_version()}"
        return UNKNOWN, "no release — the hooks run the working tree (run `engram release --install` in the repo)"
    target = cur.resolve()
    sha = target.name
    try:
        src = json.loads((target / _release.SOURCE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return UNKNOWN, f"running release {sha[:8]}; where it came from is not recorded"
    code, out = _run("git", "-C", str(src.get("repo", "")), "rev-list", "--count", f"{sha}..main")
    if code != 0:
        return UNKNOWN, f"running release {sha[:8]}; cannot compare it with main ({out.strip()[:80]})"
    ahead = int(out.strip() or 0)
    if ahead == 0:
        return OK, f"running release {sha[:8]} = main"
    return UNKNOWN, (f"main is {ahead} commit{'s' if ahead != 1 else ''} ahead of the running release {sha[:8]} "
                     f"— run `engram release`")


#: the three things the terminal can have said about a registered server. *Not checked* is its answer in a
#: folder it does not trust yet: the server is registered and nobody looked, which is neither a pass nor a fault.
MCP_CONNECTED, MCP_NOT_CONNECTED = "connected", "NOT connected"
MCP_NOT_CHECKED_SAID = "Not checked"
MCP_NOT_CHECKED = ("registered, and not checked in this folder: Claude Code checks a server only in a folder it "
                   "trusts. Start `claude` here once, or run `engram doctor` from a folder you work in")


def mcp_registration() -> tuple[str, str]:
    """WHICH name is registered, and therefore what tool prefix the agent must call."""
    if not shutil.which("claude"):
        return UNKNOWN, "the `claude` CLI is not on PATH — cannot read MCP registrations"
    code, out = _run("claude", "mcp", "list", timeout=60)
    if code != 0 and not out:
        return UNKNOWN, "could not query `claude mcp list`"
    lines = [l for l in out.splitlines() if "engram" in l.lower()]
    if not lines:
        return BAD, "no engram MCP server registered — run install.sh (it registers user-scope `engram`)"
    out_lines, states = [], []
    for line in lines:
        name = line.split(": ", 1)[0].strip() if ": " in line else line.strip()
        state = MCP_CONNECTED if ("✔" in line or "Connected" in line) else MCP_NOT_CONNECTED
        if MCP_NOT_CHECKED_SAID in line:
            state = MCP_NOT_CHECKED
        states.append(state)
        # The tool prefix is derived from the registered NAME, which is the whole point of this check.
        prefix = "mcp__" + name.replace(":", "_").replace("-", "_") + "__"
        out_lines.append(f"{name}  {state}  → tools are `{prefix}engram_ask`")
    # the mark is decided by the STATE, never by a word of the sentence (*NOT connected* holds "connected").
    mark = OK if MCP_CONNECTED in states else BAD
    if mark == BAD and MCP_NOT_CHECKED in states:
        mark = INFO
    return mark, "; ".join(out_lines)


def disk(root: Path) -> tuple[str, str]:
    """Room on the store's filesystem — BEFORE the daemon row, because a full disk makes every row after it
    unreliable: the lanes were 'stalled' for 16 h and this was why.
    """
    try:
        from engram import disk as _disk
        h = _disk.headroom(root)
    except Exception as exc:  # silent-ok: reports outward as UNKNOWN + a why; never asserts health it lacks
        return UNKNOWN, f"could not read free space: {exc}"
    if not h["ok"]:
        return BAD, (f"{_disk.human(h['free'])} free on {h['mount']} — below the "
                     f"{_disk.human(h['floor'])} floor (`disk_floor_mb`): writes are failing or about "
                     f"to (ENOSPC), and every row below is unreliable while this is true")
    return OK, f"{_disk.human(h['free'])} free on {h['mount']} (floor {_disk.human(h['floor'])})"


#: what the worker row says when no worker process holds the store.
NOT_RUNNING = "the background worker is NOT RUNNING"


def worker_not_running(root: Path, derived: dict) -> str | None:
    """No worker process holds this store: the sentence that says so, with what starts it HERE. Else
    `None`.
    """
    import os
    from engram import lanes as _lanes, persist
    if persist.daemon_alive(root) or persist.is_disposable(root):
        return None
    fast = derived.get(_lanes.FAST) or {}
    age = fast.get("age_s")
    ago = "" if age is None else (f" (its last capture finished {int(age)} s ago)" if age < 120 else
                                  f" (its last capture finished {int(age // 60)} min ago)" if age < 7200 else
                                  f" (its last capture finished {int(age // 3600)} h ago)")
    if os.environ.get("ENGRAM_PERSIST", "auto") == "off":
        return f"{NOT_RUNNING}{ago}, and its start is switched off (`ENGRAM_PERSIST=off`): run `engram daemon`"
    by = persist.starter(root)
    if by is None:
        return f"{NOT_RUNNING}{ago}: run `engram init`, or start a coding session: either starts it"
    if fast.get("state") in _lanes.HEALTHY_STATES:
        return None
    return f"{NOT_RUNNING}{ago}, and {by} has not started it again: `engram init` sets it up again"


def daemon(root: Path) -> tuple[str, str]:
    """The worker's row, as every surface reads it: the mark and the sentence of `daemon_row`."""
    return daemon_row(root)[:2]


def daemon_row(root: Path) -> tuple[str, str, bool]:
    """Liveness DERIVED from work completing — never from a process existing (the 11h54m scar)."""
    try:
        from engram import config as _config, lanes as _lanes
        cfg = _config.load(root)
        derived = {l: _lanes.derive_state(l, cfg) for l in _lanes.LANES}
        # 🚨 RENDER THE FAULT, not just the timing word. A lane starved by a full
        # disk read `stalled` here for 16.5 hours and never said why. A `fault` field that
        # no surface prints is recorded, correct, and consumed by nobody.
        states = {l: (f"{d['state']}:{d['fault']}" if d.get("fault") else d["state"])
                  for l, d in derived.items()}
    except Exception:      # silent-ok: reports outward as UNKNOWN + a why; a health check may never assert health it lacks
        return UNKNOWN, "could not derive lane health", False
    # `running` is healthy, and it is judged on the STATE, never on the composed words: a waiting lane
    # carries its reason (`waiting:the day's token budget is spent …`) and is healthy all the same.
    bad = {l: states[l] for l, d in derived.items() if d["state"] not in _lanes.HEALTHY_STATES}
    if all(d["state"] == "unknown" for d in derived.values()):
        return UNKNOWN, _never_ran(root), False
    try:
        stopped = worker_not_running(root, derived)
    except Exception as exc:                # the row is still told, from the cycles alone; the cause goes to the log
        from engram import logs as _logs
        _logs.swallowed("doctor", "asking whether the background worker runs", exc)
        stopped = None
    if stopped:
        return BAD, stopped, True
    detail = " · ".join(_lane_words(l, s) for l, s in states.items())
    return ((OK, detail) if not bad else (
        BAD if any(v.startswith("stalled") for v in bad.values()) else UNKNOWN, detail)) + (False,)


#: the sentences of the `model` row that a proof reads, each in one place.
MODEL_OFF_SAID = "off: nothing is sent to a model"
MODEL_NO_KEY_SAID = "ON, and NO KEY was found: no call is made"
#: the key is in the environment of the shell that ran `doctor`, and in no file the worker reads.
MODEL_KEY_SHELL_ONLY_SAID = "the key is in this shell only"
MODEL_WAITING_SAID = "WAITING, no call is made now"
MODEL_NOT_CALLED_SAID = "no call has been made yet"
FRAMING_ON_SAID = "framing on"
FRAMING_OFF_SAID = "framing off"


def model(root: Path) -> tuple[str, str]:
    """Is the model ON, was a KEY found, and has a call been ANSWERED? One row, from what the product
    already knows: the profile, `llm.provider_status` and `lanes._llm_health`, the one place model
    health is decided.
    """
    try:
        from engram import config as _config, lanes as _lanes, llm as _llm
        cfg = _config.load(root)
        st = _llm.provider_status(root)
        if not cfg.enables("llm"):
            unused = f" A key is reachable ({st['key_source']}) and is not used." if st["key"] else ""
            return INFO, (f"{MODEL_OFF_SAID} (`profile` is `{cfg.profile}`).{unused} "
                          f"`engram config-set profile full` turns it on")
        if not st["key"]:
            places = ", then ".join(f"`{place}`" for place in st["looked_in"])
            return UNKNOWN, f"{MODEL_NO_KEY_SAID}. Looked in {places}"
        # the model the calls RUN on. `st["model"]` is the configured name; when the provider retired it the
        # product moved to the newer version of the same line (`llm.resolve`), and this row went on naming the old one.
        # Read from the cached adoptions only: this row never asks the provider anything.
        named = f"`{st['model']}`"
        _runs = _llm.adoptions(root).get(st["model"])
        if _runs:
            named = f"`{_runs}` (set as `{st['model']}`, which the provider retired)"
        if _llm.key_only_in_environment(root):
            return UNKNOWN, (f"on · {named} at {st['base_url']} · key from {st['key_source']} · "
                             f"{MODEL_KEY_SHELL_ONLY_SAID}: the background worker is started by the system and "
                             f"does not see a variable exported here, so it makes no call. Put the key into "
                             f"`{_config.machine_secrets_path()}`, under `[llm]`, as `api_key`")
        framing = (FRAMING_ON_SAID if cfg.frames_enabled else
                   f"{FRAMING_OFF_SAID}: sessions are not turned into frames "
                   f"(`engram config-set frames_enabled true` turns it on)")
        where = f"on · {named} at {st['base_url']} · key from {st['key_source']}"
        # A day limit of 0, a spent day or a refusal by the operator's own function: the worker's own
        # question and its own words, so this row and the lane can never give two reasons.
        waiting = ("" if _lanes.may_spend_tokens(root, cfg) else
                   f" · {MODEL_WAITING_SAID}: {_lanes._skip_reason(root, cfg)}")
        health = _lanes._llm_health(root, cfg)
        reachable = health.get("reachable")
        if reachable == "failed":
            return UNKNOWN, (f"{where} · NOT ANSWERING: {health.get('why') or 'no detail recorded'}"
                             f"{waiting} · {framing}")
        if reachable == "unknown":
            return INFO, (f"{where} · {MODEL_NOT_CALLED_SAID}: the first one the worker makes shows here whether "
                          f"the model answers{waiting} · {framing}")
        note = f" ({health['why']})" if health.get("why") else ""
        return (INFO if waiting else OK), (f"{where} · answering, last call {health.get('checked')}{note}"
                                           f"{waiting} · {framing}")
    except Exception as exc:                # the report goes on without this row's facts; the cause goes to the log
        from engram import logs as _logs
        _logs.swallowed("doctor", "reading the model's settings", exc)
        return UNKNOWN, "could not read the model's settings — the cause is in the log"


#: Each background lane named by its JOB, the way a user knows it — not by its cadence name (fast/work/slow).
LANE_JOB = {"fast": "capture", "work": "model work", "slow": "upkeep"}
#: Each lane state in words. A state with no entry prints as itself: a new state is never hidden.
STATE_WORDS = {"ok": "working", "running": "working", "late": "one cycle late", "stalled": "STOPPED",
               "wedged": "STUCK (its cycles run, its queue does not move)", "unknown": "not run yet",
               "waiting": "waiting"}                   # held by a limit; the reason follows in brackets


def _lane_words(lane: str, state: str) -> str:
    """`stalled:ENOSPC` → `upkeep STOPPED (ENOSPC)`: the job, the state in words, and the fault kept
    verbatim.
    """
    base, _, fault = state.partition(":")
    words = f"{LANE_JOB.get(lane, lane)} {STATE_WORDS.get(base, base)}"
    return f"{words} ({fault})" if fault else words


def _never_ran(root: Path) -> str:
    """No lane has ever completed a cycle: a fresh install, or a background worker nothing will start —
    said as which.
    """
    import os
    from engram import persist
    try:
        by = persist.starter(root)
    except Exception as exc:   # silent-ok: said in the sentence returned; a health line may not fail on what it reads
        return (f"the background worker has not finished a cycle yet, and what starts it could not be read ({exc!r}); "
                f"if this stays, run `engram daemon`. Capture and recall work without it")
    if by:
        return (f"the background worker has not finished a cycle yet — {by} starts it within 5 minutes of "
                f"`engram init`; if this stays, run `engram daemon`. Capture and recall work without it")
    if os.name == "nt":
        return ("the background worker is not started for you on Windows yet — run `engram daemon` in a terminal "
                "you leave open; capture and recall work without it")
    return f"{persist.NO_STARTER} — {persist.NO_STARTER_REMEDY}. Capture and recall work without it"


def cron(root: Path) -> tuple[str, str]:
    """Is the crontab's engram watchdog line one this engram would write?"""
    from engram import persist
    if os.name == "nt":                    # Windows keeps the worker alive with a Scheduled Task, not cron
        if persist.windows_task_installed():
            return OK, f"the Scheduled Task {persist.windows_task_name()} checks the background worker every 5 minutes"
        return BAD, ("no Scheduled Task keeps the background worker running — run `engram init` "
                     "(the installer does) to create it")
    if not shutil.which("crontab"):
        # this was a green tick three lines after `engram init` had warned that nothing starts the worker.
        # With no crontab there is no line to judge, so the row says what DOES start the worker, or init's own words.
        try:
            starts_it = persist.starter(root)
        except Exception as exc:           # silent-ok: said in the row returned; a health line may not fail on what it reads
            return UNKNOWN, f"no `crontab` on this machine, and what starts the background worker could not be read ({exc!r})"
        if starts_it:
            return OK, f"no `crontab` on this machine, and none is needed: {starts_it} starts the background worker"
        return INFO, f"{persist.NO_STARTER} — {persist.NO_STARTER_REMEDY}"
    try:
        stale = persist.stale_watchdog_lines(root)
    except OSError as exc:                 # silent-ok: reports outward as UNKNOWN + a why
        return UNKNOWN, f"could not read the crontab: {exc}"
    frozen = [ln for ln in stale if persist.checks_liveness_itself(ln)]
    if frozen:
        return BAD, (f"the crontab's engram watchdog line was written by an older engram and checks daemon.pid itself; "
                     f"it cannot read the record this engram writes, so it restarts the daemon every 5 minutes: "
                     f"{frozen[0].strip()!r} — run `engram init` to replace it (or remove it with `crontab -e`)")
    if stale:
        return UNKNOWN, (f"the crontab's engram watchdog line is not the one `engram init` would write now (another "
                         f"interpreter or store): {stale[0].strip()!r} — run `engram init` if that is not intended")
    return OK, "no stale engram watchdog line in the crontab"


def _installed_hook_configs() -> list[Path]:
    """Every place a terminal may declare engram hooks, in the order a reader should think about them."""
    home = Path.home() / ".claude"
    out = [home / "settings.json"]
    for base in ("plugins",):
        root = home / base
        if root.exists():
            out += sorted(p for p in root.rglob("hooks/hooks.json") if "engram" in str(p))
    return out


def _wired_subcommands() -> dict[str, set[str]]:
    """`{hook event: {engram subcommand, …}}` across every installed config."""
    wired: dict[str, set[str]] = {}
    for path in _installed_hook_configs():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for event, entries in (data.get("hooks") or {}).items():
            for entry in entries or []:
                for hook in (entry.get("hooks") or []):
                    cmd, args = hook.get("command") or "", hook.get("args") or []
                    if args:
                        if Path(str(cmd)).name != "engram":
                            continue
                        sub = " ".join(str(a) for a in args)
                    else:
                        parts = str(cmd).split()
                        if not parts or Path(parts[0]).name != "engram":
                            continue
                        sub = " ".join(parts[1:])
                    if sub:
                        wired.setdefault(event, set()).add(sub)
    return wired


def _wired_limits() -> "list[tuple[str, str, object]]":
    """`(hook event, engram subcommand, its `timeout` or None)` for every hook entry of the plugin copy the
    terminal LOADS — the active install the host's registry names (`installed_plugin.engram_installs`).
    """
    from engram import installed_plugin as _installed
    out = []
    try:
        installs = _installed.engram_installs(Path.home() / ".claude")
    except (OSError, ValueError):                      # silent-ok: `plugin_install` reports a registry nobody can read
        return out
    for install in installs:
        try:
            data = json.loads((install.install_path / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):                  # silent-ok: `plugin_install` reports an install tree that is missing or broken
            continue
        for event, entries in (data.get("hooks") or {}).items():
            for entry in entries or []:
                for hook in (entry.get("hooks") or []):
                    if hook.get("args") and Path(str(hook.get("command") or "")).name == "engram":
                        out.append((event, " ".join(str(a) for a in hook["args"]), hook.get("timeout")))
    return out


def hooks() -> tuple[str, str]:
    """Does the terminal call everything the TRANSCRIPT depends on?"""
    from engram import hooks_contract
    wired = _wired_subcommands()
    if not wired:
        return BAD, ("NO engram hooks are installed anywhere (settings.json or any plugin) — nothing "
                     "is captured, so no session becomes a page. Install the Claude Code plugin: "
                     "`claude plugin marketplace add ad-astra26/engram-public && "
                     "claude plugin install engram@engram -s user`.")
    gaps = hooks_contract.missing(wired)
    if gaps:
        worst = "; ".join(f"{ev} -> `engram {cmd}` ({why.split('.')[0]})" for ev, cmd, why in gaps[:3])
        more = f" (+{len(gaps) - 3} more)" if len(gaps) > 3 else ""
        return BAD, (f"{len(gaps)} REQUIRED hook(s) are NOT installed: {worst}{more}. "
                     f"The transcript is incomplete and every page written meanwhile is degraded. "
                     f"Re-install the plugin hooks so the installed set matches this build.")
    resolvable = shutil.which("engram") is not None
    if not resolvable:
        return BAD, ("every required hook is wired, but the `engram` binary they spawn DOES NOT "
                     "resolve — every session will error")
    undelivered = hooks_contract.undeliverable(wired)
    if undelivered:
        worst = "; ".join(f"{ev} -> `engram {cmd}`" for ev, cmd, _ in undelivered[:3])
        return BAD, (f"{len(undelivered)} hook(s) are wired where their output CANNOT REACH THE "
                     f"MODEL: {worst}. They run and exit 0, so every other check calls this "
                     f"healthy, and the feature is silently dead.")
    soft = hooks_contract.missing_advised(wired)
    unlimited = hooks_contract.unlimited(_wired_limits())
    n = sum(len(v) for v in wired.values())
    return OK, (f"{n} engram hook reference(s); every REQUIRED hook is wired and the binary resolves"
                + (f" · {len(soft)} advised hook(s) absent: "
                   f"{', '.join(f'{ev}:{c}' for ev, c, _ in soft[:3])}" if soft else "")
                + (f" · {len(unlimited)} hook(s) carry no time limit of their own, so a stalled one can hold a turn "
                   f"for the terminal's default: update the plugin, then start a new session" if unlimited else ""))


def _current_uid():
    """This process's uid, or `None` where the platform has no such concept."""
    import os
    return _portable.getuid()


def _user_name(uid) -> str:
    """A uid as a login name, falling back to the number. Never raises: an unknown uid is a normal state on
    a box whose passwd entry was removed.
    """
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except Exception:                      # silent-ok: the number is still a usable answer
        return str(uid)


def store_owner(root):
    """Can the person ASKING actually use this store?"""
    from pathlib import Path
    uid = _current_uid()
    if uid is None:
        # Windows has no uid; a store inside the user's profile is guarded by the profile's own permissions (the
        # user, administrators and SYSTEM). Outside it, engram cannot say who else may open it.
        try:
            inside = Path(root).resolve().is_relative_to(Path.home().resolve())
        except (OSError, ValueError):
            inside = False
        if inside:
            return OK, "the store is inside your user profile, which only you (and administrators) can open"
        return UNKNOWN, ("cannot tell — Windows has no uid, and the store is outside your user profile; make sure only "
                         "you can open it")
    try:
        owner = Path(root).stat().st_uid
    except OSError as exc:
        return UNKNOWN, f"cannot read the store's owner ({exc})"
    if owner == uid:
        return OK, f"running as {_user_name(uid)}, who owns the store"
    me, them = _user_name(uid), _user_name(owner)
    return BAD, (f"you are {me}, the store is owned by {them} — commands may succeed anyway (root "
                 f"bypasses `drwx------`) and leave {me}-owned files the DAEMON, which runs as "
                 f"{them}, can never write. Run:  su - {them} -c 'engram <cmd>'")


# Files the HOST writes into the installed cache. Counting these as drift makes the check red on
# every healthy box, and a gate that is always red is ignored — worse than none, because it looks
# like protection.
_HOST_WRITTEN = {".in_use"}


def _tree(base: Path) -> dict[str, bytes]:
    """Every file under `base` as `relative path -> bytes`, minus what the host writes itself."""
    out: dict[str, bytes] = {}
    for f in sorted(base.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(base).as_posix()
        if rel in _HOST_WRITTEN or rel.split("/")[0] in _HOST_WRITTEN:
            continue
        try:
            out[rel] = f.read_bytes()
        except OSError:
            continue
    return out


def plugin_install(claude_dir: Path | None = None) -> tuple[str, str]:
    """Is the INSTALLED plugin **exactly its source, at the current version**?"""
    from engram import installed_plugin as _installed
    claude = claude_dir or (Path.home() / ".claude")
    markets_f = claude / "plugins" / "known_marketplaces.json"
    if not _installed.registry_path(claude).exists():
        return UNKNOWN, "no plugin install found — nothing to compare"
    try:
        # the ONE reader of the host's install record, shared with `mcp_server`'s skill fingerprint.
        installs = _installed.engram_installs(claude)
        markets = json.loads(markets_f.read_text()) if markets_f.exists() else {}
    except (OSError, ValueError) as exc:
        return UNKNOWN, f"could not read the plugin registry: {exc}"

    rows, broken = [], False
    for name, market, version, install_path in installs:
        location = ((markets.get(market) or {}).get("installLocation") or "")
        if not location or not Path(location).exists():
            rows.append(f"{name} {version} — marketplace {market!r} is not on disk, cannot verify")
            continue
        # The marketplace manifest says where each plugin's source lives; never assume `./plugin`.
        try:
            manifest = json.loads((Path(location) / ".claude-plugin" / "marketplace.json").read_text())
            rel = next(p.get("source", "./plugin") for p in manifest.get("plugins", [])
                       if p.get("name") == name)
        except (OSError, ValueError, StopIteration):
            rows.append(f"{name} {version} — marketplace {market!r} does not declare {name!r}")
            continue
        source = (Path(location) / rel).resolve()
        if not source.exists() or not install_path.exists():
            rows.append(f"{name} {version} — source or install tree missing, cannot verify")
            continue
        try:
            available = json.loads(
                (source / ".claude-plugin" / "plugin.json").read_text()).get("version", "?")
        except (OSError, ValueError):
            available = "?"
        if available != "?" and available != version:
            broken = True
            rows.append(f"{name} {version} installed · {available} available in {market!r} — "
                        f"run: claude plugin update {name}@{market}")
            continue
        here, there = _tree(install_path), _tree(source)
        drift = sorted(set(here) ^ set(there)) + \
                sorted(k for k in set(here) & set(there) if here[k] != there[k])
        if drift:
            broken = True
            rows.append(f"{name} {version} — the INSTALLED tree differs from its source in "
                        f"{len(drift)} file(s): {', '.join(drift[:4])}"
                        f"{' …' if len(drift) > 4 else ''} — the version did not move with the "
                        f"content (the cache is keyed on it, so it is never re-extracted), or a "
                        f"hand-copy bypassed the update path")
        else:
            rows.append(f"{name} {version}, matches its {market!r} source")
    if not rows:
        return UNKNOWN, "no engram plugin install found — nothing to compare"
    return (BAD if broken else OK), "; ".join(rows)


def recall_rate(root: Path, sample: int = 25, *, live: bool = False) -> tuple[str, str]:
    """**Can Engram still answer the questions its own pages claim to answer?**"""
    from engram import health as _health
    if live:
        try:
            measure_recall(root, sample, by="doctor --recall")
        except Exception as exc:                          # noqa: BLE001
            from engram import logs as _logs
            _logs.swallowed("doctor", "scoring recall", exc)
            return UNKNOWN, f"could not score recall: {type(exc).__name__}: {exc}"
    g = _health.read_recall(root)
    if g is None:
        return UNKNOWN, ("not measured yet — the slow lane measures it each tick; `engram doctor --recall` "
                         "measures it now")
    age = time.time() - float(g.get("at") or 0)
    when = f"{age / 60:.0f} min ago" if age < 5400 else f"{age / 3600:.1f} h ago"
    if age > RECALL_STALE_S:
        return UNKNOWN, (f"stale — last measured {when}; the slow lane has not measured it since "
                         f"(`engram doctor --recall` measures it now)")
    if not g.get("asked"):
        # an empty sweep is not a pass. On a NEW store it is expected, and said as information.
        if len(list((Path(root) / "pages").glob("*.md"))) < FRESH_STORE_PAGES:
            return INFO, "nothing to measure yet — a new store; recall is scored once pages declare their questions"
        return UNKNOWN, "no page declares the question it answers — nothing to score"
    pct = float(g["rate"]) * 100
    # the MARK follows the author-worded rate only, a deliberate choice; the paraphrase figure is SHOWN, never alarmed
    mark = OK if pct >= 90 else (UNKNOWN if pct >= 60 else BAD)
    window = f"over 24 h, {g.get('samples', 1)} sample(s)" if g.get("samples", 1) > 1 else "one sample"
    return mark, (f"author-worded: {g['answered']}/{g['asked']} ({pct:.0f}%) {window} — the page's own question, the "
                  f"EASY case; newest measured {when} by {g.get('by') or 'an unrecorded measurer'} · "
                  f"{_paraphrase_line(root)} — GAUGES, not a full sweep (`engram oracle`)")


#: what `doctor` says when no realistic set is configured. ONE home: the proof imports it.
NO_EVAL_SET = "realistic questions: no set configured (`recall_eval_set`)"


def _paraphrase_line(root: Path) -> str:
    """The realistic case, beside the author-worded rate and never merged into it."""
    from engram import config as _config, health as _health
    if not getattr(_config.load(root), "recall_eval_set", ""):
        return NO_EVAL_SET
    p = _health.read_paraphrases(root)
    if p is None:
        return "realistic questions: not measured yet (the daily run measures them)"
    age = time.time() - float(p.get("at") or 0)
    when = f"{age / 3600:.0f} h ago" if age >= 3600 else f"{age / 60:.0f} min ago"
    rate = f"{float(p['rate']) * 100:.0f}%" if p.get("rate") is not None else "—"
    stale = f", {p['total'] - p['present']} of the set's questions name only pages that no longer exist" if p.get("present") != p.get("total") else ""
    none = f", {p['none']} with no answering page" if p.get("none") else ""
    none += f", {p['partial']} answered only in part" if p.get("partial") else ""
    return f"realistic questions: {p['answered']}/{p['asked']} ({rate}){stale}{none}, measured {when}"


#: two slow ticks: a recall figure older than this is not current, and never reads as a pass.
RECALL_STALE_S = 7200.0


def measure_recall(root: Path, sample: int = 25, *, by: str = "the slow lane") -> dict:
    """Run the 25-question sample through the real `ask` and STORE it — the slow lane calls this every
    tick.
    """
    from engram import health as _health, oracle
    # seeded by the hour — reproducible, and a different draw every tick
    s = oracle.score(root, limit=sample, seed=time.strftime("%Y%m%d%H"))
    _health.save_recall(root, {**s, "sample": sample}, by=by)
    return s


def measure_paraphrases(root: Path) -> dict | None:
    """The configured paraphrase set through the real `ask`, STORED — the daily run calls this."""
    from engram import config as _config, health as _health, oracle
    path = getattr(_config.load(root), "recall_eval_set", "")
    if not path:
        return None
    s = oracle.paraphrase_score(root, Path(path).expanduser())
    _health.save_paraphrases(root, s)
    return s


#: The telemetry event only `session.ensure` writes — its first row is the
#: CUTOVER: before it, a host id in a session slot is history to resolve; after it, one is a defect.
SESSION_MINTED_EVENT = "session-minted"


#: the window `doctor` counts failed, timed-out and slow MCP tool calls over.
MCP_CALLS_DAYS = 7


def mcp_calls(root: Path) -> tuple[str, str]:
    """`(status, message)` — the row `engram doctor` prints. The counting is `mcp_calls_said`."""
    status, _short, message, _todo = mcp_calls_said(root)
    return status, message


#: How many reasons the tool-call row names, commonest first.
MCP_REASONS_SHOWN = 3


def _reasons(rows: list, lead: str) -> str:
    """`<lead>engram_ask×4 “<why>”, …` — the commonest reasons the calls in `rows` carry, or `""`."""
    from collections import Counter
    from engram import digest as _digest
    said = Counter((str(r.get("tool")), str(r.get("why"))) for r in rows if r.get("why"))
    if not said:
        return ""
    return lead + ", ".join(f"{tool}×{n} “{_digest._defang(why)}”" for (tool, why), n in said.most_common(MCP_REASONS_SHOWN))


def mcp_calls_said(root: Path) -> tuple[str, str, str, str]:
    """`(status, short, message, todo)` for the tool calls sessions MET as failures: timed out, failed, or
    slow, over the last `MCP_CALLS_DAYS`. ⚠️ when any timed out or failed — the one place a timeout
    another session saw becomes visible here; ✅ when none did (slow ones are counted, not alarmed on).
    """
    from datetime import datetime, timedelta
    from collections import Counter
    from engram import mcp_server as _mcp, telemetry as _telemetry
    from engram.store import Store as _Store
    try:
        rows = [r for r in _telemetry.read_history(_Store(root), having=(f'"{_mcp.CALL_EVENT}"',),
                                                   since=datetime.now() - timedelta(days=MCP_CALLS_DAYS))
                if r.get("event") == _mcp.CALL_EVENT]
    except Exception as exc:                            # noqa: BLE001 — a check that cannot read says so, never ✅
        from engram import logs as _logs
        _logs.swallowed("doctor", "reading the MCP tool-call record", exc)
        return (UNKNOWN, "the tool-call record cannot be read", f"cannot read the tool-call record: {type(exc).__name__}: {exc}",
                "The row says why the record cannot be read.")
    timed = [r for r in rows if r.get("timed_out")]
    refused = [r for r in rows if r.get("refused") and not r.get("timed_out")]
    errors = [r for r in rows if r.get("error") and not r.get("timed_out") and not r.get("refused")]
    failed = [r for r in errors if "refused" in r]                      # a server that tells the two apart said: failed
    unjudged = [r for r in errors if "refused" not in r]                # a server too old to tell: counted, never alarmed on
    slow = [r for r in rows if not r.get("error") and not r.get("timed_out")]
    counted = timed + failed + slow
    answered = (f" · {len(refused)} refused (a duplicate or an invalid request, not a fault{_reasons(refused, ': ')})"
                if refused else "")
    if unjudged:
        answered += (f" · {len(unjudged)} could not be judged (an error from a tool server started before a refusal was "
                     f"told apart from a failure; it ends with its session: "
                     + ", ".join(f"{t}×{n}" for t, n in Counter(str(r.get("tool")) for r in unjudged).most_common(3)) + ")")
    if not counted:
        return OK, "", f"no failed or slow tool call in {MCP_CALLS_DAYS} days{answered}", ""
    top = ", ".join(f"{t}×{n}" for t, n in Counter(str(r.get("tool")) for r in counted).most_common(3))
    worst = max(float(r.get("wall_s") or 0) for r in counted)
    # the count is the fault's SHORT line; the three tools it happened to most are its detail.
    short = (f"{len(timed)} engram tool call(s) timed out, {len(failed)} failed, {len(slow)} were slow in "
             f"{MCP_CALLS_DAYS} days (worst {worst:.0f} s)")
    unexplained = sum(1 for r in failed if not r.get("why"))
    msg = (f"{len(timed)} timed out, {len(failed)} failed, {len(slow)} slow in {MCP_CALLS_DAYS} days "
           f"(worst {worst:.0f} s) — {top}{_reasons(failed, ' · failed because: ')}"
           + (f" · {unexplained} of {len(failed)} failed with no reason on record (the tool server that answered "
              f"started before reasons were kept)" if failed and unexplained else "")
           + answered)
    todo = ""
    if timed or failed:
        newest = max(str(r.get("ts") or "") for r in timed + failed)
        try:
            clears = (datetime.fromisoformat(newest) + timedelta(days=MCP_CALLS_DAYS)).strftime("%Y-%m-%d")
            todo = (f"Nothing to run: these calls are past. The row clears on {clears}, {MCP_CALLS_DAYS} days after the "
                    f"last one that timed out or failed, if none does again.")
        except ValueError:                              # silent-ok: a row with no readable time still gets a true sentence
            todo = (f"Nothing to run: these calls are past. The row clears {MCP_CALLS_DAYS} days after the last one that "
                    f"timed out or failed, if none does again.")
    return (UNKNOWN if timed or failed else OK), short, msg, todo


def identity(root: Path) -> tuple[str, str]:
    """Does every session slot hold ENGINE's id? No session may be without its session id."""
    try:
        from engram import device, session, telemetry as _telemetry, work as _work
        from engram.chain import Chain
        from engram.store import Store
        store = Store(root)
        schain = Chain(store.chain_path("session"))
        sealed = {s.id for s in session.sessions_from(schain)}
        dev = device.device_id()
        # ONE pass over the history (15 files, 30.5 MB) — `having` is an ANY-of superset filter, and the exact
        # predicates below pick each half's rows out of it
        history = _telemetry.read_history(store, having=(f'"{SESSION_MINTED_EVENT}"', '"session"'))
        minted = [r for r in history if r.get("event") == SESSION_MINTED_EVENT]
        cutover = min((str(r.get("ts", "")) for r in minted), default="")
        slots = [(e.content_hash.split(_work._SEP)[0], e.ts) for e in Chain(store.chain_path("work")).events()
                 if e.kind == "work-claim"]
        slots += [(str(r["session"]), str(r.get("ts", ""))) for r in history
                  if isinstance(r, dict) and r.get("session")]
    except Exception as exc:             # silent-ok: reports outward as UNKNOWN + a why; a health check never asserts health it lacks
        return UNKNOWN, f"could not read the session chain or its writers: {type(exc).__name__}: {exc}"
    after = [(sid, ts) for sid, ts in slots if cutover and ts >= cutover and sid not in sealed]
    if after:
        return BAD, (f"{len(after)} session slot(s) written AFTER the identity door went live hold no engram id "
                     f"(first: {after[0][0]!r} at {after[0][1]}) — a writer bypassed `session.ensure`")
    old = [(sid, ts) for sid, ts in slots if sid not in sealed]
    placed = sum(1 for sid, ts in old if session.resolve_at(schain, dev, sid, ts))
    if not slots:
        return OK, "no sessions recorded yet — the first one you start will be recorded"
    door = f"ids since {cutover[:10]}" if cutover else "session ids not issued yet (no `session-minted` row)"
    if not old:
        return OK, f"all {len(slots)} session records carry their session's id — {door}"
    return OK, (f"{len(slots) - len(old)} of {len(slots)} session slots hold an engram id; {len(old)} older ones "
                f"from before ids existed: {placed} resolve by their time, {len(old) - placed} unknown — {door}")


def told(root: Path) -> tuple[str, str]:
    """The published health verdict, exactly as the sessions read it (`health.read`): one list, never a
    second.
    """
    from engram import health as _health
    faults = _health.read(root)
    if not faults:
        return OK, "no warnings — sessions open without one"
    said = (f"every session opens with one warning: {faults[0].detail} [{faults[0].name}]" if len(faults) == 1 else
            f"every session opens with {len(faults)} warnings, each explained below: " + ", ".join(f.name for f in faults))
    return UNKNOWN, said     # ⚠️, never ❌ — see the docstring


def config_projects(root: Path) -> tuple[str, str]:
    """`[projects]` declarations an older `engram config-set` turned into text: each one silently stopped
    applying, so its sessions were filed under the wrong project or none.
    """
    from engram import config as _config
    bad = _config.damaged_project_lists(root)
    if not bad:
        return OK, "no [projects] declaration is damaged"
    return BAD, (f"[projects] {', '.join(sorted(bad))}: turned into text by an older `engram config-set`, so "
                 f"{'it does' if len(bad) == 1 else 'they do'} not apply — `engram repair` restores "
                 f"{'it' if len(bad) == 1 else 'them'} (the comments that command dropped cannot be recovered)")


def store_format(root: Path) -> tuple[str, str]:
    """The store's format against this engram's, and the last migration with its backup."""
    from engram import storefmt
    try:
        fmt = storefmt.read(root)
    except ValueError as exc:
        return BAD, f"{exc} — restore the store from a backup (`engram restore`)"
    if storefmt.fingerprint() != storefmt.FINGERPRINTS.get(storefmt.STORE_FORMAT):
        return BAD, (f"this engram's page types do not match the format it declares ({storefmt.STORE_FORMAT}) — a build "
                     f"defect: reinstall with the installer, and report it")
    if fmt is None:
        return UNKNOWN, "no store yet"
    sealed_fmt, sealed_mig = storefmt.sealed(root)
    if sealed_fmt is not None and sealed_fmt != fmt:
        return BAD, (f"FORMAT says {fmt} but the sealed record says {sealed_fmt} — the file was changed outside engram; "
                     f"restore it, or the store from its pre-upgrade backup")
    last = storefmt.last_migration(root)
    if last and "from" in last and sealed_mig != f"format-{last.get('from')}-to-{last.get('to')}":
        return BAD, (f"the migrations log says {last.get('from')} -> {last.get('to')} but the sealed record says "
                     f"{sealed_mig} — the log was changed outside engram")
    tail = (f"; last migrated {last.get('at', '?')} ({last.get('from')} -> {last.get('to')}), backup {last.get('backup')}"
            if last and "from" in last else "; never migrated")
    if fmt == storefmt.STORE_FORMAT:
        return OK, f"store format {fmt}, current{tail}"
    if fmt < storefmt.STORE_FORMAT:
        return BAD, (f"store format {fmt}, this engram uses {storefmt.STORE_FORMAT} — run `engram migrate` (it takes a "
                     f"verified backup first){tail}")
    return BAD, f"store format {fmt} was written by a newer engram (this one: {storefmt.STORE_FORMAT}) — run `engram update`"


#: The ONE published install command for this OS — what a broken row tells the reader to run.
INSTALL_COMMAND = ("irm https://engram.is/install.ps1 | iex" if os.name == "nt"
                   else "curl -fsSL https://engram.is/install.sh | sh")


#: A page over the answer budget opens with one line for EVERY section, and
#: nothing bounds that list. A list longer than one answer divided by this gets a row that says so.
SECTION_LIST_OVER = 4
SECTION_LIST_UNBOUNDED = "engram does not bound this list yet"


CYCLE_MEMORY_WARN_PERCENT = 70


def cycle_memory(root: Path) -> tuple[str, str]:
    """How close the last upkeep cycle ran to the memory the system lets its service hold."""
    try:
        doc = json.loads((Path(root) / "daemon_status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):        # silent-ok: reports outward as UNKNOWN — absent is the answer
        return UNKNOWN, "no upkeep cycle has completed yet, so nothing is measured"
    if "memory_cap_mb" not in doc:
        return UNKNOWN, "the last upkeep cycle ran before memory was recorded: the next cycle measures it"
    peak, cap, at = doc.get("peak_mb"), doc.get("memory_cap_mb"), str(doc.get("peak_at") or "")
    where = f", reached in {at.replace('/', ', step ')}" if at else ""
    if not cap:
        return OK, ("no memory cap applies to the upkeep cycle on this system"
                    + (f" (it peaked at {peak:,} MB{where})" if peak else ""))
    if not peak:
        return UNKNOWN, f"the service may hold {cap:,} MB; the last upkeep cycle recorded no memory figure of its own"
    said = (f"the upkeep cycle peaked at {peak:,} MB{where} — {peak * 100 // cap}% of the {cap:,} MB the service "
            f"may hold")
    if peak * 100 < CYCLE_MEMORY_WARN_PERCENT * cap:
        return OK, said
    need = -(-peak * 100 // CYCLE_MEMORY_WARN_PERCENT // 1024)   # the smallest whole-GB cap this peak is under the share of
    return UNKNOWN, (f"{said}. Past the cap the system kills the cycle, and that hour's upkeep does not happen. "
                     f"`engram config-set daemon_memory_max {need}G`, then `engram init`, writes a higher cap into the "
                     f"service; this row clears on the first cycle under {CYCLE_MEMORY_WARN_PERCENT}%.")


def section_lists(root: Path) -> tuple[str, str]:
    """"""
    from engram import opened as _opened, paths as _paths, router as _router, schema as _schema
    budget = _router.ASK_TEXT_BUDGET_CHARS
    limit = budget // SECTION_LIST_OVER
    longest = sections = over = 0
    for page in sorted((root / "pages").glob("*.md")):
        try:
            if page.stat().st_size <= budget:
                continue                                  # within one answer: it opens whole, with no list
            declared = re.search(r"^kind:\s*(\S+)", _paths.read_frontmatter(page), re.M)
            kind = declared.group(1) if declared else ""
            if not _schema.opens_by_name(kind):
                continue                                  # never opened, so it has no page view
            spans = _opened.spans(page, kind)
        except OSError:                                   # silent-ok: a page removed while the store is scanned is not a page to measure
            continue
        if not any(s.raw for s in spans) and sum(s.chars for s in spans) <= budget:
            continue                                      # over the budget in bytes only: it opens whole too
        size = len(_opened.link_lines(page.stem, spans[1:], budget))
        over += size > limit
        if size > longest:
            longest, sections = size, len(spans) - 1
    if not longest:
        return OK, "no page is long enough to open as a list of its sections"
    said = f"{longest:,} chars ({sections} sections)"
    if over:
        return UNKNOWN, (f"{over} page{'' if over == 1 else 's'} open{'s' if over == 1 else ''} with a list of sections over "
                         f"{limit:,} chars (the longest: {longest:,} chars, {sections} sections) — {SECTION_LIST_UNBOUNDED}")
    return OK, f"the longest list of sections a page opens with: {said} — an answer holds {budget:,}"


def _fault_row(mark: str, f) -> None:
    """One fault as the doctor says it: its whole evidence, and under it what to do — when it has a
    sentence.
    """
    print(f"  {mark} {f.name:24} {f.detail}")
    if f.todo:
        print(f"       → {f.todo}")


def fault_report(root: Path, name: str) -> int:
    """`engram doctor <fault-name>` — ONE fault: its by-hand note where it has one (`byhand.NOTES`), else
    its row and its sentence. A fault that does not stand says so. Always 0: it is a reading, and the
    full report holds the verdict.
    """
    from engram import byhand as _byhand
    note = _byhand.NOTES.get(name)
    if note is not None:
        lines = note(root)
        if lines is None:
            print(f"`{name}` does not stand now: there is nothing to do by hand.")
        else:
            print("\n".join(lines))
        return 0
    from engram import health as _health, quality as _quality
    standing = _quality.faults(root)
    standing += [f for f in _health.verdict(root) if f.name not in {q.name for q in standing}]
    found = [f for f in standing if f.name == name]
    if not found:
        print(f"`{name}` does not stand now. `engram doctor` lists every fault that does.")
        return 0
    for f in found:
        _fault_row(UNKNOWN, f)
    return 0


def report(root: Path, *, recall_live: bool = False) -> int:
    """Print every component's real state. Exit non-zero if anything is broken."""
    store_ok, store_msg = (OK, f"{len(list((root / 'pages').glob('*.md')))} pages at {root}") \
        if (root / "pages").exists() else (BAD, f"no store at {root}")
    worker = daemon_row(root)
    rows = [("engine", *engine()), ("release", *release_state()), ("store", store_ok, store_msg),
            ("format", *store_format(root)),             # what the engine may read, and the last migration
            ("sections", *section_lists(root)),
            ("config", *config_projects(root)),         # what an older `config-set` damaged
            ("disk", *disk(root)),                       # above the daemon, see `disk()`
            ("owner", *store_owner(root)),
            ("daemon", *worker[:2]), ("cron", *cron(root)),     # a frozen watchdog line
            ("model", *model(root)),                     # is it on, has it a key, has it answered
            ("memory", *cycle_memory(root)),             # how close the upkeep cycle ran to the service's cap
            ("identity", *identity(root)),                    # every session slot holds engram's id
            ("mcp", *mcp_registration()), ("mcp-calls", *mcp_calls(root)),   # what sessions MET
            ("verdict", *told(root)),                         # what every session is being TOLD
            ("hooks", *hooks()),
            ("plugin", *plugin_install()),
            ("recall", *recall_rate(root, live=recall_live))]
    print("🩺 engram doctor")
    for name, mark, msg in rows:
        print(f"  {mark} {name:8} {msg}")
    broken = [n for n, m, _ in rows if m == BAD]
    reinstall = [n for n in broken if not (n == "daemon" and worker[2])]     # that row says what to do itself
    if reinstall:
        print(f"\n  {BAD} broken: {', '.join(reinstall)}  →  re-run the installer: {INSTALL_COMMAND}")

    from engram import exits as _exits, quality as _quality
    past: list = []
    waiting: list = []                                  # finished sessions the hourly cycle is about to page
    noted: list = []                                    # what happened below the level that warns
    faults = _quality.faults(root, past=past, waiting=waiting, noted=noted)
    if faults:
        print("\n  📉 corpus quality")
        for f in faults:
            _fault_row(BAD, f)
    if past:                                             # said here and nowhere else, and never a failure
        print(f"\n  {PAST} lost more than {_quality.LOSS_WARNED_DAYS} days ago — no longer a warning to any session, kept here")
        for f in past:
            _fault_row(PAST, f)
    if waiting or noted:                                # information, never a red row, and no exit code
        print()
        for f in waiting + noted:
            _fault_row(INFO, f)
    # The `verdict` row says how many warnings every session opens with; each is SAID here, so a reader never meets a
    # bare name. Those the corpus block above already printed are not repeated.
    from engram import health as _health
    told_faults = [f for f in _health.read(root) if f.name not in {q.name for q in faults}]
    if len(told_faults) > 1:
        print("\n  ⚠️  what every session is warned about")
        for f in told_faults:
            _fault_row(UNKNOWN, f)
    elif told_faults and told_faults[0].todo:            # ONE warning is said inside the `verdict` row; its sentence here
        print(f"\n  {UNKNOWN} {told_faults[0].name:24} → {told_faults[0].todo}")
    # ⚠️ Said whether or not anything is wrong: a clean report that quietly
    # omits what it never looked at is the false green this codebase keeps finding.
    print(f"\n  ℹ️  {_quality.NOT_CHECKED_HERE}")
    return _exits.FAILED if (broken or faults) else _exits.OK


def session_now(root: Path) -> tuple[str, str]:
    """WHO this session is — and whether Engram's SessionStart hook actually ran in it."""
    try:
        from engram import cli as _cli, session as _session

        sid = (_session.current(root) or "").strip()
        if not sid:
            return BAD, ("no sealed session — Engram's SessionStart hook did not run here, so "
                         "nothing this session does will be attributed. Check `~/.engram/hooks.log`.")
        project = (_cli._open_sessions(root) or {}).get(sid, "")
        where = f"project `{project}`" if project else "NO PROJECT — writes cannot be scoped"
        return (OK if project else BAD), f"{sid[:8]} sealed · {where} · SessionStart fired"
    except Exception as exc:                              # noqa: BLE001
        # Reported outward AND recorded. Returning the message tells THIS
        # caller; the log is what turns a failure that keeps happening into a countable
        # one, which is exactly what `doctor` reports as *swallowed in the last 24h*.
        from engram import logs as _logs
        _logs.swallowed("doctor", "resolving this session for the session report", exc)
        return UNKNOWN, f"could not resolve this session: {type(exc).__name__}: {exc}"


def owed_now(root: Path, project: str = "") -> tuple[str, str]:
    """What previous sessions left OWED — the thing nobody reads unless it is put in front of them."""
    try:
        from engram import cli as _cli, session as _session

        if not project:
            sid = (_session.current(root) or "").strip()
            project = (_cli._open_sessions(root) or {}).get(sid, "") if sid else ""
        if not project:
            return UNKNOWN, "no project for this session — cannot tell what is owed"
        owed = _cli._owed_across_sessions(root, project)
        if not owed:
            return OK, f"nothing owed on `{project}`"
        # The helper returns the SessionStart BANNER line; strip its decoration so an injected
        # status reads as a sentence instead of as leaked markdown.
        head = re.sub(r"^[▸\s]*owed\s*·\s*", "", owed[0].strip())
        head = re.sub(r"\*\*|`", "", head).replace("\n", " ").strip()
        return UNKNOWN, f"{len(owed)} open promise(s) on `{project}` — first: {head[:120]}"
    except Exception as exc:                              # noqa: BLE001
        # Reported outward AND recorded. Returning the message tells THIS
        # caller; the log is what turns a failure that keeps happening into a countable
        # one, which is exactly what `doctor` reports as *swallowed in the last 24h*.
        from engram import logs as _logs
        _logs.swallowed("doctor", "reading what is owed for the session report", exc)
        return UNKNOWN, f"could not read what is owed: {type(exc).__name__}: {exc}"


def ledger_now(root: Path) -> tuple[str, str]:
    """WHO ELSE is live, and whether they are standing where you are about to work."""
    try:
        from engram import cli as _cli, work as _work
        from engram.chain import Chain
        from engram.store import Store

        claims = _cli._active_claims(root)       # claims under the session holding them now
        if not claims:
            return UNKNOWN, "no live work claims — nobody has claimed anything, including you"
        conts = _work.live_contention(root, claims)      # the shared-checkout rule AND the configured threshold
        if conts:
            where = ", ".join(f"`{sub}` (with {', '.join(sid[:8] for sid in sids)})"
                              for _project, sub, sids in conts[:3])
            return BAD, (f"{len(claims)} live claim(s) · CONTENTION on {where} — coordinate before "
                         f"you touch it")
        return OK, f"{len(claims)} live claim(s), no contention"
    except Exception as exc:                              # noqa: BLE001
        # Reported outward AND recorded. Returning the message tells THIS
        # caller; the log is what turns a failure that keeps happening into a countable
        # one, which is exactly what `doctor` reports as *swallowed in the last 24h*.
        from engram import logs as _logs
        _logs.swallowed("doctor", "reading the work ledger for the session report", exc)
        return UNKNOWN, f"could not read the work ledger: {type(exc).__name__}: {exc}"


def session_report(root: Path) -> int:
    """`engram doctor --session` — is Engram live in THIS conversation? Non-zero if anything is ❌."""
    from engram import exits as _exits

    rows = [("engine", *engine()),
            ("session", *session_now(root)),
            ("daemon", *daemon(root)),
            ("plugin", *plugin_install()),
            ("owed", *owed_now(root)),
            ("ledger", *ledger_now(root))]
    print("🩺 engram — this session")
    for name, mark, msg in rows:
        print(f"  {mark} {name:8} {msg}")
    broken = [n for n, m, _ in rows if m == BAD]
    if broken:
        print(f"\n  {BAD} needs attention: {', '.join(broken)}")
    return _exits.FAILED if broken else _exits.OK


def dedupe_hooks() -> int:
    """Remove engram hooks from `~/.claude/settings.json` when a PLUGIN already declares them."""
    settings = Path.home() / ".claude" / "settings.json"
    plugin_hooks = list((Path.home() / ".claude" / "plugins" / "cache").rglob("hooks/hooks.json"))
    has_plugin_layer = any("engram" in str(p) for p in plugin_hooks)
    if not has_plugin_layer:
        return 0                      # no second layer — these entries are the only one there is
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    removed = 0
    for event, groups in list(data.get("hooks", {}).items()):
        kept_groups = []
        for group in groups:
            kept = [h for h in group.get("hooks", []) if "engram" not in str(h.get("command", ""))]
            removed += len(group.get("hooks", [])) - len(kept)
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
        if kept_groups:
            data["hooks"][event] = kept_groups
        else:
            del data["hooks"][event]
    if removed:
        backup = settings.with_suffix(f".json.bak-engram-dedupe")
        try:
            backup.write_text(settings.read_text(encoding="utf-8"), encoding="utf-8")
            settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except OSError:
            return 0
    return removed
