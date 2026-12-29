# Everyday commands

Most of the time you type **nothing at all**. Engram puts what matters into your session at its start, and
your assistant reaches for its [MCP tools](editors.md) when it wants to recall or record something.

These are the handful worth knowing anyway — the ones you reach for yourself. `engram --help` shows a short
list of its own. Every command is in `engram help --all`, and in the [full reference](reference.md), which
is generated from the program and lists every command under the same groups.

---

## The one you'll actually use

### `engram ask "<question>"`

Recall, in your own words. It reads the index first and then only the pages the index cites, so a
question costs a fraction of what reading the store would.

```bash
engram ask "how did we set up the pre-push hook?"
engram ask "why did we reject the single-file handout?" -k 3
```

Ask it the way you'd ask a colleague — the question, not keywords. `-k` caps how many pages come back.

> Every answer records which pages earned the read. That is what the `used` axis counts, and it is why
> a page that keeps being surfaced and never helps eventually
> [loses standing](setup.md#when-recall-keeps-offering-the-wrong-page).

---

## Writing something down

### `engram save`

The fast path — two seconds, no template to look up. Everything except your actual judgement is
filled in for you: the name, the dates, the project, the provenance.

```bash
engram save gotcha \
  --trap "trusting a pre-push secret scanner that exits 0" \
  --tell "the hook passes in 0.1 s on a repo it should take seconds to scan" \
  --fix  "test the gate by watching it BLOCK a planted fake secret"
```

Each kind asks for its own fields — `engram save <kind> --help` shows them, with a note on how to fill
each so the page is found later. The kinds: `gotcha`, `fix`, `decision`, `memory`, `command`, `infra`,
`deferred`, `secret`, and `arc` (where a session got to; written with `engram arc-so-far`). Your agent uses the
same door through the `engram_save` tool.

### `engram idea "<one line>" --origin claude|maker|joint`

Record a genuine idea or optimization. `--origin` says whose idea it is: `maker` is you, `claude` is your
assistant, `joint` is both. It is required and nothing guesses it: attribution is a
provenance claim, and it is meant to be honest in both directions.

---

## Keeping it healthy

### `engram doctor`

**The first thing to run when something seems wrong.** It checks the whole chain — engine installed,
store reachable, daemon alive, MCP registered — and tells you which link is broken rather than that
"something failed".

### `engram stats`

What Engram holds and what it has saved you: pages, the reading it avoided *net of its own cost*,
sessions captured, and whether the hash chain and anchors are intact.

### `engram lint`

Health of the store itself — orphan pages, dangling links, pages that never got connected to anything.
A growing lint count is the honest signal that curation is falling behind.

### `engram reindex`

Rebuild the index now. The daemon does this on its own cadence; run it when you've just written a lot
and want it recallable immediately.

---

## Two the installer runs for you

```bash
engram init      # create and harden the store, write the config, self-test
engram mcp       # the stdio server your editor starts — see "In your editor"
```

`engram init` is safe to run again: it repeats the self-test. You never type `engram mcp`.

---

**Next:** [Setting up and managing Engram](setup.md) · [Full command reference](reference.md)
