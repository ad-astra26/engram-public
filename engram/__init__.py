"""engram — the product package. Faculties live here; the wiring gate enumerates them."""
import os as _os

#: THE version, and its one home. `pyproject.toml` derives the package's from this line, and
#: `engram --version`, the tool server and `doctor` read it — so an engine reports the version of the code it RUNS,
#: however that code reached the box. A release bumps this line and nothing else.
__version__ = "0.3.10"

__path__[:] = [_os.path.realpath(_p) for _p in __path__]
_release = _os.path.dirname(__path__[0])
if _os.path.basename(_os.path.dirname(_release)) == "releases":
    _lease = _os.path.join(_release, ".leases", str(_os.getpid()))

    def _drop_lease(path=_lease):
        try:
            _os.remove(path)
        except OSError:              # silent-ok: already gone, or swept by `release.prune`; nothing is lost either way
            pass

    try:
        _os.makedirs(_os.path.dirname(_lease), exist_ok=True)
        open(_lease, "a").close()
        import atexit as _atexit
        _atexit.register(_drop_lease)
    except OSError:                  # silent-ok: a lease that cannot be written costs only pruning safety, never the import
        pass
