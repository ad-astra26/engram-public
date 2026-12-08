# Attribution

Engram stands on other people's work. This file is maintained **continuously** so that credit
is honest and complete the day the engine is published — never reconstructed from memory afterward.
Evidence tags: `[V]` read from a primary source · `[I]` inferred.

## The foundation — Andrej Karpathy's "LLM Wiki"

The core retrieval model is Karpathy's, not ours. `[V]`
- **Source:** gist `karpathy/442a6bf555914893e9891c11519de94f` (2026-04-04) + X announcement.
- **What we took:** the **index-as-router** retrieval (read `index.md` first → select pages → read only
  those → answer with citations; RAG inverted so knowledge compounds), the `raw`/`wiki`/`index`/`log`
  layering, a **schema/CLAUDE.md** as the agent's conventions, and **lint-on-a-timer** as the
  non-optional anti-rot mechanism. Engram's `store.py`/`router.py`/`linter.py` are a direct
  implementation of this model.

## Community extensions (credited as theirs, not Karpathy's, not ours) `[I]` attribution

Surfaced in the gist thread; attribution to specific authors is uncertain, so we credit the community
collectively and will name individuals before publishing:
- **Document "passports"** (an immutable authority/type header) — informs our `source_authority` axis.
- **Frontmatter dependency `refs:`** for push-based staleness.
- **Hybrid search** — SQLite FTS5 (keyword) + on-device embeddings, reciprocal-rank-fused — for scale
  past a few hundred pages (our deferred retrieval path).
- **`qmd`** — a third-party local markdown search engine (hybrid BM25/vector + LLM re-rank).

## Our own lineage — Titan AI, Mnemosyne and aimate

Engram grew up alongside three projects by the same team — [Titan AI](https://iamtitan.tech),
[Mnemosyne](https://getmnemosyne.com) and [aimate](https://aimatehq.com) — and ideas moved both ways:
patterns proven there were carried in, and Engram became the memory all three are developed with
(see `docs/lineage.md`). What Engram adds *beyond* the LLM-Wiki, from that work:
- **Live-derived evidence-axes** (`verified` / `source_authority` / `used`) as a decay/ranking layer —
  Karpathy's wiki has no time-decay. From Mnemosyne's evidence graph.
- **Timechain integrity** — an ACT-R-typed chain topology (genesis + procedural/episodic/ideation/
  milestone sidechains), sealing memory events (including `verify` events) with the honest boundary
  that anchoring proves **provenance, not veracity**. Ported and customized from Mnemosyne's timechain.
- **The falsifier / measure-before-claim discipline** — every claim dies under its own sabotage.
- **The build ledger** — decisions state their promises; what is built is derived from proofs. From aimate.

## License

**Apache-2.0** (decided 2026-07-20) — matches Google's OKF license, standard for a dev tool, and
patent-grant-friendly. The full text is in `LICENSE`;
the engine is public, and no plaintext of your store ever leaves your machine.
