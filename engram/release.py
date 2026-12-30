"""The box runs a RELEASE, never the working tree."""
from __future__ import annotations

from engram import partials as _partials, paths
from engram import portable as _portable_rename

import io
import os
import subprocess
import tarfile
from pathlib import Path

#: How many releases are kept; a release a live process still runs (its lease) is never pruned, whatever its age.
KEEP = 10
LEASES = ".leases"
#: beside each release: the repo and commit it was made from.
SOURCE = ".source"


class NotOnMain(ValueError):
    """The commit is not on `main`'s history — only `main` is released."""


class MigrationRefused(RuntimeError):
    """The new release's own `engram migrate` refused the store — `current` was NOT moved."""


def migrate_with(release_dir: Path, store) -> None:
    """Run `release_dir`'s OWN `engram migrate` on `store`, in a child, before that release becomes
    current.
    """
    import subprocess
    import sys
    store = Path(store)
    if not store.is_dir():
        return
    env = {**os.environ, "PYTHONPATH": str(release_dir)}
    done = subprocess.run([sys.executable, "-m", "engram.cli", "--store", str(store), "migrate"],
                          cwd=os.path.abspath(os.sep), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if done.returncode != 0:
        said = (done.stdout + done.stderr).strip().splitlines()[-5:]
        raise MigrationRefused(f"the release's `engram migrate` exited {done.returncode} on {store}: "
                               + " / ".join(said))


def releases_dir(home: Path | None = None) -> Path:
    from engram import paths
    return Path(home if home is not None else paths.private_home_path()) / "releases"


def current(home: Path | None = None) -> Path | None:
    """The `current` link, or `None` when nothing has been released yet."""
    link = releases_dir(home) / "current"
    return link if link.is_symlink() and link.exists() else None


def stale(home: Path | None = None) -> bool:
    """Is THIS process running a release other than the box's `current`? A long-lived process asks this to
    follow the release. `False` off a release (a working tree, a test) and when nothing is released.
    """
    import engram
    mine = Path(getattr(engram, "_release", ""))
    if mine.parent.name != "releases":
        return False
    cur = current(home)
    return cur is not None and os.path.realpath(cur) != os.path.realpath(mine)


def child_root() -> str:
    """WHERE a child this process spawns should import engram from."""
    import engram
    mine = Path(getattr(engram, "_release", ""))
    if mine.parent.name == "releases":
        link = mine.parent / "current"
        if link.exists():
            return str(link)
    return str(Path(engram.__file__).resolve().parent.parent)


def running() -> str:
    """The release THIS process imported — its directory name — or `""` off a release."""
    import engram
    mine = Path(getattr(engram, "_release", ""))
    return mine.name if mine.parent.name == "releases" else ""


def point_current(home: Path | None, name: str) -> Path:
    """Swap `current` to the release `name` — a new link renamed over the old one, so the swap is atomic."""
    d = releases_dir(home)
    tmp = paths.partial_path(d / "current")      # the one grammar, so a killed swap's link is swept
    os.symlink(name, tmp)                        # relative: the releases directory can move as a whole
    _portable_rename.replace(tmp, d / "current")   # staged-rename: a SYMLINK swap, not file content
    return d / "current"


def _git(repo: Path, *args: str, binary: bool = False):
    out = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return out.stdout if binary else out.stdout.decode().strip()


def _published_by(repo: Path, sha: str) -> list[str]:
    """The paths the hourly site check reads (`site_check.READS`), those this commit has. The daemon runs
    the release, so the check finds the commit's pages beside its own code or nowhere. A commit that has
    none of them carries the package alone; a clone of the public repository has the four install
    scripts, so its release carries those, and nothing reads them there.
    """
    from engram import site_check
    return _git(repo, "ls-tree", "--name-only", sha, "--", *site_check.READS).splitlines()


def make(repo: Path, commit: str = "main", home: Path | None = None, store=None) -> Path:
    """Materialise `commit` (on `main`'s history) as a release and point `current` at it. Returns the
    release dir.
    """
    sha = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, "main"], cwd=repo).returncode != 0:
        raise NotOnMain(f"{commit} ({sha[:8]}) is not on main's history — only main is released")
    d = releases_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / sha
    if not dest.is_dir():
        tmp = paths.partial_path(dest)           # a killed extraction is a staging DIRECTORY the sweep removes
        carried = ["engram"]
        carried += _published_by(repo, sha)
        archive = _git(repo, "archive", "--format=tar", sha, *carried, binary=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp, filter="data")
        _portable_rename.replace(tmp, dest)     # staged-rename: a whole DIRECTORY, extracted then published
    source = dest / SOURCE                       # where it came from, so `doctor` can compare it with main
    if not source.exists():
        import json
        source.write_text(json.dumps({"repo": str(Path(repo).resolve()), "commit": sha}), encoding="utf-8")
    if store is not None:
        migrate_with(dest, store)                # before the swap: a refused migration leaves `current` as it was
    point_current(home, sha)
    prune(home)
    return dest


def leased(release_dir: Path) -> bool:
    """Does a live process still run this release? Dead leases are removed on the way."""
    from engram import procs
    held = False
    for lease in (release_dir / LEASES).glob("*") if (release_dir / LEASES).is_dir() else ():
        try:
            pid = int(lease.name)
        except ValueError:
            continue
        if procs.pid_exists(pid):
            held = True
        else:
            lease.unlink(missing_ok=True)
    return held


