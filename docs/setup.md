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

Then, once:

```bash
engram init
```

`init` creates the store, hardens its permissions, writes the config, and runs a self-test. It asks how
you want projects told apart — by folder, by git repo, or declared explicitly — because that choice
decides which memory follows you into which directory, and guessing it silently is worse than asking.

---

## Where everything lives

Engram keeps two config files, at two different scopes, and the distinction matters:

| Path | Scope | What it decides |
|---|---|---|
| `~/.engram/config.toml` | your machine | **Where the store is** |
| `<store>/config.toml` | that store | **How that store behaves** — cadences, thresholds, model choice |
| `~/.engram/store/` | — | The store itself: your pages, the index, the hash chains |

The store root resolves in this order: `$ENGRAM_STORE`, then `store` in `~/.engram/config.toml`, then
`~/.engram/store`. You never have to work it out:

```bash
engram store-path        # prints the answer
```

Everything under the store is **owner-only** (mode `0700`). That is set at creation and re-asserted on
every run, not left to whatever `umask` happened to be in effect.

### What to back up

The store directory is the whole of it. There is no hidden state elsewhere.

```bash
engram backup                  # an encrypted snapshot
engram backup-verify           # prove the snapshot actually restores
engram restore <file>          # bring one back
```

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
Sessions captured but never framed, a growing lint backlog, swallowed errors. Those all exit 0 in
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

The store's own hygiene — orphan pages nothing links to, dangling links pointing at pages that don't
exist. A rising number is the honest signal that curation is falling behind; it is not an error.

---

## The daemon

Engram runs a small maintenance daemon: rebuilding the index, distilling sessions, decaying evidence
axes, sealing and anchoring on a cadence. It is memory-confined and restarts on its own.

```bash
engram daemon            # run it in the foreground (what the service unit does)
engram tick              # run exactly one maintenance cycle, now
engram daemon-call       # ask the RUNNING daemon to act immediately
engram stats             # is it alive, and is it keeping up?
```

> ⚠️ **A running process is not work completing.** Four separate health signals once all answered
> "a process exists" while maintenance had been dead for nearly twelve hours. If you want to know the
> daemon is *working*, look at whether the thing it produces is getting newer — which is what `doctor`
> checks and a liveness probe does not.

---

## When recall keeps offering the wrong page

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

Or settle one directly:

```bash
engram judge <node-id> <page-name> denied --why "it does answer this, I just hadn't used it"
engram judge <node-id> <page-name> confirmed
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
engram config                    # every setting: value, default, and what it does
engram config-get <key>          # one resolved value, for scripts
engram config-set <key> <value>  # change one setting
engram config-reload             # make the running daemon apply it now, without a restart
```

`engram config` shows the default beside the current value, so you can always see what you've changed.

Some settings live in a section of the config file — the models (`[llm]`), threads, frames. Their key is
`<section>.<key>`, and they need no reload: they are read from the file each time they are used.

```bash
engram config-set llm.heavy_max_output_tokens 65536
```

One setting to know about: **advisor cards** — a page offered while you work, at a prompt or before a
command, when the work matches one. They are off unless you turn them on:

```bash
engram config-set advisor_cards true
```

---

## When something is wrong

1. `engram doctor` — it names the broken link rather than the symptom.
2. If recall keeps surfacing a page that never helps, see
   [the section above](#when-recall-keeps-offering-the-wrong-page).
3. If the index feels behind, `engram reindex` forces it immediately.
4. Reinstall with the same one-liner — it is safe to re-run and does not touch your store.

### Removing it

Close Claude Code, then run the uninstall command for your system:

```bash
curl -fsSL https://engram.is/uninstall.sh | sh        # macOS / Linux
```
```powershell
irm https://engram.is/uninstall.ps1 | iex             # Windows
```

It runs `engram uninstall` — which stops the background worker and removes what keeps it running, the MCP server
and the plugin — then removes the engine. Your store is kept. To delete the store too, run
`engram uninstall --delete-all --confirm DELETE` first; that is **irreversible** — there is no recovery path, by
design.

---

**Next:** [Everyday commands](commands.md) · [Full reference](reference.md) · [In your editor](editors.md)
