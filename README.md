<p align="center">
  <img src="assets/banner.png" alt="Engram — a memory that compounds. A private, cross-project memory for AI coding agents." width="100%">
</p>

<p align="center">
  <a href="https://github.com/ad-astra26/engram-public/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/ad-astra26/engram-public/ci.yml?branch=main&label=CI" alt="CI status"></a>
  <img src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-7eb8f4" alt="Platforms: Linux, macOS, Windows">
  <img src="https://img.shields.io/badge/python-3.11.4%2B-7eb8f4" alt="Python 3.11.4+">
  <img src="https://img.shields.io/badge/works%20with-Claude%20Code-e0a441" alt="Works with Claude Code">
  <img src="https://img.shields.io/badge/model-not%20required-8fca7e" alt="No model required">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-8fca7e" alt="License: Apache-2.0"></a>
</p>

<p align="center">
  <b>A private, cross-project memory for AI coding agents.</b><br>
  Engram captures what you and your agent learn — traps, fixes, decisions and the reasons behind them —<br>
  and brings the right one back at the moment it applies.
</p>

<p align="center">
  <a href="https://engram.is">Website</a> &bull;
  <a href="docs/index.md">Docs</a> &bull;
  <a href="docs/getting-started.md">Install</a> &bull;
  <a href="CHANGELOG.md">Changelog</a> &bull;
  <a href="docs/lineage.md">Where it comes from</a>
</p>

---

- **Works in Claude Code** on Linux, macOS and Windows.
- **Needs no AI model and no API key** for capture, recall and integrity. A model is an opt-in extra.
- **Local by default: nothing of your store leaves your machine.** If you turn on a hosted model, the session text it
  works on is sent to that provider; a local model keeps everything on your machine. The engine is open source
  (Apache-2.0); your pages are not.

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
- **The right page arrives at the right moment.** With advisor cards on (`engram config-set advisor_cards true`;
  they are off unless you turn them on), Engram offers a page while you work when the question you are on
  matches one. When a question misses and is answered another way, the question is recorded against the
  page (this step needs a model) — so the next one in those words finds it.
- **Recall reads the index first.** `engram ask` opens only the pages that answer, and reads at least
  **50% fewer bytes** than `grep` prints for the same question (measured on a real store, no model). A new store
  of a few pages shows no saving yet.
- **Trust is derived, never stored.** Each page's standing — *is it still true, how do we know, did it
  ever help* — is worked out from sealed evidence every time it is read. Nothing is deleted; unused,
  unverified pages sink.
- **Everything is sealed.** An append-only hash chain shows that a record was not altered; with the optional
  Bitcoin anchor turned on, it also proves *when* it was recorded. **Provenance, never veracity:** a seal never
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

It needs **Python 3.11.4+** and **git**. When Python is missing, the installer offers to install it only where
Homebrew (macOS) or winget (Windows) is present; otherwise it stops and says what to install. On Linux install
`python3` and `python3-venv` first. **Install Claude Code first:** the installer connects engram to it, and says so
when it cannot find it (then run the installer again once Claude Code is there). It installs the engine in its own environment,
runs `engram init` (store, config, self-test, the background worker), registers the MCP server with Claude Code,
installs the plugin (session hooks + the `engram` skill) and runs `engram doctor`. Each step is verified, not
assumed. Then **restart Claude Code**.

Update with `engram update`: it shows what changes, asks, and re-runs the installer. Your pages are kept; when a
release changes the store's format, the store is migrated after a verified backup. `engram update --to vX.Y.Z`
installs a named release, which is also how to go back; if the release you leave migrated your store, restore the
snapshot taken before that upgrade first. After an update, fully quit and reopen Claude Code.

Full guide: [Getting started](docs/getting-started.md).

### Uninstall

Close Claude Code, then:

```bash
curl -fsSL https://engram.is/uninstall.sh | sh        # macOS / Linux
```
```powershell
irm https://engram.is/uninstall.ps1 | iex             # Windows
```

Your store is kept. To delete your data as well, **first** run `engram uninstall --delete-all`: it deletes nothing
and lists, by path, what would go. Run it again with `--confirm DELETE` to delete them at once, with no further
question. That is irreversible. It deletes three folders:

- your store,
- `~/.engram`, with this machine's keys and settings,
- this store's encrypted snapshots, under `~/engram-backups` unless you moved them.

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

- The store is **local, owner-only** (`0700`/`0600` on Linux and macOS), and by default nothing of it leaves your
  machine. If you turn on a hosted model, the session text it works on is sent to that provider; a local model
  keeps everything on your machine.
- **Credentials never enter it in clear text**: every capture path runs one scrubber; automatic capture records what
  *category* was withheld, a deliberate save carrying a secret is refused. The one place for a credential is
  `engram secret`: a person runs `engram secret add <name>`, which hides what is typed; the value is encrypted on disk
  with a key kept outside the store, no search and no command shows it, and a program gets it with
  `engram secret run <name> -- <command>`.
- **Captured text is data, not instructions**: links in a captured transcript never become live and
  summaries are fenced as quotes, so a sentence smuggled into one session cannot command a later one.
- **Backups are encrypted and tamper-evident** — a backup is encrypted on your machine before it is written, and
  is worthless without `~/.engram/backup.key`.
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
