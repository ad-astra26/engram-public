"""The PUBLIC site against the commit, byte for byte — closes."""
from __future__ import annotations

import hashlib
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from fnmatch import fnmatch
from pathlib import Path

#: The installers `deploy_site.sh` publishes at the docroot's top level, from the repo root (the product prints these URLs).
INSTALLERS = ("install.sh", "install.ps1", "uninstall.sh", "uninstall.ps1")
#: How long one fetch may take.
FETCH_TIMEOUT_S = 15.0


def not_published_patterns(repo: Path) -> "list[str]":
    """The declaration, parsed — the ONE reader of it in Python. FAIL CLOSED: an empty one would publish
    everything.
    """
    decl = Path(repo) / "deploy" / "site_not_published.txt"
    pats = [ln.strip() for ln in decl.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]
    if not pats:
        raise ValueError(f"{decl} declares nothing — the deploy would ship authoring tooling")
    return pats


def published_files(repo: Path) -> "list[str]":
    """Every file the deploy publishes, as a docroot-relative path, sorted."""
    site = Path(repo) / "site"
    pats = not_published_patterns(repo)
    out = [p.relative_to(site).as_posix() for p in sorted(site.rglob("*"))
           if p.is_file() and not any(fnmatch(part, pat) for part in p.relative_to(site).parts for pat in pats)]
    return sorted(out + [f for f in INSTALLERS if (Path(repo) / f).is_file()])


def source_of(repo: Path, rel: str) -> Path:
    """Where in the tree a published path comes from."""
    return Path(repo) / rel if rel in INSTALLERS else Path(repo) / "site" / rel


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fetch(origin: str, rel: str) -> "bytes | None":
    url = origin.rstrip("/") + "/" + urllib.parse.quote(rel)
    req = urllib.request.Request(url, headers={"User-Agent": "engram-site-check"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None                                  # missing — reported as such, never as different bytes
        raise


def check(repo: Path, origin: str, expect_host: str = "") -> dict:
    """`{ok, files, same, differs, missing, unreachable, dns}` — the public `origin` against the tree at
    `repo`.
    """
    host = urllib.parse.urlsplit(origin).hostname or ""
    try:
        addrs = sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except OSError as exc:
        addrs = []
        unresolved = f"{host} does not resolve ({exc})"
    else:
        unresolved = ""
    rep: dict = {"origin": origin, "files": 0, "same": [], "differs": [], "missing": [], "unreachable": [], "dns": ""}
    if unresolved:
        rep["dns"] = unresolved
    elif expect_host and expect_host not in addrs:
        rep["dns"] = f"{host} resolves to {', '.join(addrs)}; the deploy went to {expect_host}"
    for rel in published_files(repo):
        rep["files"] += 1
        try:
            got = _fetch(origin, rel)
        except (OSError, urllib.error.URLError) as exc:
            rep["unreachable"].append(f"{rel} ({type(exc).__name__})")
            continue
        if got is None:
            rep["missing"].append(rel)
        elif _sha(got) == _sha(source_of(repo, rel).read_bytes()):
            rep["same"].append(rel)
        else:
            rep["differs"].append(rel)
    rep["ok"] = bool(rep["files"]) and not (rep["differs"] or rep["missing"] or rep["unreachable"] or rep["dns"])
    return rep


def summary(rep: dict) -> str:
    """One line a person can act on — the fault's words."""
    if rep.get("ok"):
        return f"{rep['origin']} serves the commit: {len(rep['same'])}/{rep['files']} files identical"
    bits = []
    if rep.get("dns"):
        bits.append(rep["dns"])
    for key, word in (("differs", "differ"), ("missing", "missing"), ("unreachable", "unreachable")):
        if rep.get(key):
            bits.append(f"{len(rep[key])} {word} (e.g. {rep[key][0]})")
    return f"{rep['origin']} does not serve the commit: " + "; ".join(bits)


def _path(root: Path) -> Path:
    from engram import health
    return health._path(root).with_suffix(".site.json")


def run_scheduled(root: Path, origin: "str | None" = None, host: "str | None" = None, repo: "Path | None" = None):
    """The slow tick's check — ONLY on a box that declares `site_origin` (the box that deploys the site).
    Saves the result where `health.verdict` reads it; returns the report, or `None` when no site is
    declared (nothing is checked, and any earlier result is removed so no stale fault survives the
    setting).
    """
    from engram import config as _config
    cfg = _config.load(root)
    origin = getattr(cfg, "site_origin", "") if origin is None else origin
    host = getattr(cfg, "site_host", "") if host is None else host
    p = _path(root)
    if not origin:
        p.unlink(missing_ok=True)
        return None
    repo = Path(repo) if repo else Path(__file__).resolve().parents[1]
    try:
        rep = check(repo, origin, expect_host=host or "")
    except Exception as exc:                            # noqa: BLE001 — a check may never kill the tick; it is SAID
        from engram import logs as _logs
        _logs.swallowed("site_check", f"checking {origin} against the commit", exc, advisory=False)
        rep = {"origin": origin, "ok": False, "files": 0, "dns": f"the check could not run ({type(exc).__name__}: {exc})",
               "same": [], "differs": [], "missing": [], "unreachable": []}
    from engram import paths
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.atomic_write(p, json.dumps({"at": time.time(), "ok": rep["ok"], "summary": summary(rep)}), private=True)
    return rep


def fault(root: Path):
    """The `site-deployed` fault for `health.verdict`, or `None` — from the last scheduled result."""
    from engram.quality import Fault
    try:
        doc = json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None                                      # silent-ok: no declared site, or never checked yet
    return None if doc.get("ok") else Fault("site-deployed", 1, str(doc.get("summary") or "the public site differs"),
                                            brief="the public site does not serve the repository's commit",
                                            todo="Files that differ or are missing: deploy the site again with "
                                                 "`deploy/deploy_site.sh` from the repository, which ends with this same "
                                                 "check. An address that differs is a DNS record, not a deploy. The upkeep "
                                                 "cycle checks again each hour.")
