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

1. **Checks Python** (3.11.4+). If it is missing, it offers to install it — with winget on Windows, with
   Homebrew on macOS — and asks first.
2. **Installs the engine** into its own virtual environment — a fresh one each time, so running the installer
   again upgrades in place — and puts the `engram` command on your PATH. No admin rights; your system Python
   is never touched.
3. **Runs `engram init`** — creates your store, locks it to owner-only permissions, writes a default
   config, self-tests (the index builds, the integrity chain verifies, the permissions are right) and sets up
   the background worker to start by itself: a systemd user service or a cron line on Linux and macOS, a
   Scheduled Task on Windows.
4. **Registers the MCP server** with Claude Code, so your agent gets the `engram_ask` and `engram_save`
   tools in every project.
5. **Installs the Claude Code plugin** — the session hooks and the `engram` skill that tells your agent
   which tool to use when.
6. **Runs `engram doctor`**, which prints a health line for every part.

> **Where does the store live?** In `~/.engram/store` by default. It is owner-only and never pushed
> anywhere. To put it elsewhere, set `store = "/path"` in `~/.engram/config.toml`, or set
> `ENGRAM_STORE` for one command.

---

## Update and remove

```bash
engram update            # re-runs the installer for your system; your store is untouched
engram update --check    # only says whether a newer version is published
```

To remove Engram, close Claude Code and run the uninstall command for your system. It keeps your store:

```bash
curl -fsSL https://engram.is/uninstall.sh | sh        # macOS / Linux
```
```powershell
irm https://engram.is/uninstall.ps1 | iex             # Windows
```

---

## Right after installing

1. **Fully quit and reopen Claude Code.** Its tools and hooks load when it starts, so a session that was already open
   does not see Engram.
2. **Check that everything is green:** `engram doctor` prints one line per part. Within about five minutes of installing,
   the `daemon` line reads *capture working · model work working · upkeep working* — the background worker started by
   itself (a systemd service or a cron line on Linux and macOS, a Scheduled Task on Windows). On a brand-new store a few
   lines say there is *nothing to measure yet*; that is expected.
3. **Nothing else is required.** No model, no API key, no configuration. If you want the optional extras — sessions
   split into pieces of work, threads across days — see [Choosing a model](choosing-a-model.md).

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
