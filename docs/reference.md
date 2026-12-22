# Full command reference
> **This page is generated.** Every command below is read from the same parser `engram`
> itself uses, each time the docs are built — so it cannot drift from the program. If a
> description here is wrong, the command's own `--help` is wrong, and that is one fix in
> one place.

Most people need [the everyday commands](commands.md) and nothing else. This is the whole
surface, for when you want to know what else is there.

Run `engram <command> -h` for the options on any of them.

## Recall and writing

| Command | What it does |
|---|---|
| `ask` | recall: a question finds pages; a page's name or address opens it |
| `save` | capture a typed engram from its judgement slots |
| `note` | append a note to an ACT-R sidechain: proc/epi/idea/mile |
| `idea` | record an idea/optimization with honest attribution |
| `ideas` | surface ideas with their neighbours |
| `idea-promote` | turn a synthesised candidate into a real idea |
| `command` | capture a reusable command as a recallable engram |
| `atomize` | split a coarse page into focused atoms |
| `rename` | rename a page, keeping its sealed history and inbound links |
| `extend` | refine an existing page in place — append to one of its slots |
| `suggest-links` | propose latent links between similar unlinked pages |
| `arc-so-far` | write or UPDATE this session's arc — at any moment, including at close. Repeated calls land on ONE page. |
| `used` | declare a surfaced card was useful (C4's `used` stage) |
| `missed` | declare that recall found nothing useful — the signal is DECLARED, never inferred |
| `judge` | render a verdict on a disputed link — one edge, or a whole edited context_disputes.txt (Q10 D3) |
| `advise` | offer ONE lean card for the current context, or stay silent |

## Setup and health

| Command | What it does |
|---|---|
| `init` | one-command setup + self-test: create/harden the store, write config |
| `doctor` | is Engram actually installed and reachable? (engine · store · daemon · MCP name + tool prefix · hooks) |
| `stats` | live health + what Engram has saved you |
| `store-path` | print the resolved store root (for scripts and service units) |
| `config` | show EVERY setting: value, default, and what it does |
| `config-get` | print one resolved config value (for scripts/units) |
| `config-set` | change one setting in <store>/config.toml |
| `config-reload` | make the RUNNING daemon apply the config now (no restart) |
| `reindex` | build index.md from the page store |
| `lint` | health check the store |
| `bootstrap` | seed the store from an existing CLAUDE.md/MEMORY.md tree |
| `repair-projects` | re-attribute pages the folder-basename rule mis-filed |
| `project` | a session's project: `assign` moves a session (and its pages) to one — reversible |
| `dedupe-hooks` | remove settings.json engram hooks when the PLUGIN already declares them (both layers fire — the advisor runs twice) |
| `uninstall` | detach engram from this machine (background task, Claude Code registration and plugin); your store is kept |

## Backups and export

| Command | What it does |
|---|---|
| `backup` | write an encrypted snapshot of the store |
| `backup-verify` | prove a snapshot restores |
| `restore` | decrypt+extract an encrypted snapshot |
| `export` | export the store as an OKF v0.1 bundle |

## Integrity and trust

| Command | What it does |
|---|---|
| `seal` | seal every page's current content into the hash chain |
| `attest` | attest a page (--method) or CHECK for unbacked verified-claims |
| `verify-chain` | check the hash chain is untampered |
| `anchor` | seal a genesis block over all chains + Bitcoin-anchor it |
| `anchor-status` | Bitcoin-attestation status of a genesis root |
| `anchor-upgrade` | fetch completed Bitcoin proofs back from the calendars |
| `secret-reveal` | print one secret's value by its id (the only read path) |

## Sessions and capture

| Command | What it does |
|---|---|
| `session-start` | autosearch context for a session (hook entrypoint) |
| `session-end` | SessionEnd hook: seal close AND auto-digest the transcript |
| `session-open` | record a session start on the session chain |
| `session-catchup` | SessionStart: digest sessions a crashed SessionEnd missed |
| `sessions` | report session durations, parallelism, and gaps |
| `transcript` | read a session transcript, or --search to find one (episodic memory) |
| `digest-session` | render one session's discussion page from our own trace |
| `capture` | hook: record ONE turn of the session into the trace |
| `observe` | PostToolUse: confirm a `command` engram that just ran |
| `queue-framing` | queue migrated sessions for framing on the work lane |
| `signature` | stage 0+1 of the frame producer: segment a session and cost its signature |
| `pre-compact` | inject the frame before a context compaction — derived, and asks for the authored half while you still hold it |

## Parallel sessions

| Command | What it does |
|---|---|
| `work-list` | show live work claims across parallel sessions + flag CONTENTION |
| `work-claim` | claim a subsystem this session is touching (shared work ledger) |
| `work-release` | release a subsystem this session no longer holds |
| `work-auto` | auto-claim the worktree's uncommitted changes (git status) |

## Running it

| Command | What it does |
|---|---|
| `mcp` | run the MCP stdio server — the universal adapter for any AI coding CLI |
| `daemon` | run the maintenance daemon on a cadence |
| `watchdog` | start the daemon if it is not running — what the crontab line runs |
| `daemon-call` | ask the running daemon to act NOW |
| `tick` | run one daemon maintenance cycle |
| `lane-run` | run ONE cycle of one lane, in this process |
| `daily` | run the daily boundary: genesis anchor + embedding pass |
| `guard` | PreToolUse gate on Bash — refuse a command that would silently destroy uncommitted work |
| `telemetry` | summarize Engram's own logged metrics (for the article) |

## Everything else

| Command | What it does |
|---|---|
| `advisor-serve` | run the advisor in its OWN supervised process |
| `arc-gate` | the Stop hook: keep this session's arc current (derived half only — it never authors `did`/`next`) |
| `arc-refresh` | refresh one session's arc, detached from the Stop that started it |
| `backfill-prompts` | page every session no page holds from your own prompts in the terminal's log |
| `dedupe` | absorb near-identical pages into their twin (dry-run by default; every absorbed name still resolves) |
| `derive-pending` | do the derived work saves queued (index, links, context) — the background drain |
| `migrate` | bring the store to this engram's format — a verified backup first, then each registered step, sealed |
| `oracle` | which pages CANNOT be recalled by the question they claim to answer? (accuses only — never certifies) |
| `reframe` | re-open ONE session for framing, with the reason logged |
| `release` | materialise main (or --commit) as the release this box runs |
| `repair` | quarantine torn chain tails and unreadable pages into `.torn` sidecars, sealing the fact on the chain; never deletes |
| `repair-capture` | check live pages against their transcripts; repair the ones the old capture corrupted |
| `retract-continuation` | seal that a session continuation is FALSE (the link stays as history) |
| `scope` | set where a page applies beyond its projects: project | box | host:<name> |
| `session-ending` | SessionEnd hook: record the end as a request; the daemon closes the session (answered on the fast path, before this parser loads) |
| `title` | write the label every surface shows for a page; "" clears it |
| `turn-end` | Stop hook: offer a prefilled save for a costly or repeated failure |
| `update` | update engram: re-run the installer for this system (--check only compares versions) |
| `work-done` | mark a claimed subsystem FINISHED — the boundary at which the arc gate asks you for `did` and `next` |

---

*86 commands, generated from `engram.cli.build_parser()`.*
