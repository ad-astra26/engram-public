# Engram — Claude Code plugin

Connects [Engram](https://github.com/ad-astra26/engram-public), a private, cross-project memory for AI coding agents,
to Claude Code: every session is captured and continued, and — with advisor cards turned on — the right page is
offered while you work.

## What it adds

- **Session hooks** — `SessionStart` (where the last session stopped, and what is owed), `UserPromptSubmit` and
  tool hooks (the session recorded as it happens; with `engram config-set advisor_cards true`, pages offered at the
  moment they apply), `Stop`/`SessionEnd`
  (the session becomes a page), `PreCompact`. Every hook runs the `engram` command by name, so the engine must be on
  `PATH`; a hook that fails writes to `~/.engram/hooks.log` and never blocks the session.
- **The `engram` skill** — when to recall, what to save, and how.

The **MCP server** (`engram_ask`, `engram_save`, …) is registered by the installer, at user scope under the name
`engram`, not by this plugin — so it has one name in every project and `claude mcp get engram` answers truthfully.

## Install

A Claude Code plugin cannot install software, so the engine comes with the installer — the one command for your
system. It installs the engine, registers the MCP server, installs this plugin and checks every step:

```bash
# macOS / Linux
curl -fsSL https://engram.is/install.sh | sh
```
```powershell
# Windows (PowerShell)
irm https://engram.is/install.ps1 | iex
```

Then fully restart Claude Code. Update with `engram update`; remove with the uninstall command in the
[main README](https://github.com/ad-astra26/engram-public#uninstall). Check health any time with `engram doctor`.
