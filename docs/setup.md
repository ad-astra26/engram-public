# Setting up and managing Engram

Everything here is about **your machine** — where Engram keeps things, how to check it is working, and
what to do when it isn't. None of it requires an account.

---

## Installing

```bash
curl -fsSL https://engram.is/install.sh | sh          # macOS · Linux
```

```powershell
irm https://engram.is/install.ps1 | iex                # Windows
```

The installer does the rest itself. It runs `engram init`, which creates the store, hardens its
permissions, writes the config and runs a self-test, and it connects Engram to Claude Code. There is
nothing more to run.

`engram init` is safe to run again at any time. The first time, with a person at the terminal, it asks how your
projects are told apart, because that decides which memory follows you into which directory. The installer shows
that question too. Enter takes the first answer: one project for each git repository, and a folder that is not a
repository is a project of its own. With no terminal it takes that answer by itself. Later runs keep your answer.
The setting is `project_strategy` (`repo`, `folder` or `declared`), and `engram config` shows it. With `declared`
you list each project yourself, in a `[projects]` table of `<store>/config.toml`:
`myapp = ["https://github.com/owner/repo.git", "/path/to/a/folder"]`.

---

## Where everything lives

Engram keeps two config files, at two different scopes, and the distinction matters:

| Path | Scope | What it decides |
|---|---|---|
| `~/.engram/config.toml` | your machine | **Where the store is**, and what belongs to this machine only: the model's address (`llm.base_url`), `llm_before_call`, the optional parts you added |
| `<store>/config.toml` | that store | **How that store behaves** — cadences, thresholds, model choice |
| `~/.engram/store/` | — | The store itself: your pages, the index, the hash chains |
| `~/.engram/device.toml` | your machine | **Which machine this is.** It stays here: a store copied to another machine gets a new one there |
| `~/.engram/backup.key` | your machine | The key your backups are encrypted with, made by the first backup |
| `~/.engram/secret.key` | your machine | The key that opens the values you stored with `engram secret`, made when you add the first one. It is in no backup: keep a copy of it |
| `~/.engram/secrets.toml` | your machine | A model key or a sync token, if you gave Engram one. Never synced, and in no backup |
| the rest of `~/.engram/` | your machine | Logs (`engram.log`, `daemon.log`, `hooks.log`) and the working state of running sessions. Nothing to keep |
| `~/engram-backups/` | — | Encrypted snapshots of the store: the ones `engram backup` writes, and one from before each upgrade (the last 3 are kept). `backup_dir` moves it |

The background worker also writes one encrypted snapshot a day by default, so `~/engram-backups/` and
`~/.engram/backup.key` appear without you typing `engram backup`. Snapshots sit in a subfolder for each store. The
last 3 snapshots are kept there, and the last 3 from before an upgrade. `engram config-set backup_enabled false`
turns the daily snapshot off, for a machine that is backed up whole.

The store root resolves in this order: `$ENGRAM_STORE`, then `store` in `~/.engram/config.toml`, then
`~/.engram/store`. You never have to work it out:

```bash
engram store-path        # prints the answer
```

Everything under the store is **owner-only**: on Linux and macOS folders are `0700` and files `0600`. That is set
at creation and re-asserted on every run, not left to whatever `umask` happened to be in effect. On Windows Engram
sets no permissions, and the store is protected by your user profile.

### What to back up

Your memory is the store directory, and `engram backup` takes all of it. Beside the snapshots you need
their key (below). If you keep credentials with `engram secret`, you also need `~/.engram/secret.key`: a backup does not carry it, so that
a stolen backup with its key still opens no secret, and without it their values cannot be read on another
machine. Put it back in `~/.engram` on the new machine before you use one; `engram backup` reminds you when the
store holds a secret. Nothing else has to be kept: the rest of `~/.engram` belongs to this machine, and a
store restored on a new machine makes its own there. A model key you gave Engram is in no backup; you
enter it again.

```bash
engram backup                    # an encrypted snapshot
engram backup-verify             # prove the snapshot actually restores
engram restore <file> <folder>   # bring one back, into <folder>
```

`engram restore` decrypts the snapshot into `<folder>/store`. Move that folder to where your store lives
(`engram store-path` prints it).

> `backup-verify` exists because "the backup ran" and "the backup restores" are different claims, and
> only the second one is the one you need on the day you need it.

> ⚠️ **A backup is worthless without its key.** Backups are encrypted with `~/.engram/backup.key`.
> Copy that file somewhere safe **off this machine, once** — not next to the backups. If the disk dies
> and the key dies with it, every backup becomes permanently unreadable.

---

## Checking it works

### `engram doctor` — start here

Runs the whole chain and tells you **which link** is broken: is the engine installed, is the store
reachable and owned by you, is the daemon alive, is the MCP server registered, are the hooks wired.

It also reports something most health checks skip — **whether what Engram produced is any good**.
Sessions captured but never split into frames, hooks that failed, swallowed errors. Those all exit 0 in
every other view, which is exactly how 19 of 21 sessions once went unframed for days while `stats`
cheerfully reported *"running · 1,187 pages"*.

It says so whether or not anything is wrong. A clean report that quietly omits what it never looked at
is the failure this command was built to end.

### `engram stats`

Live health, and what Engram has actually saved you — pages held, file-reading avoided *net of its own
injection and model cost*, sessions captured, advisor offer rate, chain and anchor integrity.

The savings figure is deliberately conservative: it subtracts Engram's own cost before claiming
anything.

### `engram lint`

