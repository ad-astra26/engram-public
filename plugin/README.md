# Engram — Claude Code plugin

Wires [Engram](https://github.com/ad-astra26/engram-public) — Claude's private, cross-project knowledge
base — into Claude Code: relevant pages autosearched into every session, an `engram_ask` MCP tool
for on-demand recall, and the session/work-ledger hooks.

## What it registers

- **MCP server** `engram` → the one tool `engram_ask` (index-first recall over your store, with a
  sealed `cite` per surfaced page). This is the universal adapter — the same `engram mcp` server
  works in any MCP-capable CLI (Codex, Gemini, Cursor, Cline, Windsurf, Zed, Continue).
- **Hooks** — `SessionStart` (autosearch + time-sense + catch-up + work-claim), `SessionEnd`
  (seal the close and auto-digest the transcript), `PostToolUse` on edits (keep the shared work
  ledger live). Every hook fails silently (`|| true`) so a missing/broken Engram never blocks a
  session; failures are logged to `~/.engram/hooks.log`.
- **Command** `/engram <query>` — a slash-command shortcut to `engram_ask`.

## Install — two steps

The plugin is a thin wrapper; it drives the `engram` CLI, a Python package you install **once** (the
**no plaintext of the store leaves your machine**). So there are two steps:

**1. Add + install the plugin (in Claude Code):**
```
/plugin marketplace add ad-astra26/engram-public
/plugin install engram
```

**2. Make it operational — run the bootstrap (in a normal terminal):** it checks/installs Python
3.11.4+ (with your OK), installs the engine on your PATH, and runs the self-test.

```bash
# macOS / Linux:
bash setup.sh
# Windows (PowerShell):
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Then back in Claude Code: **`/reload-plugins`** (retries the `engram` MCP server now that it's on PATH).

Until step 2, `/mcp` will show the `engram` server as *failed* (`spawn engram ENOENT`) — that's the
signal the engine isn't installed yet, not a bug. The store resolves from `$ENGRAM_STORE`, else
`~/.engram/store`.

## Other CLIs (same MCP server)

- **Codex** — `~/.codex/config.toml`: `[mcp_servers.engram]` `command = "engram"`, `args = ["mcp"]`
- **Gemini CLI** — `mcpServers: { engram: { command: "engram", args: ["mcp"] } }`
- **Cursor** — `.cursor/mcp.json`: `{ "mcpServers": { "engram": { "command": "engram", "args": ["mcp"] } } }`


## Installing on Linux — what the launcher guarantees

The plugin is a thin wrapper; the **engine** is a Python package you install separately. The plugin's
MCP server runs through `bin/engram-mcp`, which finds the engine in this order:

1. `$ENGRAM_BIN` — an explicit override, for a layout we did not predict
2. `engram` on `PATH` — the supported install (`pipx install engram-ai-memory`, `pip install --user engram-ai-memory`)
3. `~/.local/bin/engram` · `~/bin/engram` — pipx's bin dir even when `PATH` has not been reloaded
   since install, which is the common first-run case
4. **a git checkout** — `$ENGRAM_REPO`, `~/projects/engram`, or the launcher's own `../..`, driven via
   `PYTHONPATH` + the checkout's venv. This is what makes a contributor's clone work with no install
   step at all.

If none resolve it exits **127** and prints how to fix it, **on stderr**.

> 🚨 **Why the loud failure is the feature.** The manifest used to declare the bare command `engram`.
> When that cannot be found, Claude Code does not start the server and **the tools are simply absent**
> — no error, no log. A broken install and a machine where nobody installed anything look identical.
> `setup.sh` had always used pipx to avoid *"silent 'not found'"*; the manifest just had no way to
> notice when `setup.sh` had never run.
