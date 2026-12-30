"""WHICH PROJECT IS THIS WORK IN — one resolver, one registry, unique ids."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from pathlib import Path

from engram import paths as _paths
from engram import pending as _pending

#: How a user's work is divided into projects. Asked ONCE at install, because a wrong
#: attribution is unrecoverable without a migration while most settings are not.
FOLDER, REPO, DECLARED = "folder", "repo", "declared"
STRATEGIES = (FOLDER, REPO, DECLARED)

REGISTRY = "projects.json"
CACHE = "projects_cache.json"

#: `git` calls are subprocesses on the advisor's hot path. Bounded so a pathological repo cannot hang
#: a hook: a card is an offer, and an offer that blocks the terminal is worse than no card.
GIT_TIMEOUT_S = 2.0

UNASSIGNED = "unassigned"

NAMING_RULES_VERSION = 2

#: How long a registry write waits for its lock — `recalls._locked`'s shape. Two seconds is
#: `session.SEAL_WAIT_S`, the precedent for a write on a hook path; the critical section is one JSON
#: read and two small atomic writes (milliseconds). On a timeout the name is still ANSWERED, unpersisted.
REGISTRY_LOCK_WAIT_S = 2.0


def canonical_remote(url: str) -> str:
    """The ONE identity of a git remote: `host/owner/repo`."""
    import re
    from urllib.parse import urlsplit
    s = (url or "").strip()
    if "://" in s:
        try:
            parts = urlsplit(s)
            host = (parts.hostname or "").lower()   # `.hostname` drops userinfo and port, and lowercases
            out = f"{host}/{parts.path.lstrip('/')}" if host else parts.path
        except ValueError:
            # an unparseable authority (a bad IPv6 bracket) — still never keep a credential
            out = re.sub(r"^[a-z][a-z0-9+.-]*://(?:[^/@]*@)?", "", s, flags=re.I)
    elif _scp_like(s):
        # `[user@]host:path` — git's own rule: a colon before the first slash
        hostpart, _, path = s.partition(":")
        out = f"{hostpart.rsplit('@', 1)[-1].lower()}/{path.lstrip('/')}"
    else:
        out = s                                     # a local path remote keeps its path
    out = out.rstrip("/")
    return (out[:-4] if out.endswith(".git") else out).rstrip("/")


def _scp_like(value: str) -> bool:
    return ":" in value.split("/", 1)[0] and not value.startswith("/")


def _looks_remote(value: str) -> bool:
    """A remote URL (any scheme, or scp-like) rather than a filesystem path."""
    v = (value or "").strip()
    return "://" in v or _scp_like(v)


def _git(cwd: Path, *args: str) -> str:
    """One `git` call, or `""`. Never raises: this runs inside hooks."""
    try:
        out = subprocess.run(("git", *args), cwd=str(cwd), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_S)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""            # silent-ok: git absent or not a repo is a NORMAL state, not a failure
    except Exception as exc:      # noqa: BLE001
        # Named hole: `text=True` decodes the output, so a branch or path with invalid
        # UTF-8 raises `UnicodeDecodeError` — a `ValueError`, not a `SubprocessError` — and this
        # runs INSIDE HOOKS, where the docstring's promise is the whole contract.
        from engram import logs as _logs
        _logs.swallowed("projects", "reading git", exc, advisory=False)
        return ""


def identity(cwd: Path) -> tuple[str, str]:
    """`(kind, value)` — the STABLE thing this directory belongs to."""
    cwd = Path(cwd)
    if remote := _git(cwd, "remote", "get-url", "origin"):
        return "remote", canonical_remote(remote)
    if main := _main_checkout(cwd):
        return "repo", main
    return "folder", str(cwd.resolve())


def _main_checkout(cwd: Path) -> str:
    """The folder of the MAIN repository `cwd` belongs to, or `""` outside a repository."""
    cwd = Path(cwd)
    if common := _git(cwd, "rev-parse", "--git-common-dir"):
        p = Path(common)
        return str((cwd / p if not p.is_absolute() else p).resolve().parent)
    return ""


def _place(cwd: Path) -> str:
    """The path identity this directory has WITHOUT a remote: what `identity` answers for it before
    `origin` exists and after it is removed. A remote first seen here is compared with the entry
    registered for this place.
    """
    return _main_checkout(cwd) or str(Path(cwd).resolve())


def _preferred_name(kind: str, value: str) -> str:
    """The readable name a fresh identity would like."""
    if kind == "remote":
        return canonical_remote(value).rsplit("/", 1)[-1] or "project"
    return Path(value).name or "project"


def _disambiguated(kind: str, value: str) -> str:
    """The name a COLLIDING identity gets. Deterministic, and never touches the incumbent."""
    if kind == "remote":
        parts = canonical_remote(value).split("/")
        owner = parts[-2] if len(parts) >= 2 else "other"
        return f"{owner}/{_preferred_name(kind, value)}"
    parent = Path(value).parent.name or "other"
    return f"{parent}/{Path(value).name}"


def declared_map(root: Path) -> dict[str, list[str]]:
    """`{project: [identities]}` from the store's `[projects]` table — the `declared` strategy."""
    import tomllib
    from engram import logs as _logs
    path = Path(root) / "config.toml"
    if not path.exists():
        return {}
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("projects") or {}
    except (OSError, ValueError) as exc:
        _logs.swallowed("projects", "reading the [projects] declaration", exc)
        return {}
    out: dict[str, list[str]] = {}
    for k, vals in table.items():
        if not (isinstance(vals, list) and vals and all(isinstance(v, str) and v for v in vals)):
            # the value itself is NOT echoed: a declared URL may carry a credential
            _logs.swallowed("projects", f"refusing the [projects] declaration {k!r} "
                                        f"(a {type(vals).__name__}, not a list of strings)",
                            ValueError("a declaration is a TOML list of remote URLs or paths, "
                                       f'e.g. {k} = ["https://github.com/owner/repo.git"]'),
                            advisory=False)
            continue
        out[str(k)] = list(vals)
    return out