The store's own hygiene, one line for each finding. A link to a page that does not exist is a `missing` defect,
and the command exits 1. Two findings are advice and never fail it: an `orphan`, a page nothing links to, and a
`retired-link`, a link to a page that was retired on purpose (`engram retire`). A rising number is the honest
signal that curation is falling behind.

---

## The daemon

Engram runs a small maintenance daemon: rebuilding the index, distilling sessions, decaying evidence
axes, sealing and anchoring on a cadence. It restarts on its own, and where systemd runs it, it runs under a
memory limit.

```bash
engram daemon            # run it in the foreground (what the service unit does)
engram tick              # run exactly one maintenance cycle, now
engram daemon-call ops   # list what the RUNNING daemon can be asked to do
engram daemon-call <op>  # ask it to do one of them immediately
engram stats             # is it alive, and is it keeping up?
```

> ⚠️ **A running process is not work completing.** Four separate health signals once all answered
> "a process exists" while maintenance had been dead for nearly twelve hours. If you want to know the
> daemon is *working*, look at whether the thing it produces is getting newer — which is what `doctor`
> checks and a liveness probe does not.

---

## When recall keeps offering the wrong page

This works on the pages advisor cards offer, so it applies once you have turned them on
(`engram config-set advisor_cards true`).

Sometimes a page gets surfaced again and again and never actually helps. Engram notices this on its
own: a link that is **offered repeatedly and never used** becomes *disputed*, and a disputed link
loses precedence when Engram decides what to show you.

You can see the current list, and settle any of them yourself:

```bash
cat "$(engram store-path)/context_disputes.txt"
```

Each row names a link Engram is suspicious of. Write your verdict after `verdict:` and apply the
whole file at once:

```bash
engram judge --apply "$(engram store-path)/context_disputes.txt"
```

Or settle one directly. `<node-id>` is the first column of the row; `--why` is kept with a `confirmed` verdict:

```bash
engram judge <node-id> <page-name> denied
engram judge <node-id> <page-name> confirmed --why "it is about another scanner"
```

**What the two verdicts mean — they are the opposite way round from most people's first guess:**

| Verdict | Meaning |
|---|---|
| `denied` | *The suspicion is wrong* — this page **does** answer that question. The dispute is cleared and the link goes back to full standing. |
| `confirmed` | *The suspicion is right* — it does not answer it. The link loses precedence. |

Three things worth knowing before you use it:

- **Nothing is deleted.** A confirmed dispute demotes a link; it never removes the page or the edge.
- **Verdicts expire.** They carry a TTL, so a judgement made about an old version of a page does not
  bind forever.
- **Simply using the page clears the suspicion too.** If a page starts being useful again, you don't
  have to come back and undo anything.

Your assistant can do all of this itself through the `engram_judge` tool — which is usually where it
happens, since the agent is the one that noticed the bad recall.

---

## Changing settings

```bash
engram config                    # every setting: its value and what it does
engram config-get <key>          # one resolved value, for scripts
engram config-set <key> <value>  # change one setting
engram config-unset <key>        # remove one setting's line, from the store's file and this machine's: its default again
engram config-reload             # make the running daemon apply it now, without a restart
```

`engram config` marks a setting you changed with `*` and shows its default beside the value, so you can always see
what you've changed.

`engram config-unset` is also how to remove a setting that a release retired. 0.3.13 retired `site_origin` and
`site_host`; while a config file still sets one, engram prints a line `engram config: retired key …` until
the line is gone. The command takes a top-level key. A section's setting (`llm.heavy`) has its default again when
you delete its line in the file.

Some settings live in a section of the config file — the models (`[llm]`), threads, frames. Their key is
`<section>.<key>`, and they need no reload: they are read from the file each time they are used.

```bash
engram config-set llm.heavy_max_output_tokens 65536
```

`engram doctor` says when to raise that one: its row `op-output-capped`.

One setting to know about: **advisor cards** — a page offered while you work, at a prompt or before a
command, when the work matches one. They are off unless you turn them on:

```bash
engram config-set advisor_cards true
```

---

## When something is wrong

1. `engram doctor` — it names the broken link rather than the symptom; `engram doctor <name>` says what to do
   about one fault it lists.
2. If recall keeps surfacing a page that never helps, see
   [the section above](#when-recall-keeps-offering-the-wrong-page).
3. If the index feels behind, `engram reindex` forces it immediately.
4. Reinstall with the same one-liner — it is safe to re-run and keeps your pages: it takes a verified backup of
   the store first, and migrates the store when the new version needs it. `engram update` does the same after showing
   what changes and asking; `engram update --to vX.Y.Z` installs a named release, which is also how to go back.
   If the release you leave migrated your store, restore the snapshot taken before that upgrade first
   (`engram restore`): an older engram refuses a store in a newer format and changes nothing.

### Removing it

Close Claude Code, then run the uninstall command for your system:

```bash
curl -fsSL https://engram.is/uninstall.sh | sh        # macOS / Linux
```
```powershell
irm https://engram.is/uninstall.ps1 | iex             # Windows
```

It runs `engram uninstall` — which stops the background worker and removes what keeps it running, the MCP server
and the plugin — then removes the engine. Your store is kept. To delete your data as well, first run
`engram uninstall --delete-all`. It deletes nothing and lists, by path, what would go: your store, `~/.engram`
(this machine's keys and settings) and this store's encrypted snapshots (under `~/engram-backups` unless you moved
them). Run it again with `--confirm DELETE` to delete them at once, with no further question. That is
**irreversible** — there is no recovery path, by design.

---

**Next:** [Everyday commands](commands.md) · [Full reference](reference.md) · [In your editor](editors.md)
