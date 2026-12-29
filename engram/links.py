"""The link-suggester — latent-link discovery."""
from __future__ import annotations

import os
import threading
import re

from engram.store import Store

_TOKEN = re.compile(r"[a-z0-9]{4,}")
_MODEL = None
_MODEL_TRIED = False
_BGE_REPO = "CompendiumLabs/bge-small-en-v1.5-gguf"
_BGE_FILE = "bge-small-en-v1.5-f16.gguf"

EMBED_THREADS = 2


def _threads() -> int:
    """The encoder's thread count: `EMBED_THREADS`, and never more than the cores this process may run on
    (a container or a confined service may have fewer than the machine: more threads than cores is
    slower than fewer).
    """
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    return max(1, min(EMBED_THREADS, cores))


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_MODEL_LOCK = threading.Lock()


def embed_locked(model, text: str):
    """The ONLY sanctioned way to call `model.embed`. Every caller in the process goes through here."""
    with _MODEL_LOCK:
        return model.embed(text)


def _embed_model():
    """Lazy-load bge-small (GGUF); None if the `embeddings` extra isn't installed. Path is resolved from
    `$ENGRAM_BGE_GGUF` or the HF cache — never a box-specific hardcode.
    """
    global _MODEL, _MODEL_TRIED
    if not _MODEL_TRIED:
        _MODEL_TRIED = True
        try:
            from llama_cpp import Llama
            path = os.environ.get("ENGRAM_BGE_GGUF")
            if not path:
                from huggingface_hub import hf_hub_download
                path = hf_hub_download(_BGE_REPO, _BGE_FILE)
            _MODEL = Llama(model_path=path, embedding=True, verbose=False, use_mlock=True,
                           n_threads=_threads(), n_threads_batch=_threads(),          # for a token AND for a batch
                           )
        except Exception as exc:
            from engram import logs as _logs
            _logs.swallowed("links", "loading the embedding model", exc)
            _MODEL = None
    return _MODEL


def _cosine(a, b) -> float:
    import numpy as np
    denom = float(np.linalg.norm(a) * np.linalg.norm(b)) or 1.0
    return float(np.dot(a, b) / denom)


MAX_SUGGESTIONS = 50


def suggest_links(store: Store, threshold: float | None = None, backend: str = "auto"
                  ) -> list[tuple[str, str, float]]:
    """(page_a, page_b, score) for similar UNLINKED pairs, best first."""
    searched = set(store.searched_namespaces())
    pages = [p for p in store.pages() if p.namespace in searched]
    linked: set[frozenset[str]] = set()
    for p in pages:
        for target in p.links:
            linked.add(frozenset((p.name, target)))

    model = _embed_model() if backend in ("auto", "embed") else None
    if model is not None:
        import numpy as np
        vecs = [np.asarray(embed_locked(model, p.body[:2000])) for p in pages]
        sim = lambda i, j: _cosine(vecs[i], vecs[j])  # noqa: E731
        thr = threshold if threshold is not None else 0.80
    else:
        toks = [_tokens(p.body) for p in pages]
        sim = lambda i, j: _jaccard(toks[i], toks[j])  # noqa: E731
        thr = threshold if threshold is not None else 0.12

    out: list[tuple[str, str, float]] = []
    for i, a in enumerate(pages):
        for j in range(i + 1, len(pages)):
            b = pages[j]
            if frozenset((a.name, b.name)) in linked:
                continue
            score = sim(i, j)
            if score >= thr:
                out.append((a.name, b.name, round(score, 3)))
    out.sort(key=lambda x: -x[2])
    return out[:MAX_SUGGESTIONS]


def related(store: Store, name: str, limit: int = 3, backend: str = "lexical",
            floor: float = 0.04) -> list[tuple[str, float]]:
    """`(name, score)` for the pages most related to `name` — its neighbours."""
    pages = {p.name: p for p in store.pages()}
    page = pages.get(name)
    if page is None:
        return []
    out: list[tuple[str, float]] = [(l, 1.0) for l in page.links if l in pages]
    seen = {n for n, _ in out} | {name}

    searched = set(store.searched_namespaces())
    others = [p for p in pages.values() if p.name not in seen and p.namespace in searched]
    model = _embed_model() if backend in ("auto", "embed") else None
    if model is not None:
        import numpy as np
        mine = np.asarray(embed_locked(model, page.body[:2000]))
        scored = [(p.name, _cosine(mine, np.asarray(embed_locked(model, p.body[:2000])))) for p in others]
    else:
        mine_toks = _tokens(page.body)
        scored = [(p.name, _jaccard(mine_toks, _tokens(p.body))) for p in others]
    scored.sort(key=lambda x: -x[1])
    out.extend((n, s) for n, s in scored[:limit] if s >= floor)
    return out[:limit]


# ── LINK STRENGTH from OBSERVED evidence ────────────────────────────────────────────────

def _cocite_from_chain(store) -> dict[str, set]:
    """`{query: {pages}}` straight from the log chain — the source of truth the cache mirrors."""
    from engram.chain import Chain
    from engram import cites as _cites
    from engram import rename as _rename

    mapping = _rename.rename_map(store)
    by_query: dict[str, set] = {}
    for ev in Chain(store.log_path).events():
        if ev.kind == "cite" and ev.content_hash:
            # group by the QUERY, never the whole slot. Keying on the slot would make the
            # same question asked in a later session a SEPARATE group, quietly weakening every edge.
            by_query.setdefault(_cites.query_of(ev.content_hash), set()).add(
                _rename.canonical(ev.page, mapping))
    return by_query


def _pairs_from(by_query: dict) -> dict[tuple[str, str], int]:
    strength: dict[tuple[str, str], int] = {}
    for pages in by_query.values():
        if len(pages) < 2:
            continue                      # one page answering alone is not co-occurrence
        ordered = sorted(pages)
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                strength[(a, b)] = strength.get((a, b), 0) + 1
    return strength


def observed_strength(store) -> dict[tuple[str, str], int]:
    """`{(a, b): n}` — how often two pages were **observed together as an answer**."""
    from engram import axes as _axes

    by_query = None
    try:
        if _axes.is_current(store):
            cached = _axes.cocite_groups(store.root)
            if cached:
                by_query = {q: set(p) for q, p in cached.items()}
    except Exception as exc:                     # noqa: BLE001
        from engram import logs as _logs
        _logs.swallowed("links", "reading the cached co-citation groups (falling back)", exc)

    if by_query is None:
        by_query = _cocite_from_chain(store)

    # ONE definition of what a pair is — `_pairs_from`, shared with the uncached twin.
    return _pairs_from(by_query)


def strength_for(strength: dict[tuple[str, str], int], a: str, b: str) -> int:
    """Symmetric lookup — a link is evidence in both directions."""
    return strength.get((a, b)) or strength.get((b, a)) or 0