def configured_strategy(root: Path) -> str:
    """The strategy this store was installed with. Unknown values fall back to `repo` LOUDLY."""
    from engram import config as _config
    want = getattr(_config.load(Path(root)), "project_strategy", REPO)
    if want in STRATEGIES:
        return want
    from engram import logs as _logs
    _logs.swallowed("projects", f"unknown project_strategy {want!r}",
                    ValueError(f"expected one of {STRATEGIES}"), advisory=False)
    return REPO


def _registry_path(root: Path) -> Path:
    return Path(root) / REGISTRY


def _cache_path(root: Path) -> Path:
    return Path(root) / CACHE


def load_registry(root: Path) -> dict:
    """`{"names": {name: {kind, identity, first_seen}}, "by_cwd": {cwd: name}, "checked": {cwd: epoch}}`.
    Never raises.
    """
    def _read(path: Path) -> dict:
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")) or {})
        except (OSError, ValueError):
            return {}                 # silent-ok: absent registry is a first run, not a failure
        except Exception as exc:      # noqa: BLE001
            # `JSONDecodeError` is a `ValueError` today; the promise above may not rest on
            # that staying true, and an empty registry is the honest answer for one that cannot be
            # read. Said, not silent — an unreadable registry is a real fault, unlike an absent one.
            from engram import logs as _logs
            _logs.swallowed("projects", f"reading {path.name}", exc, advisory=False)
            return {}
    names = _read(_registry_path(root)).get("names", {}) or {}
    for meta in names.values():
        ident = meta.get("identity") if isinstance(meta, dict) else None
        if isinstance(ident, str) and meta.get("kind") in ("remote", "declared") and _looks_remote(ident):
            meta["identity"] = canonical_remote(ident)
    cache = _read(_cache_path(root))
    current = cache.get("rules") == NAMING_RULES_VERSION      # another rules version validates nothing
    return {"names": names, MERGED: _read(_registry_path(root)).get(MERGED, {}) or {},
            "by_cwd": cache.get("by_cwd", {}) or {},
            "checked": (cache.get("checked", {}) or {}) if current else {}}


def _save_registry(root: Path, reg: dict) -> None:
    """Two writes, because the two halves have different lifetimes and different blast radii."""
    from engram.paths import atomic_write
    synced = {"names": reg["names"], **({MERGED: reg[MERGED]} if reg.get(MERGED) else {})}
    for path, payload in ((_registry_path(root), synced),
                          (_cache_path(root), {"by_cwd": reg["by_cwd"], "rules": NAMING_RULES_VERSION,
                                               "checked": reg.get("checked", {})})):
        try:
            atomic_write(path, json.dumps(payload, indent=1, sort_keys=True))
        except OSError as exc:
            from engram import logs as _logs
            _logs.swallowed("projects", f"writing {path.name}", exc)