def prune(home: Path | None = None, keep: int = KEEP) -> list[Path]:
    """Remove the oldest releases beyond `keep` — never `current`'s target, never one a live process holds."""
    import shutil
    d = releases_dir(home)
    link = d / "current"
    target = (d / os.readlink(link)).resolve() if link.is_symlink() else None
    dirs = sorted((p for p in d.iterdir() if p.is_dir() and not p.is_symlink() and not _partials.is_staging(p.name)),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for rel in dirs:                             # dead leases go from EVERY release, the current one included
        leased(rel)
    removed = []
    for old in dirs[keep:]:
        if old.resolve() == target or leased(old):
            continue
        shutil.rmtree(old, ignore_errors=True)
        removed.append(old)
    return removed


#: the `engram` command every hook and the MCP server run. Generated, never hand-edited: the paths
#: are this box's, baked in by `install_shim`, so the shim needs no engram code to find engram code.
SHIM = '''#!{python}
# engram runtime shim — written by `engram release --install`. Re-run that; never edit this file.
import os, sys, time
_CUR = {current!r}
_LOG = {log!r}
if os.path.isdir(os.path.join(_CUR, "engram")):
    sys.path.insert(0, _CUR)                     # the release, ahead of any editable install of the working tree
    os.environ["PYTHONPATH"] = _CUR + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")
try:
    from engram.fastpath import main
except Exception as exc:                         # a failure to LOAD is a line, never only a traceback
    try:
        with open(_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{{time.strftime('%Y-%m-%dT%H:%M:%S%z')}} engram-shim: import failed "
                     f"({{type(exc).__name__}}: {{exc}}) argv={{sys.argv[1:3]}} release={{os.path.realpath(_CUR)}}\\n")
    except OSError:
        pass
    print(f"engram: could not load ({{type(exc).__name__}}: {{exc}}) — see {{_LOG}}", file=sys.stderr)
    sys.exit(1)
sys.exit(main())
'''


def install_shim(path: Path, python: str, home: Path | None = None) -> Path:
    """Write the `engram` command at `path` — a temp file renamed over it, so a hook never runs half a
    shim.
    """
    from engram import paths
    home_dir = Path(home if home is not None else paths.private_home_path())
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = paths.partial_path(path)               # the one grammar
    tmp.write_text(SHIM.format(python=python, current=str(releases_dir(home_dir) / "current"),
                               log=str(home_dir / "hooks.log")), encoding="utf-8")
    tmp.chmod(0o755)
    _portable_rename.replace(tmp, path)   # staged-rename: the exec bit is set BEFORE the swap; also replaces a symlink IN PLACE
    return path


#: the repo's `post-commit` hook: when `main` moves, the box gets a release of it. It never blocks a commit;
#: a failure is a line in `hooks.log` and one line on stderr.
POST_COMMIT_MARK = "# engram release hook"
POST_COMMIT = '''#!/bin/sh
{mark} — written by `engram release --install`; re-run that, never edit this file.
# a COST guard only: `engram release` releases `main`, so a side-branch commit could not change what the box runs
[ "$(git symbolic-ref --short -q HEAD)" = "main" ] || exit 0
# the log's directory first: a redirect into a missing directory makes `sh` skip the command entirely (traced)
mkdir -p "$(dirname "{log}")"
# `-I`: never import from the current directory — inside the repo, `./engram` would shadow the installed package.
"{python}" -I -m engram.cli release --repo "$(git rev-parse --show-toplevel)" >/dev/null 2>>"{log}" \\
  || echo "engram: the release after this commit FAILED — see {log}" >&2
exit 0
'''


def install_post_commit(repo: Path, python: str, home: Path | None = None) -> Path:
    """Write the repo's `post-commit` hook (atomically). Refuses to replace a hook that is not this one."""
    from engram import paths
    home_dir = Path(home if home is not None else paths.private_home_path())
    hooks = Path(_git(Path(repo), "rev-parse", "--absolute-git-dir")) / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / "post-commit"
    if path.exists() and POST_COMMIT_MARK not in path.read_text(encoding="utf-8", errors="replace"):
        raise FileExistsError(f"{path} exists and is not engram's — merge it by hand rather than lose it")
    tmp = paths.partial_path(path)               # the one grammar
    tmp.write_text(POST_COMMIT.format(mark=POST_COMMIT_MARK, python=python, log=str(home_dir / "hooks.log")),
                   encoding="utf-8")
    tmp.chmod(0o755)
    _portable_rename.replace(tmp, path)          # staged-rename: the exec bit is set BEFORE the swap
    return path


def spawn_engram(root, *args: str, log: Path | None = None):
    """Start `engram --store <root> <args…>` DETACHED, running exactly THIS process's code. Returns the
    `Popen`.
    """
    import subprocess
    import sys
    import engram
    from engram import paths
    mine = Path(getattr(engram, "_release", ""))
    on_release = mine.parent.name == "releases"
    path = str(mine.parent / "current") if on_release else os.path.dirname(os.path.realpath(engram.__path__[0]))
    env = {**os.environ, "PYTHONPATH": path}
    out = paths.open_private_append(log) if log is not None else subprocess.DEVNULL
    try:
        from engram import portable
        return portable.popen_detached([sys.executable, "-m", "engram.cli", "--store", str(Path(root).resolve()),
                                        *args], cwd=os.path.abspath(os.sep), env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=out)
    finally:
        if log is not None:
            out.close()                    # the child holds its own copy of the descriptor

