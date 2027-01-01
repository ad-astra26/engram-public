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

An answer is one line for each page: `[[name]] · kind · project — what the page says`. To read a page, ask for it
by its name: `engram ask pushing-a-branch-while-the-credential-scanner` opens that page and searches nothing.
`engram ask "<question>" --text` prints the text of the pages the answer cites.

A question is asked of every project's pages. When you know what you are looking for, narrow it:

```bash
engram ask "disk is full" --kind infra            # only pages of that kind; the option can be repeated
engram ask "disk is full" --project here          # only this folder's project; or a project's name
engram ask "disk is full" --project box           # only pages scoped to this machine (engram scope <page> box)
```

A filter changes which pages compete, so the places it frees are filled with pages that pass it. When more pages
matched than the answer has places, a line `↳ not it?` under the answer names the kinds and the projects of the
pages ranked next: that is the moment to narrow, before you rephrase. A name that is no project is refused with
the names there are, and `here` is refused in a folder that is no project. When a filter leaves nothing, the answer
says so. A page belongs to its project; `engram scope <page> box` makes it apply on this whole machine, whatever
the project (`engram scope <page> project` takes that back).

Every answer to a question ends with the line `↳ nothing here answered it?  engram missed "<your question>"`. Run
that command when none of the pages helped: it records the miss. When the answer had cited no page and a model is
on, the background worker then looks for the page that does answer and records the question against it, so the same
words find it next time.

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
`deferred`, and `arc` (where a session got to; written with `engram arc-so-far`). Your agent uses the
same door through the `engram_save` tool.

### `engram secret`

For a password or a key. You give the value yourself, in your own terminal; your agent never sees it.

```bash
engram secret add shop-mail --about "the shop's mail account"   # asks for the value and hides what you type
engram secret list                                              # names, never values
engram secret run shop-mail -- ./send-newsletter.sh             # the script finds the value in $SHOP_MAIL
engram secret run PGPASSWORD=shop-db -- psql -h db.example.com  # you choose the variable
engram secret copy shop-mail                                    # on your clipboard, not on the screen
engram secret remove shop-mail
```

- The value is encrypted on disk. The key is `~/.engram/secret.key`, outside the store and in no backup: **keep a copy
  of it**. Without it nothing opens, and Engram says so instead of making a new one.
- `run` gives a program only the secrets you name. When your agent runs it, a value the program prints is replaced by
  `[stored secret]`; at a real terminal nothing is replaced.
- `add` also reads from a pipe, for a script or a value of several lines: `engram secret add deploy-key < key.pem`. A name that exists is replaced only when you say so (`--replace`).
- Engram takes a stored value out of everything it records from then on. `engram redact-keys` lists the saved pages that
  hold one from before, or a key with a vendor's own shape, and `engram redact-keys --apply` takes them out. Do that before you put
  a new value in the place of an old one: the old one is not known any more then. A value under 8 characters, or one plain word, is not looked for: it would take that word out of ordinary text.
- **What it does not do:** hide a secret from a program that means to take it. Whatever runs as you, your agent too, can
  read your key file, and a program can print what it was given in another form. This guards against a value that ends
  up in a conversation by accident.

### `engram retire <page> --reason "<why>"`

For a page that is no longer true. `engram extend` can only add to a page, and its old words would still match a
question. Retiring moves the page to the store's `retired/` folder with its bytes unchanged and seals the reason in
the log; the page answers no question from then on.

```bash
engram retire the-build-machine-has-a-forty-gigabyte-disk --reason "the machine was replaced"
engram retire <page> --reason "<why>" --by <newer page>    # links to it lead to the page that replaces it
engram retire <page> --undo                                # bring it back
```

On the machine that holds the retired copy, opening the page by its name (`engram ask <page>`) says when and why
it was retired and what replaced it. On a store that syncs, the other devices move their copy out at their next
pull (sync between your own machines is on the roadmap and not released yet). After `--by`, an undo brings the page back and leaves the links on the newer page.

### `engram title <page> "<one line>"`

Every answer shows a page as `[[name]] · kind · project — label`. Engram derives the label from the page; when it
does not say what the page is for, write your own. A title is one line of at most 160 characters and is never cut;
the command takes the exact page name. The page's file does not change, the search does not read the title, and
`engram title <page> ""` clears it, so the label is derived again.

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

Health of the store itself — links to pages that do not exist, and, as advice, orphan pages that nothing links
to. A link to a page that was retired and that nothing replaced is reported as that, not as a link to a missing
page. A growing lint count
is the honest signal that curation is falling behind.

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
