"""Semantic candidates for the advisor — built to the mechanic settled in."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

EMBED_FLOOR = 0.60

#: How many semantic candidates to hand the advisor. Small on purpose: these are UNION'd with the
#: lexical candidates and then re-gated, so this is a recall widener, not a ranking.
EMBED_TOP_K = 5


def _cache_path(store) -> Path:
    return Path(store.root) / "vectors" / "rows.json"


def row_key(name: str, row: str) -> str:
    """The cache key: the row's content, hashed. A row that changes gets a new key and is re-embedded; a
    row that does not is never recomputed. Nothing has to remember to invalidate anything.
    """
    return hashlib.sha256(f"{name}\x1f{row}".encode("utf-8")).hexdigest()[:16]


def load_cache(store) -> dict[str, list[float]]:
    """`{row_key: vector}`. A missing or corrupt cache is an EMPTY one, never an error: the advisor must
    degrade to lexical rather than fail, and a rebuilt cache costs one tick.
    """
    path = _cache_path(store)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache(store, vectors: dict[str, list[float]]) -> None:
    from engram.store import atomic_write
    path = _cache_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(vectors))


def _rows(store) -> list[tuple[str, str]]:
    """The rows a query ranks over: the SEARCHED namespaces — never frames. ~~`namespace="frames"` for the
    thread ladder's semantic rung~~ — removed with the ladder.
    """
    from engram.router import _index_rows
    index_text = "\n".join(store.index_path_for(ns).read_text(encoding="utf-8")
                           for ns in store.searched_namespaces()
                           if store.index_path_for(ns).exists())
    return list(_index_rows(index_text))


def refresh(store, model, budget: int = 200) -> int:
    """Embed any index row whose vector is missing. Returns how many were computed."""
    from engram import links as _links

    rows = _rows(store)
    if not rows:
        return 0
    cached = load_cache(store)
    live = {row_key(name, row) for name, row in rows}
    fresh = {k: v for k, v in cached.items() if k in live}      # drop vectors for rows that are gone
    computed = 0
    for name, row in rows:
        key = row_key(name, row)
        if key in fresh:
            continue
        if computed >= budget:
            break
        try:
            from engram.advise.core import _lede_of_row
            lede = _lede_of_row(row) or row
            fresh[key] = [float(x) for x in _links.embed_locked(model, lede[:400])]
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("embed", "refresh", exc, advisory=True)
            continue                                            # one bad row may not stop the sweep
        computed += 1
    if computed or len(fresh) != len(cached):
        save_cache(store, fresh)
    return computed


def candidates(store, model, query: str, k: int = EMBED_TOP_K) -> list[tuple[str, float]]:
    """`[(page_name, similarity)]` for the query — the SEMANTIC half of the advisor's candidates."""
    from engram import links as _links

    cached = load_cache(store)
    if not cached:
        return []
    try:
        import numpy as np
        qv = np.asarray(_links.embed_locked(model, query), dtype="float32")
        qn = float(np.linalg.norm(qv))
        if qn == 0.0:
            return []
        scored: list[tuple[str, float]] = []
        for name, row in _rows(store):
            vec = cached.get(row_key(name, row))
            if not vec:
                continue
            v = np.asarray(vec, dtype="float32")
            vn = float(np.linalg.norm(v))
            if vn == 0.0:
                continue
            sim = float(np.dot(qv, v) / (qn * vn))
            if sim >= EMBED_FLOOR:
                scored.append((name, sim))
        scored.sort(key=lambda p: -p[1])
        return scored[:k]
    except Exception as exc:
        from engram import logs as _logs
        _logs.swallowed("embed", "candidates", exc, advisory=True)
        return []
