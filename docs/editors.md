# Using Engram in your editor

Engram speaks the **Model Context Protocol (MCP)**, the open standard for connecting tools to AI coding
assistants. That means **one server plugs into most AI coding CLIs** — the same memory, in every
terminal you work in.

The server is always the same command: `engram mcp`. What changes between tools is only *where* you
register it. Whatever the tool, make sure you have installed the `engram` engine first (see
**[Getting started](getting-started.md)**) so the command is on your PATH.

---

## What the MCP server exposes

Each tool drives the same code path as its `engram` command, so a call behaves
identically whether it arrives from your editor or your terminal — there is one implementation, never
a second one for MCP.

| Tool | What your assistant uses it for |
|---|---|
| **`engram_ask`** | Index-first recall over your store. The one it reaches for most: pull the relevant pages mid-conversation instead of re-deriving them. Each page surfaced is sealed with a record that it was used. A question can be narrowed with `kinds` and `project`. |
| **`engram_save`** | Capture a typed engram — the fast path. Everything except the judgement itself is machine-filled: name, dates, project, provenance. |
| **`engram_extend`** | Add to a page that already exists, in place. It is what `engram_save` sends your assistant to when it refuses a near-duplicate, so one page grows instead of two splitting what a search finds. |
| **`engram_idea`** | Record a genuine idea or optimization, with honest attribution — yours, your assistant's, or joint. |
| **`engram_note`** | Append a sealed note to a chain: procedural, episodic, idea, or milestone. |
| **`engram_stats`** | Health and what Engram has saved you — pages held, reading avoided net of its own cost, chain and anchor integrity. Read-only. |
| **`engram_arc_so_far`** | Save where this session got to and what the next one should do first. It survives a context compaction, so a long session does not lose its own thread. |
| **`engram_work_claim`** | Say what you are touching, so a parallel session can decide whether to wait. Call it at the first edit of a subsystem — Engram already records *that* you touched a file; this is the *why*. |
| **`engram_work_done`** | Mark a claimed subsystem finished. This is the moment Engram asks you for the session's hand-over note (its arc): at a completion there is something to hand over, and between completions there is not — which is why nothing nags you in between. |
| **`engram_judge`** | Settle a link that keeps being offered and never used. See [when recall keeps offering the wrong page](setup.md#when-recall-keeps-offering-the-wrong-page). |

Any MCP-capable assistant that can reach these gets your memory. `engram_ask` alone is enough to be
useful on day one; the rest are there when you want to write back.

---

## Claude Code (the plugin)

Claude Code has a first-class plugin that wires more than just recall — it also adds the automatic
session hooks (a session opens with where the last one stopped, and is captured as a page when it ends) and a
skill that tells your agent when to ask and when to save.

**The installer does all of it.** [Getting started](getting-started.md) has the one command. It installs the
engine, registers Engram's tool server with Claude Code and installs the plugin. Then **fully restart Claude Code**:
hooks and tools are registered when a session starts, so a session that was already running does not see them.

The plugin alone is not enough: a plugin cannot install the engine, and without the engine its hooks and tools have
nothing to run.

**By hand.** With the engine installed, these are the two registrations the installer makes, as `engram init`
prints them. Run them in a normal terminal, then restart Claude Code:

```bash
claude plugin marketplace add ad-astra26/engram-public && claude plugin install engram@engram -s user
claude mcp add engram -s user -- engram mcp
```

**Scripted runs.** With `claude -p` nobody is there to approve a tool, so one that is not allowed is refused. Name
Engram's tools on the command line: `claude -p --allowedTools "mcp__engram__*" …`.

Once installed you get:

- **`engram_ask`** — the recall tool Claude can call itself.
- **The `engram:engram` skill** — when to ask and when to save. Claude Code loads it by itself when the
  work calls for it; `/engram:engram` loads it by hand.
- **Session hooks** — each session opens with where the last one in this project stopped, what is still owed
  and the work in flight; when it ends, the session is captured as a page. A hook that fails does not block your session: Claude Code shows it as
  a hook error and carries on. When Engram itself failed, it writes what failed to `~/.engram/hooks.log`, and
  `engram doctor` reports it.
- **One refusal** — when your agent runs `git checkout <file>` or `git restore <file>` on a file with uncommitted
  changes, Engram refuses the command, because it would discard them. Your agent is told why.

> If Claude Code shows the Engram server as *failed*, the usual cause is that the `engram` command is not on your
> PATH yet: the engine is not installed, or the shell was opened before the installer added it. Run `engram doctor`
> in a new terminal; when it answers, restart Claude Code.

---

## Everything else (the same MCP server)

For any other MCP-capable assistant, register the exact same server — `command: engram`, `args:
["mcp"]`. Here are the common ones.

### Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.engram]
command = "engram"
args = ["mcp"]
```

### Gemini CLI

In your MCP servers config:

```json
{ "mcpServers": { "engram": { "command": "engram", "args": ["mcp"] } } }
```

### Cursor

In `.cursor/mcp.json`:

```json
{ "mcpServers": { "engram": { "command": "engram", "args": ["mcp"] } } }
```

### Cline, Windsurf, Zed, Continue, and other MCP hosts

These all follow the same pattern — register a server with:

- **command:** `engram`
- **args:** `["mcp"]`

Consult your tool's MCP configuration docs for exactly where its server list lives, then drop that
server in. Because they all talk to the one `engram mcp` adapter, they all share the same store and the
same memory.

---

## One store, many tools

Every editor above connects to the **same local store** — one memory, following you across tools and
projects. By default nothing of your store leaves your machine. If you turn on a hosted model, the session text it
works on is sent to that provider; a local model keeps everything on your machine. Pages Engram hands your
assistant go where your assistant's model runs.

> **What we have actually verified.** Engram is used daily in **Claude Code**, and that is the one
> terminal we can show evidence for. The rest speak MCP and our server is protocol-conformant, so they
> *should* work — but "should" is an inference, and you deserve to know which is which before you
> install anything. In short: **Claude Code** is connected and verified. Every other tool listed here is
> **protocol-compatible — speaks MCP, not yet verified by us**.
>
> Some of them we may never be able to verify: Cursor, Windsurf and Zed are GUI editors and Cline and
> Continue are VS Code extensions, none of which runs headlessly on a server. That is a limit of our
> evidence, not a judgement about them.

Next: the **[FAQ](faq.md)** answers the questions this raises — privacy, API keys, what "sealed"
actually proves.
