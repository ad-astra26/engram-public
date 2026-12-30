"""The unsearched pages' term table, on disk — term → how many pages contain it."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

CACHE_KB = 128 * 1024

#: Terms per lookup statement. SQLite builds before 3.32 accept at most 999 bound values in one statement.
_FETCH = 900

_PREFIX, _SUFFIX = ".unsearched-terms.", ".sqlite"


class OwnCounts(dict):
    """The counts of the terms ONE page asked for — every one of them, 0 for a term in no page."""

    def get(self, term, default=0):
        try:
            return self[term]
        except KeyError:
            raise LookupError(f"the count of {str(term)[:40]!r} was not fetched for this page") from None


class TermTable:
    """`add(terms)` counts one page; `of(terms)` answers for one page's terms; `sorted_items()` streams the
    whole table in term order; `close()` ends it. One writer, one thread, one build.
    """

    def __init__(self, directory: Path):
        directory = Path(directory)
        _sweep(directory)
        self.path = directory / f"{_PREFIX}{os.getpid()}{_SUFFIX}"
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600))     # private before it holds a term
        self._db = sqlite3.connect(str(self.path), isolation_level=None)
        # A throwaway file: no journal and no sync to pay for. If the process dies, the table dies with it.
        self._db.execute("PRAGMA journal_mode=OFF")
        self._db.execute("PRAGMA synchronous=OFF")
        self._db.execute(f"PRAGMA cache_size=-{CACHE_KB}")
        self._db.execute("CREATE TABLE df(term TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID")
        self._db.execute("BEGIN")
        try:
            os.unlink(self.path)
            self._named = False
        except FileNotFoundError:
            self._named = False              # silent-ok: another table's sweep removed it first — it is gone either way
        except OSError:
            self._named = True               # silent-ok: an open file cannot be removed here (Windows); `close` does it

    def add(self, terms) -> None:
        """One page contains each of `terms`."""
        self._db.executemany("INSERT INTO df(term, n) VALUES(?, 1) ON CONFLICT(term) DO UPDATE SET n = n + 1",
                             ((t,) for t in terms))

    def of(self, terms) -> OwnCounts:
        """How many pages contain each of `terms` — every asked term is in the answer."""
        out = OwnCounts(dict.fromkeys(terms, 0))
        asked = list(out)
        for i in range(0, len(asked), _FETCH):
            part = asked[i:i + _FETCH]
            out.update(self._db.execute(f"SELECT term, n FROM df WHERE term IN ({','.join('?' * len(part))})", part))
        return out

    def __len__(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM df").fetchone()[0]

    def sorted_items(self):
        """Every `(term, count)`, in the order `sorted()` gives the terms (code points: the table's own key
        order).
        """
        yield from self._db.execute("SELECT term, n FROM df ORDER BY term")

    def close(self) -> None:
        """End the table. Safe to call twice."""
        if self._db is None:
            return
        self._db.close()
        self._db = None
        if self._named:
            _remove(self.path)


def _remove(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass                                 # silent-ok: already gone is the state asked for
    except OSError as exc:
        from engram import logs as _logs
        _logs.swallowed("termtable", f"removing the term table {path.name}", exc, advisory=True)


def _sweep(directory: Path) -> None:
    """Remove a table a killed process could not remove itself (only possible where an open file cannot be
    removed). One still in use is exactly such a file: the system refuses, and it is left alone.
    """
    try:
        left = [p for p in directory.iterdir() if p.name.startswith(_PREFIX) and p.name.endswith(_SUFFIX)]
    except OSError:
        return                               # silent-ok: an unreadable directory has nothing this can sweep
    for p in left:
        try:
            os.unlink(p)
        except OSError:                      # silent-ok: in use by a live build, or already gone
            continue
