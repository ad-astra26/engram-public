"""The PUBLIC site against the commit, byte for byte."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from fnmatch import fnmatch
from pathlib import Path

#: The installers the site publishes at its top level, from the repo root (the product prints these URLs).
INSTALLERS = ("install.sh", "install.ps1", "uninstall.sh", "uninstall.ps1")
#: every path of a commit this check reads. The daemon runs a release copy, never the repository, so a release
#: carries these beside the package (`release.make`). Every path this check reads is named here.
READS = ("site", "deploy/site_content_policy.txt", "deploy/site_not_published.txt", *INSTALLERS)
#: How long one fetch may take.
FETCH_TIMEOUT_S = 15.0
#: `ssh -G` only prints ssh's configuration for a host; it connects to nothing.
SSH_TIMEOUT_S = 10.0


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


def policy_of(header: str) -> "dict[str, tuple[str, ...]]":
    """A content policy as `{directive: its sources, sorted}` — order is not meaning, so two spellings of
    one policy are equal.
    """
    out: "dict[str, tuple[str, ...]]" = {}
    for part in header.split(";"):
        words = part.split()
        if words:
            out[words[0].lower()] = tuple(sorted(words[1:]))
    return out


def declared_policy(repo: Path) -> "dict[str, tuple[str, ...]]":
    """The content policy the site's pages are served with — `deploy/site_content_policy.txt`, the ONE
    declaration. FAIL CLOSED: a declaration that says nothing would make every served policy the
    declared one.
    """
    decl = Path(repo) / "deploy" / "site_content_policy.txt"
    lines = [ln.strip() for ln in decl.read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    policy = policy_of(";".join(lines))
    if not policy:
        raise ValueError(f"{decl} declares no content policy")
    return policy


def _policy_differences(declared: dict, sent: "list[str]") -> "list[str]":
    """How the `Content-Security-Policy` header(s) one page came with differ from the declaration — `[]`
    when equal.
    """
    if not sent:
        return ["no content policy is sent"]
    if len(sent) > 1:
        return [f"{len(sent)} content policies are sent (one is declared)"]
    served, out = policy_of(sent[0]), []
    for name, want in declared.items():
        got = served.get(name)
        if got is None:
            out.append(f"{name} is not sent (declared: {' '.join(want)})")
        elif got != want:
            out.append(f"{name} is {' '.join(got)} (declared: {' '.join(want)})")
    return out + [f"{name} is sent and not declared" for name in served if name not in declared]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fetch(origin: str, rel: str) -> "tuple[bytes, list[str]] | None":
    """`(the bytes, every content policy the response came with)`, or `None` for a 404."""
    url = origin.rstrip("/") + "/" + urllib.parse.quote(rel)
    req = urllib.request.Request(url, headers={"User-Agent": "engram-site-check"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            return r.read(), list(r.headers.get_all("Content-Security-Policy") or [])
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None                                  # missing — reported as such, never as different bytes
        raise


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def addresses_of(host: str) -> "list[str]":
    """Every address `host` names — the ONE resolver for a deploy target, which may be written three ways:
    an address (itself), an ssh alias (what ssh's own configuration says it reaches: `ssh -G`), or a
    name (what the name service says). An ssh alias is known to ssh alone, so ssh is asked first; it
    answers a name it has no entry for with that name. `[]` when the host names nothing.
    """
    if _is_address(host):
        return [host]
    name = host
    ssh = shutil.which("ssh")
    if ssh:
        try:
            said = subprocess.run([ssh, "-G", host], capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=SSH_TIMEOUT_S, stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError):
            said = ""                                   # silent-ok: ssh cannot be asked — the host is resolved as a name
        for line in said.splitlines():
            if line.startswith("hostname "):
                name = line.split(None, 1)[1].strip() or host
                break
    if _is_address(name):
        return [name]
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(name, None)})
    except OSError:
        return []                                       # silent-ok: it names no address — `check` says so by name


def check(repo: Path, origin: str, expect_host: str = "") -> dict:
    """`{ok, files, same, differs, missing, unreachable, policy, dns}` — the public `origin` against the
    tree at `repo`.
    """
    host = urllib.parse.urlsplit(origin).hostname or ""
    try:
        addrs = sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except OSError as exc:
        addrs = []
        unresolved = f"{host} does not resolve ({exc})"
    else:
        unresolved = ""
    rep: dict = {"origin": origin, "files": 0, "same": [], "differs": [], "missing": [], "unreachable": [], "policy": [],
                 "dns": ""}
    declared, off = declared_policy(repo), {}
    if unresolved:
        rep["dns"] = unresolved
    elif expect_host:
        went = addresses_of(expect_host)
        if not went:
            rep["dns"] = f"the deploy target {expect_host} names no address, so where the public is sent cannot be checked"
        elif not set(went) & set(addrs):
            where = expect_host if went == [expect_host] else f"{expect_host} ({', '.join(went)})"
            rep["dns"] = f"{host} resolves to {', '.join(addrs)}; the deploy went to {where}"
    for rel in published_files(repo):
        rep["files"] += 1
        try:
            got = _fetch(origin, rel)
        except (OSError, urllib.error.URLError) as exc:
            rep["unreachable"].append(f"{rel} ({type(exc).__name__})")
            continue
        if got is None:
            rep["missing"].append(rel)
            continue
        body, sent = got
        if _sha(body) == _sha(source_of(repo, rel).read_bytes()):
            rep["same"].append(rel)
        else:
            rep["differs"].append(rel)
        if rel.endswith(".html"):                        # the policy governs pages; a script or an installer has none
            for said in _policy_differences(declared, sent):
                off.setdefault(said, []).append(rel)
    rep["policy"] = [f"{said} — {len(pages)} page(s), e.g. {pages[0]}" for said, pages in off.items()]
    rep["ok"] = bool(rep["files"]) and not (rep["differs"] or rep["missing"] or rep["unreachable"] or rep["dns"]
                                            or rep["policy"])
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
    if rep.get("policy"):
        bits.append(f"the content policy is not the declared one (deploy/site_content_policy.txt): {rep['policy'][0]}"
                    + (f", and {len(rep['policy']) - 1} more" if len(rep["policy"]) > 1 else ""))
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
                                                 "cycle checks again each hour. A content policy that differs is the "
                                                 "web server's own header, not a deploy: the server's keeper sends what "
                                                 "`deploy/site_content_policy.txt` declares.")
