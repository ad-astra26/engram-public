"""The optional parts of an install: added by one engram command, and kept across an update."""
from __future__ import annotations

import importlib
import importlib.metadata
import re
import shutil
import subprocess
import sys
import tomllib

#: The name the engine is installed under: whose declared optional parts are read.
DIST = "engram-ai-memory"

#: The optional parts a USER may add: name → (the module whose presence says it is installed, what it gives).
#: The package also declares `dev`, `docs` and `web`: those build and serve engram, and are no part of an install.
OFFERED = {
    "embeddings": ("llama_cpp", "matching by meaning in background work (threads, repairing a missed question): a small text encoder that runs on this machine"),
    "anchor": ("opentimestamps", "a Bitcoin timestamp on the daily seal"),
    "sync": ("nacl", "encrypted sync between your machines (the installer brings it)"),
    "secrets": ("cryptography", "saved secrets, encrypted on disk (the installer brings it)"),
}

#: The key in the machine's settings file (`~/.engram/config.toml`) that holds what this machine chose.
KEY = "extras"

BUILT_HERE = {"embeddings": "llama-cpp-python"}
_COMPILERS = ("cc", "gcc", "clang", "cl")
NEEDS_A_COMPILER = ("a C/C++ compiler: gcc or clang on Linux (Debian/Ubuntu: sudo apt install build-essential), "
                    "Xcode's command line tools on macOS (xcode-select --install), Visual Studio's C++ build tools "
                    "or MinGW on Windows")


def hint(extra: str) -> str:
    """The command that adds `extra`, for a message to print. A name engram does not offer is a bug at the
    caller.
    """
    if extra not in OFFERED:
        raise KeyError(f"{extra!r} is not an optional part engram offers ({', '.join(OFFERED)})")
    return f"engram extras add {extra}"


def installed(extra: str) -> bool:
    from engram.preflight import have_module
    return have_module(OFFERED[extra][0])


def declared(extra: str) -> list[str]:
    """The requirements the INSTALLED engine declares for `extra`, each as pip takes it."""
    out = []
    for req in importlib.metadata.requires(DIST) or []:
        spec, _, marker = req.partition(";")
        names = re.findall(r"""extra\s*==\s*['"]([^'"]+)['"]""", marker)
        if extra not in names:
            continue
        if " or " in marker or "(" in marker:
            raise ValueError(f"cannot read the condition of {req!r}")
        rest = [part.strip() for part in marker.split(" and ") if "extra" not in part]
        out.append(f"{spec.strip()}; {' and '.join(rest)}" if rest else spec.strip())
    return out


def remembered() -> list[str]:
    """The optional parts this machine chose, in `OFFERED`'s order. A settings file that cannot be read
    chose none.
    """
    from engram import config, logs
    path = config.machine_config_path()
    try:
        got = tomllib.loads(path.read_text(encoding="utf-8")).get(KEY)
    except FileNotFoundError:                               # silent-ok: no settings file yet, so nothing was chosen
        return []
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        logs.swallowed("extras", f"reading {path}", exc)
        return []
    return [name for name in OFFERED if isinstance(got, list) and name in got]


def _run(argv: list[str]) -> int:
    """Start the child that installs, its lines going straight to the person's terminal. The one place it
    happens.
    """
    return subprocess.run(argv).returncode


def _install(names: list[str]) -> int:
    """Install what the engine declares for `names` into the Python this engine runs on. 0, or what stopped
    it.
    """
    from engram.preflight import have_module
    try:
        wanted = [req for name in names for req in declared(name)]
    except importlib.metadata.PackageNotFoundError:
        print(f"engram extras: this engram runs from a source folder and is not installed as `{DIST}`, so it cannot "
              f"read what its optional parts need. Nothing was installed.")
        return 1
    except ValueError as exc:
        print(f"engram extras: {exc}. Nothing was installed.")
        return 1
    if not wanted:
        print(f"engram extras: this engram declares no packages for {', '.join(names)}. Nothing was installed.")
        return 1
    if not have_module("pip"):
        print(f"engram extras: the Python engram runs on ({sys.executable}) has no pip. Add these packages to it with "
              f"the tool that installed engram: {' '.join(wanted)}")
        return 1
    for name in names:
        if name in BUILT_HERE and not installed(name):
            found = next((shutil.which(c) for c in _COMPILERS if shutil.which(c)), None)
            print(f"engram extras: `{name}` needs {BUILT_HERE[name]}, which is published as source and is built on "
                  f"this machine. That takes several minutes (about eight on two processor cores) and needs {NEEDS_A_COMPILER}.")
            print(f"  compiler found: {found}" if found else
                  "  NO compiler was found on your PATH: the build will most likely fail. Install one, then run this again.")
    return _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *wanted])


def add(names: list[str]) -> int:
    """`engram extras add <name>…`: install, and remember the choice only when the install succeeded."""
    from engram import config
    unknown = [n for n in names if n not in OFFERED]
    if unknown or not names:
        print(f"engram extras: {', '.join(unknown) or 'no name given'}: not an optional part of engram. These are:")
        for line in status():
            print(line)
        return 2
    names = [n for n in OFFERED if n in names]
    code = _install(names)
    if code != 0:
        print(f"engram extras: {', '.join(names)} not installed (the lines above say why). Nothing was changed in "
              f"your settings; run `engram extras add {' '.join(names)}` again when it is fixed.")
        return 1
    importlib.invalidate_caches()
    config.set_machine_value(KEY, [n for n in OFFERED if n in set(remembered()) | set(names)])
    print(f"engram extras: added {', '.join(names)}. This machine remembers it ({config.machine_config_path()}), so "
          f"`engram update` adds it to the new version too.")
    return 0


def restore() -> int:
    """`engram extras restore`: what the installer asks the NEW engine, before it swaps. Silent when
    nothing was chosen.
    """
    names = remembered()
    if not names:
        return 0
    print(f"engram extras: adding the optional parts this machine chose: {', '.join(names)}")
    code = _install(names)
    if code != 0:
        print(f"engram extras: {', '.join(names)} could not be added to this version (the lines above say why). "
              f"Your choice is kept: `engram extras add {' '.join(names)}` tries again.")
        return 1
    return 0


def status() -> list[str]:
    """One line for each optional part: is it installed here, what it gives, and the command that adds it."""
    chosen = remembered()
    out = []
    for name, (_module, gives) in OFFERED.items():
        state = "installed" if installed(name) else "not installed"
        kept = ", kept across updates" if name in chosen else ""
        out.append(f"  {name:11} {state}{kept} · {gives}" + ("" if installed(name) else f" · `{hint(name)}`"))
    return out
