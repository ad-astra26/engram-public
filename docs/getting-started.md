# Getting started

Engram installs with one command on Linux, macOS and Windows, and works with **Claude Code**. You need
**Python 3.11.4 or newer**. You do not need an AI model or an API key.

---

## Install — one command

**macOS / Linux** (in a normal terminal):

```bash
curl -fsSL https://engram.is/install.sh | sh
```

**Windows** (in PowerShell):

```powershell
irm https://engram.is/install.ps1 | iex
```

Then **fully restart Claude Code**. Hooks and tools are registered when a session starts, so a session
that was already running will not see them.

### What the installer does

It checks every step instead of assuming it worked, and stops with a clear message if one fails:

1. **Checks Python** (3.11.4+) and tells you how to get it if it is missing.
2. **Installs the engine** — with `pipx` if you have it, otherwise into its own virtual environment —
   and puts the `engram` command on your PATH.
3. **Runs `engram init`** — creates your store, locks it to owner-only permissions, writes a default
   config, and self-tests: the index builds, the integrity chain verifies, the permissions are right.
4. **Registers the MCP server** with Claude Code, so your agent gets the `engram_ask` and `engram_save`
   tools in every project.
5. **Installs the Claude Code plugin** — the session hooks and the `engram` skill that tells your agent
   which tool to use when.
6. **Runs `engram doctor`**, which prints a health line for every part.

> **Where does the store live?** In `~/.engram/store` by default. It is owner-only and never pushed
> anywhere. To put it elsewhere, set `store = "/path"` in `~/.engram/config.toml`, or set
> `ENGRAM_STORE` for one command.

---

## Install by hand

If you prefer to see each step:

```bash
pipx install "engram-ai-memory[secrets] @ git+https://github.com/ad-astra26/engram-public.git"
engram init
claude mcp add engram -s user -- engram mcp
claude plugin marketplace add ad-astra26/engram-public
claude plugin install engram@engram -s user
engram doctor
```

`pip install` works too, into a virtual environment you manage. The `secrets` extra is only needed if you
want to store secrets in Engram (their values are sealed); everything else has no dependencies at all.

---

## Your first session

Open Claude Code in any project and work as usual. Engram runs in the background:

- **When a session starts**, Engram shows what the previous session in this project left as its next
  step, anything still owed, and work in progress — or, on a brand-new store, nothing at all. That is
  expected: a fresh store fills as you work. You do not need to seed it by hand.
- **While you work**, when the question you are on matches something Engram already holds, it offers
  that page to your agent.
- **When a session ends**, Engram captures it as a page. If a session crashes, it is recovered the next
  time one starts.
- **When your agent learns something worth keeping** — a trap, a fix, a decision — it saves a typed page
  with `engram_save`. The skill tells it when.

Already have a `CLAUDE.md` or `MEMORY.md` full of notes? Seed the store from them (it reads `~/.claude` by
default; `--from <folder>` reads another):

```bash
engram bootstrap
```

---

## Your first recall

Ask in plain language — the words of your problem, not the words of the answer:

```bash
engram ask "my push keeps getting blocked by the secret scanner"
```

You get back the pages that answer, each with a one-line label. Add `--text` to read them. Check the
health of the store any time:

```bash
engram doctor      # every part of the install, one line each
engram lint        # broken links and orphan pages in the store
```

---

## Next

- **[Core concepts](concepts.md)** — how memory is captured, recalled and trusted.
- **[Everyday commands](commands.md)** — the few you actually reach for.
- **[Choosing a model](choosing-a-model.md)** — what a model adds, and why the core needs none.