@contextlib.contextmanager
def _registry_locked(root: Path, wait_s: "float | None" = None):
    """The registry's exclusive lock — `recalls._locked`'s shape: a SIBLING lockfile, because
    `atomic_write` REPLACES `projects.json` by rename and a lock taken on the data file's inode would
    not survive it; `chain`'s own primitives, never a second lock discipline. `TimeoutError` past
    `wait_s`.
    """
    from engram.chain import _unlock, _wait_for_lock
    budget = REGISTRY_LOCK_WAIT_S if wait_s is None else wait_s
    lock = _registry_path(root).with_name(REGISTRY + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+") as lf:              # a+ (never truncate) so the msvcrt byte-lock survives
        if not _wait_for_lock(lf, budget):
            raise TimeoutError(f"the project registry lock was held longer than {budget}s")
        try:
            yield
        finally:
            _unlock(lf)


def known(root: Path) -> list[str]:
    """Every project this store is active in: the list engram was asked to maintain."""
    return sorted(load_registry(root)["names"])


#: The registry key for the names merged into others. It syncs with `names`: one name per project on every host.
MERGED = "merged"
_MERGED_MEMO: dict = {}


def _survivor(merged: dict, name: str) -> str:
    """The name `name` is read as, through every merge after it. A cycle cannot be written
    (`_record_merge`); a hand-edited one ends at the first name met twice.
    """
    seen = {name}
    while name in merged:
        record = merged[name]
        name = str((record.get("into") if isinstance(record, dict) else "") or name)
        if name in seen:
            break
        seen.add(name)
    return name


def merged_into(root: Path) -> dict[str, str]:
    """`{a merged name: the name that survives}` — the ONE reading of the alias every reader of a stored
    name uses.
    """
    path = _registry_path(root)
    try:
        st = path.stat()
    except OSError:
        return {}                     # silent-ok: no registry yet is a first run, and it has merged nothing
    key, stamp = str(path), (st.st_mtime_ns, st.st_size)
    hit = _MERGED_MEMO.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    out: dict[str, str] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        merged = raw.get(MERGED) if isinstance(raw, dict) else None
        if isinstance(merged, dict):
            out = {old: _survivor(merged, old) for old in merged}
    except (OSError, ValueError):
        out = {}                      # silent-ok: `load_registry` reports an unreadable registry; this read maps nothing
    except Exception as exc:          # noqa: BLE001
        # That this never raises may not rest on which errors a malformed file happens to raise: every hot reader of a
        # session's project comes through here. Said, never silent: names that stop being mapped is a real fault.
        from engram import logs as _logs
        _logs.swallowed("projects", "reading the merged project names", exc, advisory=False)
        out = {}
    _MERGED_MEMO[key] = (stamp, out)
    return out


def canonical(root: Path, name: str) -> str:
    """The project `name` is read as: itself, or the one it was merged into."""
    return merged_into(root).get(name, name)


def names_of(root: Path, project: str) -> list[str]:
    """`project`, then every name merged into it — for a reader that must FIND what was stored under any of
    them (a page's name carries the name its session had).
    """
    return [project, *sorted(old for old, new in merged_into(root).items() if new == project and old != project)]


def _non_project(kind: str, value: str) -> bool:
    """Is this identity a place where NO project is? Then it is `UNASSIGNED`."""
    if kind == "remote":
        return False
    p = Path(value)
    try:
        home = Path.home().resolve()
    except (RuntimeError, OSError):
        home = None                   # silent-ok: no resolvable home is simply not a home to match
    roots = _paths.temp_roots()                   # EVERY temp root, never the caller's `TMPDIR` alone
    if p == home or p.parent == p or p in roots:
        return True
    return kind == "folder" and any(r in p.parents for r in roots)


def _not_a_project_place(where: str) -> bool:
    """The home folder and `/` are never a project, WHATEVER git says there. `_non_project` judges the
    IDENTITY, so a dotfiles repo with a remote at `$HOME` made the home folder a project: a session
    started there is almost never working on its dotfiles. Judged on the LOCATION; only the user's
    declared map still outranks it.
    """
    p = Path(where)
    try:
        home = Path.home().resolve()
    except (RuntimeError, OSError):
        home = None                       # silent-ok: no resolvable home is simply not a home to match
    return p == home or p.parent == p


#: How far a validation stamp is set BACK from the clock: a filesystem mtime comes from a coarser clock
#: than `time.time()`, so a `.git` change made in the same instant could otherwise stamp BELOW the check
#: and be missed. The cost of the margin is one extra `git` call; the cost of a miss is a stale name.
_STAMP_MARGIN_S = 1.0


def _stamp(root: Path, cwd: Path) -> float:
    """The newest change that could alter `cwd`'s answer. `0.0` when none exists."""
    newest = 0.0

    def _m(f: Path) -> None:
        nonlocal newest
        try:
            newest = max(newest, f.stat().st_mtime)
        except OSError:
            return                    # silent-ok: an absent file is no change to stamp

    _m(Path(root) / "config.toml")
    for d in (cwd, *cwd.parents):
        g = d / ".git"
        if not (g.is_dir() or g.is_file()):
            continue
        _m(g)
        common = g
        if g.is_file():               # a worktree: `gitdir: <main>/.git/worktrees/<name>`
            try:
                gitdir = (d / g.read_text(encoding="utf-8").split("gitdir:", 1)[-1].strip()).resolve()
                cd = gitdir / "commondir"
                common = (gitdir / cd.read_text(encoding="utf-8").strip()).resolve() if cd.is_file() else gitdir
            except (OSError, ValueError):
                common = g            # silent-ok: an unreadable pointer leaves its own mtime as the stamp
        _m(common)
        _m(common / "config")
        break
    return newest


def _cached(reg: dict, key: str, stamp: float) -> str:
    """A `by_cwd` hit that is still TRUE, or `""` — the cache is a cache."""
    hit = reg["by_cwd"].get(key)
    if not hit or not (hit == UNASSIGNED or hit in reg["names"]):
        return ""
    checked = reg["checked"].get(key)
    return hit if isinstance(checked, (int, float)) and checked >= stamp else ""


def _declared_name(declared: "dict[str, list[str]]", here: "set[str]") -> str:
    """The declared project whose identities include this directory's, compared canonically."""
    for name, identities in declared.items():
        if here & {canonical_remote(i) if _looks_remote(i) else i for i in identities}:
            return name
    return ""


def _allocate(reg: dict, kind: str, value: str, place: str = "") -> str:
    """Rules 2-4 and 6: an identity already registered keeps its name; a new one takes its preferred name,
    or — when a DIFFERENT identity holds it — the disambiguated one. Mutates `reg`.
    """
    # An identity already registered keeps its name — pages already carry it, so re-deriving a
    # different one would split a project in two, which is the defect this module exists to end.
    # … and so does an identity the entry HAD (`was`): a remote taken away again is the same folder.
    for name, meta in reg["names"].items():
        if isinstance(meta, dict) and (meta.get("identity") == value or value in (meta.get("was") or ())):
            return name
    # … and so does the identity of a name that was MERGED into another: it is that project now.
    merged = reg.get(MERGED) or {}
    for old, record in merged.items():
        entry = (record or {}).get("entry") or {}
        if entry.get("identity") == value or value in (entry.get("was") or ()):
            if _survivor(merged, old) in reg["names"]:
                return _survivor(merged, old)
    want = _preferred_name(kind, value)
    held = reg["names"].get(want)
    if (kind == "remote" and place and isinstance(held, dict)
            and held.get("kind") in ("folder", "repo") and held.get("identity") == place):
        reg["names"][want] = {**held, "kind": kind, "identity": value,
                              "was": sorted({*(held.get("was") or ()), place})}
        return want
    # a merged name is TAKEN. Handed to another identity it would be read as the survivor everywhere.
    taken = set(reg["names"]) | set(merged) | {UNASSIGNED}   # the reserved name is never allocated to a folder
    if want in taken:                             # taken by a DIFFERENT identity ⇒ disambiguate
        want = _disambiguated(kind, value)
        n = 2
        while want in taken:                      # still colliding: deterministic, never a guess
            want, n = f"{_disambiguated(kind, value)}-{n}", n + 1
    reg["names"][want] = {"kind": kind, "identity": value,
                          "first_seen": os.environ.get("ENGRAM_NOW") or _today()}
    return want


def resolve_here(root: Path, strategy: "str | None" = None) -> str:
    """The project of the directory THIS PROCESS is running in — ambient, and it says so."""
    return resolve(root, Path.cwd(), strategy)


def resolve(root: Path, cwd: "str | Path", strategy: "str | None" = None) -> str:
    """THE project name for `cwd`. Registers it on first sight; stable forever after. Never `""`."""
    if cwd is None:
        raise ValueError(
            "projects.resolve() needs a cwd. A terminal that reported none has no situation to "
            "resolve — leave the project unset, or call resolve_here() to mean this process's "
            "directory ON PURPOSE.")
    # `None` means "whatever this store was installed with" — so the ONE install question actually
    # governs all 15 write sites. A hardcoded default here would make that question a setting
    # nobody reads, which is precisely how the built `arc` kind ended up with an empty `focus:` slot.
    strategy = strategy or configured_strategy(root)
    cwd = Path(cwd)
    key = str(cwd)

    # The cache: a hook pays one small JSON read and a few `stat`s instead of a 7.5 ms subprocess.
    if (hit := _cached(load_registry(root), key, _stamp(root, cwd))):
        return hit
    checked = time.time() - _STAMP_MARGIN_S       # BEFORE git is asked: a change made meanwhile re-validates

    declared = declared_map(root)
    resolved = str(cwd.resolve())
    git_kind, git_value = identity(cwd) if (strategy != FOLDER or declared) else ("folder", resolved)
    if git_kind == "remote":                      # canonical before ANY compare, whoever supplied it
        git_value = canonical_remote(git_value)
    kind, value = ("folder", resolved) if strategy == FOLDER else (git_kind, git_value)
    place = _place(cwd) if kind == "remote" else ""          # one more `git` call, on a cache miss only
    claimed = _declared_name(declared, {git_value, value, resolved}) if declared else ""

    def _decide(reg: dict) -> str:
        if claimed:
            reg["names"].setdefault(claimed, {"kind": "declared", "identity": value,
                                              "first_seen": _today()})
            name = claimed
        elif _non_project(kind, value) or _not_a_project_place(resolved):
            name = UNASSIGNED
        else:
            name = _allocate(reg, kind, value, place)
        reg["by_cwd"][key] = name
        reg["checked"][key] = checked
        return name

    try:
        with _registry_locked(root):
            reg = load_registry(root)
            name = _decide(reg)
            _save_registry(root, reg)
            return name
    except TimeoutError as exc:
        # A hook must still get a project. The answer is decided on an unlocked read and NOT persisted,
        # so the next call (lock free) records it; said at ERROR, because a lock held this long is a fault.
        from engram import logs as _logs
        _logs.swallowed("projects", "registering a project (answered, not persisted)", exc,
                        advisory=False)
        return _decide(load_registry(root))


#: The name of the door a session's project is sealed through. The SAME function — one namer.
session_project = resolve


def _today() -> str:
    from datetime import date
    return date.today().isoformat()


# ── REPAIRING WHAT THE BASENAME RULE MIS-FILED ─────────────────────────────────────────────

#: Evidence of which project a COMMAND belongs to, read from the command itself. Ordered by strength
#: and matched ONLY against projects already known to exist — inventing a project name is the exact
#: failure being repaired, so a pattern may recognise a project, never create one.
_EVIDENCE = (
    r"/projects/([A-Za-z0-9._-]+)",        # cd /…/projects/engram && …
    r"-projects-([A-Za-z0-9._-]+?)/",
    r"git\s+-C\s+([A-Za-z0-9._-]+)",       # git -C chciwebonline worktree add …
)

WAS_FIELD = "projects_was"
_RUN = " run="


def known_projects(root: Path) -> set[str]:
    """Every project name the store already uses — the closed vocabulary inference may draw on."""
    from engram import store as _store
    out: set[str] = set()
    for p in (Path(root) / "pages").glob("*.md"):
        out |= set(_store.projects_of(_store.frontmatter_of(p)))
    return out


def infer_project(text: str, vocabulary: "set[str]") -> "str | None":
    """The ONE project this command's text points at, or `None` when it is not unanimous."""
    import re
    hits: set[str] = set()
    for pattern in _EVIDENCE:
        for raw in re.findall(pattern, text or ""):
            # a session worktree is named `<repo>-<date>_<slug>`; the repo is what it belongs to
            base = raw.split("-2026-")[0]
            if base in vocabulary:
                hits.add(base)
            elif raw in vocabulary:
                hits.add(raw)
    return next(iter(hits)) if len(hits) == 1 else None


def project_of_misfiled_name(name: str, vocabulary: "set[str]") -> "str | None":
    """The project a MIS-FILED NAME itself points at — a worktree is named `<repo>-<suffix>`."""
    parts = name.split("-")
    for cut in range(len(parts) - 1, 0, -1):          # longest prefix first: `autokemp-danaj` before `autokemp`
        candidate = "-".join(parts[:cut])
        if candidate in vocabulary:
            return candidate
    return None


def misfiled(root: Path, bad_names: "set[str]") -> list[Path]:
    """Pages whose `projects:` names something that is not a project — the repair's subject."""
    from engram import store as _store
    out = []
    for p in sorted((Path(root) / "pages").glob("*.md")):
        if set(_store.projects_of(_store.frontmatter_of(p))) & bad_names:
            out.append(p)
    return out


_PROJECTS_LINE = r"^projects: \[([^\]]*)\]$"


def _new_run_id() -> str:
    """One rewrite run's id: sortable by time, unique by a random tail. It is what `restore` takes."""
    import secrets
    return f"{time.strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}"


def _rewrite_projects(page: Path, text: str, m, new_list: "list[str]", run_id: str) -> None:
    """Set a page's `projects:` and stamp, directly under it, what it was and which run changed it."""
    from engram.paths import atomic_write
    line = f"projects: [{', '.join(new_list)}]\n{WAS_FIELD}: [{m.group(1)}]{_RUN}{run_id}"
    atomic_write(page, text[:m.start()] + line + text[m.end():])


def repair(root: Path, bad_names: "set[str]", dry_run: bool = True) -> dict:
    """Re-attribute pages the basename rule mis-filed. Returns what it did, per project."""
    import re
    vocab = known_projects(root) - bad_names - {UNASSIGNED}
    run_id = _new_run_id()
    result: dict = {"attributed": {}, "unassigned": 0, "scanned": 0,
                    "run_id": "" if dry_run else run_id}
    for page in misfiled(root, bad_names):
        text = page.read_text(encoding="utf-8", errors="replace")
        result["scanned"] += 1
        m = re.search(_PROJECTS_LINE, text, re.M)
        if not m:
            continue
        was_list = [x.strip() for x in m.group(1).split(",") if x.strip()]
        keep = [x for x in was_list if x not in bad_names]
        if keep:
            new_list = keep                       # a valid project survives; nothing to infer
        else:
            guess = infer_project(text, vocab)
            if not guess:
                for bad_name in sorted(set(was_list) & bad_names):
                    if (from_name := project_of_misfiled_name(bad_name, vocab)):
                        guess = from_name
                        break
            new_list = [guess or UNASSIGNED]
        if keep:
            result["kept"] = result.get("kept", 0) + 1
        elif new_list[0] != UNASSIGNED:
            result["attributed"][new_list[0]] = result["attributed"].get(new_list[0], 0) + 1
        else:
            result["unassigned"] += 1
        if not dry_run:
            _rewrite_projects(page, text, m, new_list, run_id)
    return result


def _valid_name(name: str) -> str:
    """A project name a `projects: [...]` list can carry, or `ValueError`. Names are never invented here —
    this only refuses what would corrupt the list it is written into.
    """
    name = (name or "").strip()
    if not name or any(c in name for c in ",[]\n\r"):
        raise ValueError(f"{name!r} is not a project name a `projects:` list can carry")
    return name


def merge(root: Path, old: str, new: str, *, session: str = "") -> str:
    """Rename project `old` to `new` on every page that carries it, as ONE undoable run. Returns its id."""
    import re
    from engram import store as _store
    old, new = _valid_name(old), _valid_name(new)
    if old == new:
        raise ValueError(f"merging {old!r} into itself is not a merge")
    run_id = _new_run_id()
    if not session:
        _record_merge(root, old, new, run_id)      # FIRST: a refusal or a held lock stops it before a page moves
    for page in misfiled(root, {old}):
        if session and _store.frontmatter_of(page).get("session") != session:
            continue                      # another session's page: an assignment moves one session's pages only
        text = page.read_text(encoding="utf-8", errors="replace")
        m = re.search(_PROJECTS_LINE, text, re.M)
        if not m:
            continue
        new_list: list[str] = []
        for x in (x.strip() for x in m.group(1).split(",")):
            x = new if x == old else x
            if x and x not in new_list:
                new_list.append(x)
        _rewrite_projects(page, text, m, new_list, run_id)
    return run_id


def _record_merge(root: Path, old: str, new: str, run_id: str) -> None:
    """The registry's half of a merge: `old` leaves `names` and stays known as a name of `new`, with the
    entry it had kept WHOLE under the run that moved it, so `restore(run_id)` puts it back. The
    directories cached under `old` are re-derived on their next sight, and reach `new` through the
    identity kept here.
    """
    with _registry_locked(root):
        reg = load_registry(root)
        merged = reg[MERGED]
        if new in merged:
            raise ValueError(f"{new!r} was itself merged into {_survivor(merged, new)!r}: merge into that name")
        if old in merged:
            if _survivor(merged, old) != new:
                raise ValueError(f"{old!r} is already merged into {_survivor(merged, old)!r}: restore that run first")
            return
        entry = reg["names"].pop(old, None)
        merged[old] = {"into": new, "run": run_id, **({"entry": entry} if isinstance(entry, dict) else {})}
        for cwd in [k for k, v in reg["by_cwd"].items() if v == old]:
            reg["by_cwd"].pop(cwd, None)
            reg["checked"].pop(cwd, None)
        _save_registry(root, reg)


def _restore_merge(root: Path, run_id: str, dry_run: bool) -> list[str]:
    """Undo the registry's half of ONE merge run: its name leaves `merged` and gets its entry back. Returns
    the names. The directories cached under the survivor are re-derived: some of them reached it through
    the name given back.
    """
    with _registry_locked(root):
        reg = load_registry(root)
        mine = sorted(old for old, record in reg[MERGED].items() if (record or {}).get("run") == run_id)
        if not mine or dry_run:
            return mine
        for old in mine:
            record = reg[MERGED].pop(old)
            if isinstance(record.get("entry"), dict) and old not in reg["names"]:
                reg["names"][old] = record["entry"]
            for cwd in [k for k, v in reg["by_cwd"].items() if v == record.get("into")]:
                reg["by_cwd"].pop(cwd, None)
                reg["checked"].pop(cwd, None)
        _save_registry(root, reg)
        return mine


def restore(root: Path, run_id: str, dry_run: bool = False) -> dict:
    """Undo ONE rewrite run — a `merge` or a `repair` — from the stamps it left. Byte-identical."""
    import re
    run_id = (run_id or "").strip()
    if not run_id:
        raise ValueError("restore needs the run id a merge or repair printed")
    stamp = re.compile(rf"^{WAS_FIELD}: \[([^\]]*)\]{re.escape(_RUN)}{re.escape(run_id)}$", re.M)
    top = re.compile(_PROJECTS_LINE + r"\n" + stamp.pattern[1:], re.M)
    out: dict = {"restored": 0, "blocked": []}
    for page in sorted((Path(root) / "pages").glob("*.md")):
        # The stamp sits right under `projects:` — in the frontmatter, read to its end, not 4096 bytes.
        if not stamp.search(_paths.read_frontmatter(page)):
            continue
        text = page.read_text(encoding="utf-8", errors="replace")
        m = top.search(text)
        if not m:
            out["blocked"].append(page.stem)
            continue
        out["restored"] += 1
        if not dry_run:
            from engram.paths import atomic_write
            _pending.write_page(page, text[:m.start()] + f"projects: [{m.group(2)}]" + text[m.end():], credentials=_pending.WRITER)
    # the name comes back with its pages, and only with ALL of them: a page a later run holds keeps the
    # survivor's name, and a name given back beside it would split the project again.
    out["names"] = [] if out["blocked"] else _restore_merge(root, run_id, dry_run)
    return out


def forget(root: Path, name: str, dry_run: bool = False) -> int:
    """Remove `name` from the registry, with every cached directory that resolved to it. Returns how many
    cached directories it held.
    """
    name = _valid_name(name)
    with _registry_locked(root):
        reg = load_registry(root)
        if name not in reg["names"]:
            raise ValueError(f"{name!r} is not a registered project (known: {sorted(reg['names'])})")
        rows = [k for k, v in reg["by_cwd"].items() if v == name]
        if dry_run:
            return len(rows)
        del reg["names"][name]
        for k in rows:
            reg["by_cwd"].pop(k, None)
            reg["checked"].pop(k, None)
        _save_registry(root, reg)
        return len(rows)
