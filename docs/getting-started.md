# Getting started

Engram installs with one command on Linux, macOS and Windows, and works with **Claude Code**. You need
**Python 3.11.4 or newer** and **git**. Install Claude Code first: the installer connects Engram to it (if you
install Claude Code later, run the installer again). You do not need an AI model or an API key.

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

1. **Checks Python** (3.11.4+) **and git**. If Python is missing, it offers to install it — with winget on Windows,
   with Homebrew on macOS — and asks first; on Linux it names the packages to install (`python3`, `python3-venv`).
2. **Installs the engine** into its own virtual environment — a fresh one each time, so running the installer
   again upgrades in place — and puts the `engram` command on your PATH. No admin rights; your system Python
   is never touched. On Linux and macOS, when its folder is not on your PATH yet, it adds one marked line to each of
   your shell's profile files that exist (`~/.profile`, `~/.bashrc`, `~/.bash_profile`, `~/.zshrc`; the one of the
   shell you use is made when it is missing). The uninstaller takes the line out again. To keep your profiles as they
   are, install with `curl -fsSL https://engram.is/install.sh | ENGRAM_NO_PROFILE=1 sh`: it prints the line instead.
3. **Runs `engram init`** — creates your store, locks it to owner-only permissions (on Linux and macOS; on Windows
   it sets none, and your user profile protects the store), writes a default
   config, self-tests (the index builds, the integrity chain verifies, the permissions are right) and sets up
   the background worker to start by itself: a systemd user service or a cron line on Linux and macOS, a
   Scheduled Task on Windows. The first time, with you at the terminal, it asks one question: how your projects are
   told apart. Enter takes "one project per git repository".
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
engram update              # shows what changes and asks, then re-runs the installer
engram update --check      # only says whether a newer version is published
engram update --to vX.Y.Z  # installs a named release, which is also how to go back
```

Your pages are kept: before the new version takes over, the installer takes a verified backup of your store, and it
migrates the store when the new version needs it. With no terminal to ask in, `engram update` needs `--yes`.
After an update, fully quit and reopen Claude Code: the tools, the hooks and the skill are read when a session
starts. Going back to a release from before a store migration needs the snapshot taken before that upgrade
restored first ([when something is wrong](setup.md#when-something-is-wrong)).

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
   lines say that nothing is measured or recorded yet; that is expected.

   **On a machine with neither systemd nor cron** (a plain container, WSL without systemd) nothing starts the worker
   by itself, so `engram init` starts it at once and the start of each coding session starts it again; `engram init`
   says so. It does not come back by itself after the machine restarts: for that, install and start cron, then run
   `engram init` again.
3. **Nothing else is required.** No model, no API key, no configuration. If you want what a model adds — sessions
   split into pieces of work, threads across days — see [Choosing a model](choosing-a-model.md).

### See that it is connected

Three checks, a few seconds each, in a Claude Code session started after the install:

1. **Type `/mcp`.** `engram` is in the list with a tick and `10 tools`. Select it: its screen reads
   `Status: ✔ connected` and `Command: engram mcp`, and *View tools* lists the 10 tools, `engram_ask` and
   `engram_save` among them. If `engram` is missing or has no tick, run `engram doctor` in a terminal: its `mcp` and
   `hooks` rows say what is wrong.
2. **Ask your agent to call `engram_stats`.** Claude Code asks you to allow the tool the first time. The answer is a
   short report of what your store holds. Being listed shows that the server started; this one call shows that the
   tools work.
3. **Run `engram doctor` in a terminal.** On a new install its `identity` row reads *no sessions recorded yet*. Once
   a session has started, that row counts the session instead: the hooks reached your store.

## Your first session

Open Claude Code in any project and work as usual. Engram runs in the background:

- **When a session starts**, Engram shows what the previous session in this project left as its next
  step, anything still owed, and work in progress. On a brand-new store there is none of that yet, and
  the card is two short things: *No pages yet*, and a status line that ends *mcp not used yet* until your
  agent first calls one of Engram's tools. Neither is a fault: a fresh store fills as you work, and you
  do not need to seed it by hand.
- **While you work**, after a shell command fails with an error that one of this project's pages quotes, Engram
  names that page to your agent. Offering pages at each prompt and before each command is one setting, off by
  default: `engram config-set advisor_cards true`.
- **When a session ends**, Engram captures it as a page. If a session crashes, it is recovered the next
  time one starts.
- **When your agent learns something worth keeping** — a trap, a fix, a decision — it saves a typed page
  with `engram_save`. The skill tells it when.

Three things you will see in Claude Code:

- **It asks before it uses a tool you have not allowed.** The first time your agent calls one of Engram's tools,
  you are asked to approve it. To allow them all for good, run `/permissions` and add the rule `mcp__engram__*`.
- **At the end of a turn Engram may ask your agent for a short hand-over note**: where the work stands and what
  comes next. Claude Code shows it as a line that begins `Stop hook says:`. It is addressed to the agent; nothing
  is asked of you.
- **Engram refuses one kind of command.** When your agent runs `git checkout <file>` or `git restore <file>` on a
  file with uncommitted changes, Engram refuses it, because it would discard them. Your agent is told why.

Already have a `CLAUDE.md` or `MEMORY.md` full of notes? Seed the store from them. By default `engram bootstrap`
reads the `CLAUDE.md` and `MEMORY.md` in `~/.claude`. For a project's notes, name the folder and the project:

```bash
engram bootstrap                                         # the notes in ~/.claude
engram bootstrap --from <that folder> --project <name>   # a project's notes
```

---

## Your first recall

Ask in plain language — the words of your problem, not the words of the answer:

```bash
engram ask "my push keeps getting blocked by the secret scanner"
```

You get back the pages that answer, each with a one-line label. Add `--text` to read them, or ask for one by
its name. Check the
health of the store any time:

```bash
engram doctor      # every part of the install, one line each
engram lint        # links to missing pages; as advice: orphan pages, links to retired pages
```

---

## Next

- **[Core concepts](concepts.md)** — how memory is captured, recalled and trusted.
- **[Everyday commands](commands.md)** — the few you actually reach for.
- **[Choosing a model](choosing-a-model.md)** — what a model adds, and why the core needs none.
