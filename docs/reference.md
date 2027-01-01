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
| `note` | write a sealed, dated note — proc (how to do something; a question finds it), epi (what happened) or mile (a milestone), both opened by name; `idea` notes are sealed only |
| `idea` | record an idea/optimization with honest attribution |
| `ideas` | surface ideas with their neighbours |
| `idea-promote` | turn a synthesised candidate into a real idea |
| `command` | capture a reusable command as a recallable engram |
| `extend` | refine an existing page in place — append to one of its slots |
| `atomize` | split a coarse page into focused atoms |
| `rename` | rename a page, keeping its sealed history and inbound links |
| `retire` | take a page that is no longer true out of recall: moved, never deleted |
| `title` | write the label every surface shows for a page; "" clears it |
| `scope` | set where a page applies beyond its projects: project, box or host:NAME |
| `suggest-links` | propose latent links between similar unlinked pages |
| `arc-so-far` | write or UPDATE this session's arc — at any moment, including at close. Repeated calls land on ONE page. |
| `used` | say that a card you were shown answered the question — its page then counts as used although you never opened it |
| `missed` | declare that recall found nothing useful — the signal is DECLARED, never inferred |
| `judge` | render a verdict on a disputed link — one edge, or a whole edited context_disputes.txt |

## Setup and health

| Command | What it does |
|---|---|
| `init` | one-command setup + self-test: create/harden the store, write config |
| `doctor` | is Engram actually installed and reachable? (engine · store · daemon · MCP name + tool prefix · hooks) |
| `stats` | live health + what Engram has saved you |
| `help` | this list; `--all` for every command, grouped; or one command's options |
| `update` | update engram: re-run the installer for this system (--check only compares versions) |
| `extras` | the optional parts of this install (the local encoder, the Bitcoin stamp): which are installed, and `add <name>` to add one |
| `store-path` | print the resolved store root (for scripts and service units) |
| `config` | show EVERY setting: value, default, and what it does |
| `config-get` | print one resolved config value (for scripts/units) |
| `config-set` | change one setting: in the store's config.toml, or in ~/.engram/config.toml for a setting that belongs to this machine |
| `config-unset` | remove one setting's line: its default again, or a retired key gone |
| `config-reload` | make the RUNNING daemon apply the config now (no restart) |
| `reindex` | build index.md from the page store |
| `lint` | health check the store |
| `oracle` | which pages CANNOT be recalled by the question they claim to answer? (accuses only — never certifies) |
| `bootstrap` | seed the store from an existing CLAUDE.md/MEMORY.md tree |
| `migrate` | bring the store to this engram's format — a verified backup first, then each registered step, sealed |
| `repair` | quarantine torn chain tails and unreadable pages into `.torn` sidecars, sealing the fact on the chain; never deletes |
| `repair-capture` | check live pages against their transcripts; repair the ones the old capture corrupted |
| `repair-projects` | re-attribute pages the folder-basename rule mis-filed |
| `redact-keys` | list saved pages that hold a vendor's key or a stored secret; --apply takes them out |
| `dedupe` | absorb near-identical pages into their twin (dry-run by default; every absorbed name still resolves) |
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
| `anchor-status` | what the Bitcoin proofs hold: every sealed root, or one |
| `anchor-upgrade` | fetch completed Bitcoin proofs back from the calendars |
| `secret` | store a password or a key, encrypted, and use it without showing it |

## Sessions and capture

| Command | What it does |
|---|---|
| `sessions` | report session durations, parallelism, and gaps |
| `transcript` | read a session transcript, or --search to find one (episodic memory) |
| `signature` | stage 0+1 of the frame producer: segment a session and cost its signature |
| `queue-framing` | queue migrated sessions for framing on the work lane |
| `reframe` | re-open one session for framing, or everything that used all its attempts, with the reason logged |
| `backfill-prompts` | page every session no page holds from your own prompts in the terminal's log |
| `retract-continuation` | seal that a session continuation is FALSE (the link stays as history) |

## Parallel sessions

| Command | What it does |
|---|---|
| `work-list` | show live work claims across parallel sessions + flag CONTENTION |
| `work-claim` | claim a subsystem this session is touching (shared work ledger) |
| `work-done` | mark a claimed subsystem FINISHED — the boundary at which the arc gate asks you for `did` and `next` |
| `work-release` | release a subsystem this session no longer holds |

## Running it

| Command | What it does |
|---|---|
| `mcp` | run the MCP stdio server — the universal adapter for any AI coding CLI |
| `daemon` | run the maintenance daemon on a cadence |
| `watchdog` | start the daemon if it is not running — what the crontab line runs |
| `daemon-call` | ask the running daemon to act NOW |
| `tick` | run one daemon maintenance cycle |
| `lane-run` | run ONE cycle of one lane, in this process |
| `daily` | run the once-a-day work: seal and anchor the day, collect anchor proofs, back up, measure paraphrase recall |
| `advisor-serve` | run the advisor in its OWN supervised process |
| `arc-refresh` | refresh one session's arc, detached from the Stop that started it |
| `derive-pending` | do the derived work saves queued (index, links, context) — the background drain |
| `release` | materialise main (or --commit) as the release this machine runs |
| `telemetry` | summarize Engram's own logged metrics |

## Run by hooks, not by hand

| Command | What it does |
|---|---|
| `session-start` | autosearch context for a session (hook entrypoint) |
| `session-open` | record a session start on the session chain |
| `session-ending` | SessionEnd hook: record the end as a request; the daemon closes the session (answered on the fast path, before this parser loads) |
| `session-end` | SessionEnd hook: seal close AND auto-digest the transcript |
| `session-catchup` | SessionStart: digest sessions a crashed SessionEnd missed |
| `work-auto` | auto-claim the worktree's uncommitted changes (git status) |
| `digest-session` | render one session's discussion page from our own trace |
| `guard` | PreToolUse gate on Bash — refuse a command that would silently destroy uncommitted work |
| `arc-gate` | the Stop hook: keep this session's arc current (derived half only — it never authors `did`/`next`) |
| `turn-end` | Stop hook: offer a prefilled save for a costly or repeated failure |
| `pre-compact` | inject the frame before a context compaction — derived, and asks for the authored half while you still hold it |
| `observe` | PostToolUse: confirm a `command` engram that just ran |
| `capture` | hook: record ONE turn of the session into the trace |
| `advise` | offer ONE lean card for the current context, or stay silent |

---

*91 commands, generated from `engram.cli.build_parser()`.*
