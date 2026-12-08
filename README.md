# Engram

**A private, cross-project memory for AI coding agents.** Engram captures what you and your agent learn
— traps, fixes, decisions and the reasons behind them — as small, linked Markdown pages, and brings the
right one back at the moment it applies. Knowledge compounds instead of being rediscovered every session.

- **Works in Claude Code** on Linux, macOS and Windows.
- **Needs no AI model and no API key** for capture, recall and integrity. A model is an opt-in extra.
- **No plaintext of your store ever leaves your machine.** The engine is open source (Apache-2.0); your pages are not.

📖 Docs: **[engram.is](https://engram.is)** · the same pages are in [`docs/`](docs/index.md).

---

## Why

Coding agents forget everything between sessions. The usual workaround — a hand-kept notes file — grows,
goes stale, and a stale note is still *obeyed*. And search has a blind spot: you ask in the words of the
**problem** ("my push keeps getting blocked by the secret scanner"), while the note that answers it is
written in the words of the **answer** ("credential scanner pre-push hook").

Engram is built around both problems:

- **Capture is automatic.** Every session becomes a page when it ends; a crashed one is recovered next
  time. Your agent saves **typed pages** as it learns — a *gotcha* must say the trap, the tell and the fix;
  a *decision* must say what would reverse it — so pages are findable later, not vague.
- **Continuity is built in.** Each session ends with a short note on what it was about and what to do
  next; the next session in that project opens with it, plus anything still owed.
- **The right page arrives at the right moment.** While you work, Engram offers a page when the question
  you are on matches one. When a question misses and is answered another way, the question is recorded
  against the page — so the next one in those words finds it.
- **Recall reads the index first.** `engram ask` opens only the pages that answer, and reads at least
  **half** the bytes `grep` would print for the same question (measured on a real store, no model).
- **Trust is derived, never stored.** Each page's standing — *is it still true, how do we know, did it
  ever help* — is worked out from sealed evidence every time it is read. Nothing is deleted; unused,
  unverified pages sink.
- **Everything is sealed.** An append-only hash chain, optionally anchored to Bitcoin — which proves
  *when* something was recorded and that it was not altered. **Provenance, never veracity:** a seal never
  claims a page is true.

---

## Install

**macOS / Linux**

```bash
curl -fsSL https://engram.is/install.sh | sh
```

**Windows** (PowerShell)

```powershell
irm https://engram.is/install.ps1 | iex
```

The installer checks Python (3.11.4+), installs the engine, runs `engram init` (store, config, self-test),
registers the MCP server with Claude Code, installs the plugin (session hooks + the `engram` skill) and
runs `engram doctor`. Each step is verified, not assumed. Then **restart Claude Code**.

By hand:

```bash
pipx install "engram-ai-memory[secrets] @ git+https://github.com/ad-astra26/engram-public.git"
engram init
claude mcp add engram -s user -- engram mcp
claude plugin marketplace add ad-astra26/engram-public
claude plugin install engram@engram -s user
```

Full guide: [Getting started](docs/getting-started.md).

---

## Use it

Mostly, you don't — it runs in the background. When you want it directly:

```bash
engram ask "my push keeps getting blocked by the secret scanner"   # pages that answer, with labels
engram ask "<question>" --text                                     # ...and their text
engram save gotcha --trap "..." --tell "..." --fix "..."           # write one down by hand
engram bootstrap                                                   # seed from your existing CLAUDE.md / MEMORY.md
engram doctor                                                      # health of every part, one line each
engram export --okf ./bundle                                       # an Open Knowledge Format bundle
```

[Everyday commands](docs/commands.md) · [Full reference](docs/reference.md) ·
[Core concepts](docs/concepts.md) · [Choosing a model](docs/choosing-a-model.md)

---

## Privacy — what it protects, and what it does not

- The store is **local, owner-only** (`0700`/`0600`), and never pushed or uploaded in plain text.
- **Credentials never enter it**: every capture path runs one scrubber; automatic capture records what
  *category* was withheld, a deliberate save carrying a secret is refused.
- **Captured text is data, not instructions**: links in a captured transcript never become live and
  summaries are fenced as quotes, so a sentence smuggled into one session cannot command a later one.
- **Backups are encrypted and tamper-evident** — and worthless without `~/.engram/backup.key`.
  Copy that key somewhere safe, off the machine, once.
- **Not protected against:** the live store is plain text on your disk. Whatever your own operating system
  can read, it can read.

Report a vulnerability: see [SECURITY.md](SECURITY.md).

---

## Where it comes from

Engram grew up alongside three projects by the same team — **[Titan AI](https://iamtitan.tech)**,
**[Mnemosyne](https://getmnemosyne.com)** and **[aimate](https://aimatehq.com)** — and ideas moved both
ways: evidence-derived trust and the sealed chain came from Titan and Mnemosyne, the build ledger from
aimate, and Engram became the memory all three are developed with. Its retrieval model is Andrej
Karpathy's "LLM Wiki"; its format converges with Google's Open Knowledge Format.
More in [docs/lineage.md](docs/lineage.md) and [ATTRIBUTION.md](ATTRIBUTION.md).

---

## Contributing

Issues and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md), and
[ARCHITECTURE.md](ARCHITECTURE.md) for how the engine is put together.

Licensed under [Apache-2.0](LICENSE).
