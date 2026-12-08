# Architecture

How the Engram engine is put together, for someone about to read or change the code. For what Engram
*does*, start with the [docs](docs/index.md); for how to contribute, see [CONTRIBUTING.md](CONTRIBUTING.md).

---

## The shape in one paragraph

Knowledge lives as **Markdown pages** in a local **store**. Everything else is derived from those pages and
from append-only **chains** of sealed events: the indexes that recall reads, the trust of every page, the
wiki clusters, the per-project continuity page. A **CLI** (`engram`) and an **MCP server** (`engram mcp`)
are the two front doors; **hooks** in the coding terminal call the CLI at session start, on each prompt and
tool call, and at session end. A supervised **daemon** does the slow work in the background, in three lanes,
and a separate **advisor** process answers the latency-sensitive "is there a page for this moment?" question.

---

## On disk

```
~/.engram/                     machine scope — never synced, never part of the store
  config.toml                  where the store is, machine-wide settings
  secrets.toml                 API keys (owner-only)
  backup.key · secret.key      the keys for encrypted backups and sealed secrets
  store/                       THE STORE (owner-only, 0700/0600)
    pages/*.md                 one page = one thing: frontmatter + body + [[links]]
    chains/<kind>/*.jsonl      append-only, hash-linked event sidechains (attest, session, work, idea, …)
    log.jsonl                  the genesis log: content-hash snapshots of pages
    anchors/*.ots              OpenTimestamps proofs of the daily genesis root (optional)
    index-*.md                 DERIVED indexes, one family per namespace — rebuildable from pages
    context/                   the context graph: question-side phrasings that lead to pages
    config.toml                the store's own settings (`engram config` lists every one)
```

**Invariant:** every index and view is reconstructible from the pages and chains alone. Delete a derived
file and the next rebuild produces the same bytes.

---

## The modules, by job

| Job | Modules |
|---|---|
| **Front doors** | `fastpath` (console entry), `cli` (every command), `mcp_server` (MCP tools), `hooks_contract` (what each terminal event must call) |
| **The page substrate** | `store` (pages + derived indexes), `schema` (every page kind and its slots — the one definition), `authoring` (the single typed write path), `naming`, `ids`, `rename`, `dedupe`, `linter` |
| **Recall** | `router` (index-first `ask`), `context` + `keys` (the question side), `recalls`, `counterfactual` (what recall saved vs grep) |
| **The advisor** | `advise/` (adapters, core, ledger, replay, failure), `advisor_server` (its own supervised process), `signals` (what may be ranked on), `embed` + `warmth` (optional meaning-based candidates) |
| **Capture and distillation** | `trace` (what a session did, from hooks), `digest` (session → page), `segments` + `frames` + `frames_gate` (session frames), `threads` (cross-session), `synthesis` (wiki and other derived pages), `atomize` + `splitter`, `lessons` (voiced lessons → authoring prompt), `bootstrap` |
| **Continuity** | `session`, `arc`, `superarc`, `work` (parallel-session ledger), `unlanded` |
| **Trust and integrity** | `chain` (hash-linked log), `attest` + `axes` (evidence → trust, derived), `anchor` (Bitcoin), `hlc` (event ordering), `grounding` |
| **Safety** | `secrets` (the capture scrubber), `secrets_at_rest` (sealed `secret` values), `guard`, `paths` (owner-only files) |
| **Running it** | `daemon` + `lanes` + `queue` + `miners` + `patterns/` (background work), `control` (daemon API), `persist` (systemd / cron / scheduled task), `release` (a box runs a release, not a working tree), `llm` (the optional model client) |
| **Health** | `doctor`, `stats`, `health`, `quality`, `telemetry`, `diagnostic`, `units`, `disk` |
| **Backups and interop** | `vault` (encrypted backups), `okf` (Open Knowledge Format export), `repair` |

---

## Principles the code follows

- **One home per fact.** A rule, a list or a format is defined once and derived everywhere else. Two copies
  drift silently; most modules above exist to be the single definition of something.
- **Derived, never stored.** Trust, status and indexes are computed from pages and sealed events. A stored
  verdict starts lying the moment the evidence under it moves.
- **Fail loud, never silent.** A caught exception says something — logs it, reports it, or is marked with
  the reason it may stay quiet. "Nothing happened" and "something broke" must look different.
- **Provenance, not veracity.** A seal proves when something was recorded and that it was not altered —
  never that it is true. No surface may present an unverified page as established fact.
- **No model on the core path.** Capture, recall, the advisor and integrity run with no model; model work
  is background, bounded per call, and optional.

---

## Tests

`tests/` runs the installed `engram` command in an isolated home with no model and checks what a new user
meets first: install, init, save → ask, lint, seal and verify, export, and that every plugin hook calls a
real command.

```bash
pip install -e ".[secrets]" pytest
pytest tests
```
