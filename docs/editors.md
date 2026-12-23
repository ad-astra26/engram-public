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
| **`engram_ask`** | Index-first recall over your store. The one it reaches for most: pull the relevant pages mid-conversation instead of re-deriving them. Each page surfaced is sealed with a record that it was used. |
| **`engram_save`** | Capture a typed engram — the fast path. Everything except the judgement itself is machine-filled: name, dates, project, provenance. |
| **`engram_extend`** | Add to a page that already exists, in place. It is what `engram_save` sends your assistant to when it refuses a near-duplicate, so one page grows instead of two splitting what a search finds. |
| **`engram_idea`** | Record a genuine idea or optimization, with honest attribution — yours, your assistant's, or joint. |
| **`engram_note`** | Append a sealed note to a chain: procedural, episodic, idea, or milestone. |
| **`engram_stats`** | Health and what Engram has saved you — pages held, reading avoided net of its own cost, chain and anchor integrity. Read-only. |
| **`engram_arc_so_far`** | Save where this session got to and what the next one should do first. It survives a context compaction, so a long session does not lose its own thread. |
| **`engram_work_claim`** | Say what you are touching, so a parallel session can decide whether to wait. Call it at the first edit of a subsystem — the ledger already records *that* you touched a file; this is the *why*. |
| **`engram_work_done`** | Mark a claimed subsystem finished. This is the moment Engram asks you for the session's arc: at a completion there is something to hand over, and between completions there is not — which is why nothing nags you in between. |
| **`engram_judge`** | Settle a link that keeps being offered and never used. See [when recall keeps offering the wrong page](setup.md#when-recall-keeps-offering-the-wrong-page). |

Any MCP-capable assistant that can reach these gets your memory. `engram_ask` alone is enough to be
useful on day one; the rest are there when you want to write back.

---

## Claude Code (the plugin)

Claude Code has a first-class plugin that wires more than just recall — it also adds the automatic
session hooks (surface memory at session start, distill the conversation at session end) and a
`/engram` slash command.

**1. Add and install the plugin — inside Claude Code:**

```
/plugin marketplace add ad-astra26/engram-public
/plugin install engram
```

**2. Install the engine — in a normal terminal.** The plugin alone is not enough: a plugin cannot run
a setup step, so it leaves the engine missing. This is the part that installs it and self-tests:

```bash
# macOS / Linux
curl -fsSL https://engram.is/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://engram.is/install.ps1 | iex
```

Then run **`/reload-plugins`** back in Claude Code.

Once installed you get:

- **`engram_ask`** — the recall tool Claude can call itself.
- **`/engram <query>`** — a slash-command shortcut for on-demand recall.
- **Session hooks** — relevant pages surfaced automatically at the start of a session; the conversation
  distilled into a new page at the end. Every hook fails quietly, so a missing or broken Engram never
  blocks your session.

> If Claude Code shows the Engram server as *failed* before you have run the bootstrap, that is the
> expected signal that the engine is not on your PATH yet — not a bug. Finish step 2 and reload.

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
projects — and no plaintext ever leaves your machine to do it.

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
