"""Ideation — record ideas & optimizations with HONEST attribution."""
from __future__ import annotations

from engram import naming
from engram.naming import slug

import re
from datetime import date
from dataclasses import dataclass
from pathlib import Path

from engram.chain import Chain, content_hash
from engram.store import Store
from engram import pending as _pending

ORIGINS = {"claude", "maker", "joint"}


def record_idea(root: Path, text: str, origin: str, project: str,
                status: str = "proposed", implements: str | None = None,
                *, writer: str) -> Path:
    """Write a `kind: idea` page (honest origin) and seal an event on the `idea` sidechain."""
    if origin not in ORIGINS:
        raise ValueError(f"origin must be one of {sorted(ORIGINS)}, got {origin!r}")
    store = Store(root)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    name = naming.page_name("idea", text, fallback="idea")

    try:
        from engram import session as _session
        _sid = _session.current(root)
    except Exception:      # silent-ok: a label may never destroy the idea it labels
        _sid = ""
    fm = [f"name: {name}", "kind: idea", f"projects: [{project}]", f"origin: {origin}",
          f"status: {status}", f"created: {date.today().isoformat()}",
          "source_authority: inferred"]
    if implements:
        fm.append(f"implements: {implements}")
    if _sid:
        fm.append(f"session: {_sid}")
    impl = f" · **Implements:** {implements}" if implements else ""
    body = (f"{text}\n\n"
            f"**Origin:** {origin} · **Status:** {status}{impl}\n\n"
            f"*Speculative until implemented (source_authority: inferred). Recall this before a "
            f"creative session to build on it.*\n")
    page = store.pages_dir / f"{name}.md"
    fm.append(f"writer: {writer}")               # NOT `origin:`, which is the idea's attribution
    _pending.write_page(page, "---\n" + "\n".join(fm) + "\n---\n" + body, credentials=_pending.REFUSE)

    Chain(store.chain_path("idea")).append("idea", name, content_hash(f"{origin}:{text}"))
    # an idea was NEVER indexed at write; now its row is owed
    _pending.owe_index(root, name)
    return page


@dataclass(frozen=True)
class Candidate:
    """A synthesised idea CANDIDATE — a derived view, never a record."""

    id: str
    text: str
    sources: list[str]
    #: A third provenance beside `claude|maker|joint`: neither of us had this thought. Attribution on
    #: the idea chain is honest BOTH ways, and blending a synthesis in would corrupt that.
    origin: str = "synthesized"


_SYNTH_PROMPT = (
    "Below are {n} short ideas from an engineer's notebook. A similarity pass says they are related, "
    "and that pass is often WRONG — it matches on surface words.\n\n"
    "FIRST decide one thing: do these two share a CONCRETE subject — the same mechanism, file, "
    "failure, or decision?\n"
    "A shared ABSTRACT theme is not a relation. \"Both are about quality\", \"both involve timing\", "
    "\"both describe a pivotal turn\", \"both trade convenience against reliability\" are the shapes "
    "this question exists to reject: any two ideas can be joined at a high enough abstraction, and "
    "doing so produces a sentence that reads well and says nothing.\n\n"
    "If they do NOT share a concrete subject, reply with exactly: NONE\n\n"
    "Only if they do, write ONE complete, grammatical English sentence naming what they are circling "
    "and the TENSION between them. Use ordinary prose with articles and verbs — not keywords or "
    "note-form. Do not propose a solution, do not merge them into a new idea, do not flatter.\n\n"
    "{ideas}"
)


def synthesize(root: Path, llm_fn=None, limit: int = 5) -> list[Candidate]:
    """Propose lightly-synthesised candidates across related ideas. `[]` unless explicitly enabled."""
    from engram import config, links, telemetry

    cfg = config.load(root)
    if not (cfg.idea_synthesis and cfg.enables("llm")):
        return []                       # off by default AND profile-gated: it spends tokens

    store = Store(root)
    ideas = {p.name: p for p in store.pages() if p.kind == "idea"}
    if len(ideas) < 2:
        return []

    seen: set[frozenset] = set()
    out: list[Candidate] = []
    for name, page in ideas.items():
        for other, _score in links.related(store, name, limit=1):
            pair = frozenset((name, other))
            if other not in ideas or pair in seen:
                continue
            seen.add(pair)
            texts = "\n".join(f"- {ideas[n].summary}" for n in sorted(pair))
            prompt = _SYNTH_PROMPT.format(n=2, ideas=texts)
            # the INJECTED path must state its op too, or the policy sees it only on
            # the default path — the same half-wiring that left `counted()` swallowing it.
            answer = llm_fn(prompt, "synthesize") if llm_fn else _default_llm(prompt, root)
            text = (answer or "").strip().lstrip("- ").strip()
            if not text or text.upper().startswith("NONE"):
                continue                # a non-answer is not a synthesis: one was once sealed as a page
            out.append(Candidate(id=content_hash(" ".join(sorted(pair)))[:12], text=text,
                                 sources=sorted(pair)))
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break

    # say WHY nothing came back. "no key", "network down" and "the model declined" all
    # presented identically as an empty string, and that silence is what made a misconfigured store
    # look like a quiet one for a day.
    from engram import llm as _llm
    status = _llm.provider_status(root)
    telemetry.record(store, "synthesis-proposed",
                     {"candidates": len(out), "pairs_tried": len(seen),
                      "provider": status["model"], "key": status["key"]})
    if not out and seen and not status["key"]:
        print(f"⚠ synthesis found no candidates and the LLM has no key — looked in "
              f"{', '.join(status['looked_in'])}")
    return out


def _default_llm(prompt: str, root: Path | None = None) -> str:
    from engram import llm
    return llm.complete(prompt, store_root=root, op="synthesize")


def promote_candidate(root: Path, candidate: Candidate, project: str) -> Path:
    """Turn a candidate into a REAL idea, because a person chose it."""
    from engram import telemetry

    text = f"{candidate.text} (from {', '.join(candidate.sources)})"
    page = record_idea(root, text, origin="joint", project=project, writer="producer")
    telemetry.record(Store(root), "synthesis-promoted",
                     {"candidate": candidate.id, "sources": candidate.sources})
    return page

