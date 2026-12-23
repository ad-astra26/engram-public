#!/usr/bin/env python3
"""Upgrade a store the way a user does, and prove nothing they had was changed."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

WIN = os.name == "nt"
HERE = Path(__file__).resolve().parents[1]
BIN = (Path(os.environ["LOCALAPPDATA"]) / "Programs" / "engram" / "bin" / "engram.exe") if WIN \
    else Path.home() / ".local" / "bin" / "engram"


def check(name: str, ok: bool, evidence: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}\n{evidence.strip()[:3000]}\n", flush=True)
    if not ok:
        sys.exit(1)


def engram(*args) -> tuple[int, str]:
    p = subprocess.run([str(BIN), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def install(**env) -> tuple[int, str]:
    e = {**os.environ, "ENGRAM_PERSIST": "off", "ENGRAM_INSTALL_PYTHON": "no", **env}
    if WIN:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
               f"Get-Content -Raw '{HERE / 'install.ps1'}' | Invoke-Expression"]
    else:
        cmd = ["sh", str(HERE / "install.sh")]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def this_version() -> tuple[int, ...]:
    """This tree's version, from the code: `engram/__init__.py` is its one home, and `pyproject.toml`
    states none.
    """
    found = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$',
                      (HERE / "engram" / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not found:
        sys.exit('engram/__init__.py has no `__version__ = "X.Y.Z"` line: which release is the previous one is unknown')
    return tuple(int(x) for x in found.groups())


def previous_release() -> str:
    """The newest published release older than this tree's version."""
    mine = this_version()
    req = urllib.request.Request("https://api.github.com/repos/ad-astra26/engram-public/releases?per_page=50")
    if os.environ.get("GITHUB_TOKEN"):                 # shared CI addresses exhaust the anonymous rate limit
        req.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    with urllib.request.urlopen(req, timeout=30) as r:
        tags = [t["tag_name"] for t in json.loads(r.read().decode())]
    older = [t for t in tags if tuple(int(x) for x in re.findall(r"\d+", t)[:3]) < mine]
    if not older:
        sys.exit(f"no published release older than {mine} to upgrade from: {tags}")
    return max(older, key=lambda t: tuple(int(x) for x in re.findall(r"\d+", t)[:3]))


def pages_of(store: Path) -> dict[str, str]:
    return {str(p.relative_to(store)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (store / "pages").rglob("*.md")}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    prev = previous_release()
    code, out = install(ENGRAM_VERSION=prev)
    check(f"the previous release {prev} installs", code == 0 and BIN.exists(), out[-2000:])
    code, out = engram("--version")
    check(f"it is {prev}", code == 0 and prev.lstrip("v") in out, out)
    # Two DIFFERENT pages: engram refuses a near-duplicate (it asks you to extend the first one instead).
    for trap, tell, fix in (("the first upgrade trap", "an upgrade is being tested", "keep every page"),
                            ("a windows console garbles arrows", "PowerShell 5.1 prints mojibake", "ship pure ASCII")):
        code, out = engram("save", "gotcha", "--trap", trap, "--tell", tell, "--fix", fix)
        check(f"{prev} saves a page", code == 0, out)
    store = Path(engram("store-path")[1].strip().splitlines()[-1])
    before = pages_of(store)
    check("there are pages to keep", len(before) >= 2, json.dumps(sorted(before)))

    code, out = install(ENGRAM_REPO_URL=str(HERE))
    check("the upgrade to this tree installs", code == 0, out[-3000:])
    check("every page is byte-identical after the upgrade", pages_of(store) == before,
          json.dumps({"before": before, "after": pages_of(store)}, indent=1)[:3000])
    code, out = engram("verify-chain")
    check("the chain verifies", code == 0, out)
    code, out = engram("ask", "first upgrade trap")
    check("recall answers from the upgraded store", code == 0 and "the-first-upgrade-trap" in out, out)
    fmt = (store / "FORMAT").read_text(encoding="utf-8").strip() if (store / "FORMAT").exists() else "absent"
    mine = re.search(r"^STORE_FORMAT\s*=\s*(\d+)", (HERE / "engram" / "storefmt.py").read_text(encoding="utf-8"),
                     re.M).group(1)
    check("the store is at this engram's format", fmt == mine, f"FORMAT={fmt}, engine={mine}")
    code, out = engram("doctor")
    backups = [ln for ln in out.splitlines() if "format" in ln]
    pre = list((Path.home() / "engram-backups").glob("*/pre-upgrade/engram-pre-upgrade-*.tar.enc"))   # vault.backup_dir
    check("a pre-upgrade backup exists", bool(pre), "\n".join(map(str, pre)) + "\n" + "\n".join(backups))

    (store / "FORMAT").write_text(f"{int(mine) + 1}\n", encoding="utf-8")
    code, out = engram("ask", "first upgrade trap")
    check("a store from a newer format is refused, never misread", code == 3 and "newer engram" in out, out)
    (store / "FORMAT").write_text(f"{mine}\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
