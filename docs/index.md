# Engram — a memory that compounds

Engram is a **private, cross-project knowledge base for AI coding agents**. It captures what you and
your agent learn — traps, fixes, decisions, the reasons behind them — as small, linked Markdown pages,
and brings the right ones back at the moment they apply. Knowledge **compounds** instead of being
re-derived from scratch every session.

The engine is open source (Apache-2.0), and the core needs no AI model and no API key. **By default nothing of your
store leaves your machine.** If you turn on a hosted model, the session text it works on is sent to that provider; a
local model keeps everything on your machine. Pages Engram hands your assistant go where your assistant's model runs.

---

## The problem it solves

AI coding agents are brilliant in the moment and amnesiac between sessions. Every new conversation
starts cold: the trap you hit last week, why you chose one library over another, the retry logic you
already debugged — all of it is rediscovered, re-grepped or re-explained.

The usual fix is a hand-kept notes file. It helps for a while, then it grows, goes stale, and — worst of
all — a stale note is still *obeyed*. And plain search has a blind spot: you ask in the words of the
**problem** ("my push keeps getting blocked by the secret scanner"), while the page that answers it is
written in the words of the **answer** ("credential scanner pre-push hook"). The two can share no words
at all.

---

## What Engram does

- **Captures automatically.** Every session becomes a page when it ends; a session that crashed is
  recovered at the next start. You never have to remember to write things down.
- **Keeps typed, linked pages.** A *gotcha* has a trap, the tell that you are about to hit it, and the
  fix. A *decision* has the verdict and what would reverse it. Each kind has required fields, so a page
  is findable later instead of vague.
- **Carries continuity.** Each session ends with a short note on what it was about and what to do next;
  the next session in that project opens with it, along with anything still owed.
- **Offers pages while you work.** After a shell command fails with an error that one of this project's pages
  quotes, Engram names that page to your agent. Offering pages at each prompt and before each command — before
  the mistake, not after — is one setting, off by default: `engram config-set advisor_cards true`.
- **Recalls index-first.** `engram ask` reads its indexes, opens only the pages that answer, and cites
  them — at least 50% fewer bytes than `grep` prints for the same question.
- **Is honest about trust.** Every page's trust is worked out from evidence each time it is read, and
  everything is sealed in a hash chain. Anchoring that chain to Bitcoin is optional and off by default; it
  proves *when* something was recorded, never that it is *true*.

---

## How it feels — 30 seconds

```
$ engram ask "my push keeps getting blocked by the secret scanner"
[[pushing-a-branch-while-the-credential-scanner]] · gotcha · myapp — pushing a branch while the credential scanner pre-push hook is installed
(1 citations · 1758 bytes read)
  ↳ nothing here answered it?  engram missed "my push keeps getting blocked by the secret scanner"
```

The page was written in different words than the question, and it is found anyway. Most of the time you
will not type this at all: once Engram is wired into Claude Code it works in the background — opening
each session with where you left off, and, when a command fails, naming to your agent the page that quotes its error.

---

## Where to go next

- **[Getting started](getting-started.md)** — install it on Linux, macOS or Windows, and run your first recall.
- **[Core concepts](concepts.md)** — how memory is captured, recalled and trusted, in plain language.
- **[Everyday commands](commands.md)** — the handful you actually reach for.
- **[Setup & management](setup.md)** — where the store lives, `doctor`, backups, the background daemon.
- **[Choosing a model](choosing-a-model.md)** — what works with no model at all, and what a model adds.
- **[Using it in your editor](editors.md)** — Claude Code, and other tools that speak MCP.
- **[Full command reference](reference.md)** — every command, generated from the program itself.
- **[FAQ](faq.md)** — does my data leave my machine, do I need an API key, what "sealed" proves.
- **[Where it comes from](lineage.md)** — the projects Engram grew up with, and the ideas it builds on.

---

*Engram builds on Andrej Karpathy's "LLM Wiki" retrieval model, converges with Google's Open Knowledge
Format, and inherits its evidence-ruled trust model from the projects it grew up with
([where Engram comes from](lineage.md)). Apache-2.0.*
